"""账本异常行、数值边界及调用方接收的 JSON。只操作临时工程。"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts import generation_trace, review_ledger, state_io, studio, task_ledger


class LedgerIntegrityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = task_ledger.ledger_path(self.root)

    def test_duplicate_credits_do_not_close_pending_or_change_the_original(self):
        original = (
            '\ufeff{"event":"submit","unit":"一","shot":"A"}\n'
            '{"event":"result","unit":"一","shot":"A","status":"failed",'
            '"actual_credits":90,"actual_credits":0}\n'
            '{"event":"submit","unit":"二","shot":"B","note":"甲\\u2028乙"}'
        ).encode()
        self.path.write_bytes(original)
        report = studio.cost_summary(self.root)
        self.assertEqual((report["pending"], report["bad_lines"]), (2, 1))
        self.assertEqual(task_ledger.history(self.root)[1], 1)
        self.assertEqual(self.path.read_bytes(), original)

    def test_nested_duplicates_and_nonfinite_json_are_counted_once_per_line(self):
        invalid = ['{"a":{"x":1,"\\u0078":2}}', '{"v":NaN}', '{"v":-Infinity}', '{"v":1e999}']
        self.path.write_text("\n".join([*invalid, "", '{"ok":true}']), encoding="utf-8")
        self.assertEqual(state_io.read_jsonl(self.path, lambda _: True), ([{"ok": True}], 4))
        for text in invalid:
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.path.write_text(text, encoding="utf-8")
                generation_trace._json(self.path)

    def test_conflicting_verdict_does_not_approve(self):
        path = review_ledger.ledger_path(self.root)
        path.write_text('{"shot":"E/A","verdict":"fail","verdict":"pass"}\n', encoding="utf-8")
        self.assertEqual(review_ledger.load_events(self.root), ([], 1))

    def test_nested_objects_cannot_be_used_as_notes_or_timestamps(self):
        for event, path, read, fields in (
            ({"unit": "E", "shot": "A", "event": "submit"}, self.path,
             task_ledger.load_events, ("note", "ts")),
            ({"shot": "E/A", "verdict": "pass"}, review_ledger.ledger_path(self.root),
             review_ledger.load_events, ("note", "ts", "reviewer")),
        ):
            path.write_text("\n".join(json.dumps({**event, field: {"x": 1}}) for field in fields),
                            encoding="utf-8")
            self.assertEqual(read(self.root), ([], len(fields)))

    def test_broken_unicode_does_not_poison_json_output(self):
        self.path.write_text(r'{"event":"submit","unit":"E","shot":"\ud800"}' + "\n" +
                             r'{"event":"submit","unit":"E","shot":"\ud83c\udfac"}', encoding="utf-8")
        rows, bad = task_ledger.load_state(self.root)
        self.assertEqual((list(rows), bad), ([("E", "🎬")], 1))
        self.assertEqual(state_io.strict_json(r'"\\ud800"'), r"\ud800")

    def test_ambiguous_profile_cannot_fall_back_to_unrestricted_submission(self):
        config = self.root / "studio.json"
        config.write_text('{"form":"short","profile":"commerce","profile":""}', encoding="utf-8")
        with self.assertRaises(studio.ConfigError):
            studio.load_config(self.root)
        for script, args, code in (("task_ledger.py", ("submit", self.root, "--unit", "本片", "--shot", "A"), 2),
                                   ("estimate_cost.py", (self.root,), 1)):
            result = subprocess.run([sys.executable, "-X", "utf8", Path(studio.__file__).with_name(script),
                                     *args, "--json"], check=False, capture_output=True, encoding="utf-8", timeout=20)
            self.assertEqual(result.returncode, code, result.stderr)
            self.assertFalse(json.loads(result.stdout)["ok"])
        self.assertFalse(self.path.exists())

    def test_aggregate_overflow_is_not_returned_as_infinity(self):
        rows = ('{"event":"submit","unit":"E","shot":"A"}\n'
                '{"event":"result","unit":"E","shot":"A","status":"success","actual_credits":1e308}\n')
        self.path.write_text(rows * 2, encoding="utf-8")
        data = studio.cost_summary(self.root)
        self.assertEqual((data["pending"], data["spent"], data["bad_lines"]), (1, 1e308, 1))
        json.dumps(data, allow_nan=False)
        before = self.path.read_bytes()
        result = subprocess.run(
            [sys.executable, task_ledger.__file__, "result", self.root, "--unit", "E", "--shot", "A",
             "--status", "failed", "--actual-credits", "1e308", "--attempt", "2"],
            check=False, capture_output=True, encoding="utf-8", timeout=20)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(self.path.read_bytes(), before)

    def test_nonfinite_ratio_is_unknown_and_totals_remain_finite(self):
        state = {}
        for i, value in enumerate((1e-310, 1000)):
            state["E", i] = {"unit": "E", "shot": str(i), "attempts": 1, "status": "failed",
                             "spent": 0 if i else value, "wasted": value if i else 0}
        data = task_ledger.summarize(state)
        self.assertIsNone(data["waste_ratio"])
        self.assertEqual(data["total_credits"], 1000)
        json.dumps(data, allow_nan=False)

    def test_child_protocol_rejects_ambiguous_success(self):
        for payload in ('{"ok":false,"ok":true,"findings":[]}', '{"ok":true,"findings":[],"v":1e999}'):
            result = studio._child_result("test", ["tool", "--json"], 0, payload, "")
            self.assertEqual(result["exit"], 4)
            self.assertFalse(result["ok"])
