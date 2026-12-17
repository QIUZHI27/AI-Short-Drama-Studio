"""人工样例只验证绑定、隔离和统计口径，不代表视频模型的真实质量。"""
import argparse
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from scripts import (
    calibration,
    generation_trace,
    manifest,
    review_ledger,
    state_io,
    task_ledger,
)


class CalibrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def case(self, unit="第1集", shot="A", n=1, verdict="fail", *,
             prompt="她向前走。", symptom="F07", version="1", provider="local"):
        path = self.root / f"{unit}-{shot}-{n}.bin"
        path.write_bytes(path.name.encode())
        spec = {"model": "demo", "model_version": version, "provider": provider, "seed": 4,
                "fps": 24, "frames": 48, "width": 960, "height": 544, "prompt": prompt}
        (self.root / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
        trace = generation_trace.capture(self.root, "spec.json")
        key = {"unit": unit, "shot": shot, "attempt": n}
        ledger = task_ledger.ledger_path(self.root)
        with state_io.write_lock(ledger):
            state_io.append_jsonl(ledger, {**key, "model": spec["model"], "event": "submit",
                                          "trace": trace, "prompt_sha256": manifest.prompt_hash(prompt)})
            state_io.append_jsonl(ledger, {**key, "event": "result", "status": "success",
                                          "input_sha256": trace["sha256"], "actual_credits": 2,
                                          "artifact": path.name,
                                          "artifact_sha256": generation_trace.hash_file(self.root, path.name)})
        if verdict:
            options = argparse.Namespace(project=self.root, shot=f"{unit}/{shot}", attempt=n,
                                         file="", verdict=verdict, note="私有审片笔记", reviewer="内部审阅人",
                                         line="walk", checked=[symptom] if symptom else [],
                                         symptom=[symptom] if verdict == "fail" and symptom else [])
            with redirect_stdout(io.StringIO()):
                self.assertEqual(review_ledger.cmd_mark(options), 0)
        return path

    def run_cli(self, *args, expect=0):
        p = Path(calibration.__file__).with_name("prompt_eval.py")
        result = subprocess.run([sys.executable, "-S", "-X", "utf8", p, "calibrate", self.root, *args, "--json"],
                                capture_output=True, encoding="utf-8", timeout=20, check=False)
        self.assertEqual(result.returncode, expect, result.stdout + result.stderr)
        for hidden in ("私有审片笔记", "内部审阅人", "她向前走。", "脚跟先落地", str(self.root)):
            self.assertNotIn(hidden, result.stdout)
        return json.loads(result.stdout)

    def test_insufficient_labels_no_synthetic_scores(self):
        self.assertFalse(self.run_cli(expect=1)["ok"])
        self.case(verdict="provisional")
        self.case(shot="B", verdict=None)
        data = self.run_cli(expect=1)
        self.assertEqual(data["summary"]["unreviewed"], 2)
        self.assertEqual(data["by_split"], {})
        self.assertEqual(data["failures"], [])

    def test_partitioned_by_episode_version_and_provider(self):
        self.case()
        self.case(n=2, prompt="脚跟先落地，交替走。", verdict="pass", version="2")
        self.case(shot="B", prompt="向门口走。", provider="other", verdict="pass")
        self.case(unit="第2集", prompt="她朝前走，脚跟先落地。")
        data = self.run_cli("--holdout-unit", "第2集")
        dev = data["by_split"]["develop"]
        self.assertEqual((dev["attempts"], dev["shots"], dev["first_reviewed"]), (3, 2, 2))
        self.assertEqual(len(dev["by_model"]), 3)
        risk = dev["by_symptom"]["F07"]["risk"]
        self.assertEqual((risk["tp"], risk["tn"], risk["fp"]), (1, 1, 1))
        holdout = data["by_split"]["holdout"]
        self.assertEqual(holdout["by_symptom"]["F07"]["risk"]["fn"], 1)
        self.assertEqual(data["failures"][-1]["missed"], ["F07"])
        self.assertEqual(data["cases"][2]["false_alarms"], ["F07"])
        self.assertEqual(len(data["failures"]), 2)
        self.assertEqual(data["summary"]["included"], 4)
        self.assertFalse((self.root / "_eval").exists())

    def test_no_cross_split_leakage_or_fictitious_holdout(self):
        self.case(prompt="A   B")
        self.case(unit="第2集", prompt="Ａ b")
        for units, code in ((["第2集"], "KQ3"), (["第3集"], "KQ5"), (["第1集", "第2集"], "KQ5")):
            with self.subTest(units=units):
                data = calibration.calibrate(self.root, units)
                self.assertFalse(data["ok"])
                self.assertIn(code, [f["rule"] for f in data["findings"]])
                self.assertFalse(data["cases"])
                self.assertEqual(data["summary"]["included"], 0)

    def test_replaced_history_and_wrong_current_are_separate(self):
        old = self.case()
        current = self.case(n=2, verdict="pass", symptom=None)
        old.write_bytes(b"replaced")
        data = self.run_cli()
        self.assertEqual(data["summary"]["archived_unavailable"], 1)
        self.assertEqual(data["by_split"]["observed"]["attempts"], 1)
        self.assertEqual(data["by_split"]["observed"]["by_symptom"]["F07"]["checked"], 0)
        self.assertIn("KQ6", [f["rule"] for f in data["findings"]])
        current.write_bytes(b"wrong")
        self.assertEqual(self.run_cli(expect=1)["by_split"], {})

    def test_identical_output_not_counted_twice(self):
        out = self.case()
        other = self.case(shot="B")
        original = generation_trace.hash_file(self.root, other.name)
        other.write_bytes(out.read_bytes())
        same = generation_trace.hash_file(self.root, other.name)
        for path in (task_ledger.ledger_path(self.root), review_ledger.ledger_path(self.root)):
            path.write_bytes(path.read_bytes().replace(original.encode(), same.encode()))
        data = self.run_cli(expect=1)
        self.assertIn("KQ2", [f["rule"] for f in data["findings"]])

    def test_judged_symptom_without_a_rule_is_observed_only(self):
        self.case(symptom="F20")
        data = self.run_cli()
        self.assertEqual(data["by_split"]["observed"]["by_symptom"]["F20"], {"checked": 1, "observed": 1})
        self.assertEqual(data["failures"][0]["missed"], [])

    def test_repair_suggestions_are_bound_to_the_actual_reviewed_attempt(self):
        self.case(symptom="F19")
        self.case(n=2, verdict="pass", symptom="F19")
        for n, expected in ((1, ["F19"]), (2, [])):
            result = subprocess.run(
                [sys.executable, "-S", "-X", "utf8", generation_trace.__file__, "show", self.root,
                 "--unit", "第1集", "--shot", "A", "--attempt", str(n), "--profile", "auto", "--json"],
                capture_output=True, check=True, encoding="utf-8", timeout=20)
            data = json.loads(result.stdout)
            self.assertEqual([tip["symptom"] for tip in data["repairs"]], expected)
            self.assertNotIn("私有审片笔记", result.stdout)
            self.assertNotIn("她向前走。", result.stdout)


if __name__ == "__main__":
    unittest.main()
