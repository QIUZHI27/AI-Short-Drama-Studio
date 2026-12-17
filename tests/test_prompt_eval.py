"""合成提示词评测采用整镜分组，单条规则每稿最多命中一次。"""
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from scripts import prompt_eval as evaluator

CASES = Path(__file__).resolve().parents[1] / "examples/prompt-craft/eval-cases.json"


class PromptEvalTests(unittest.TestCase):
    def setUp(self):
        self.data = {"schema": 1, "source": "synthetic", "groups": [
            {"shot": "窗下", "split": "develop", "line": "general",
             "before": {"text": "电影感，8K。", "expected": ["L01"]},
             "after": {"text": "窗格的影子落在手背。", "expected": []}}]}

    def cli(self, *args, code=0):
        cp = subprocess.run([sys.executable, evaluator.__file__, *args], check=False, capture_output=True,
                            text=True, encoding="utf-8", timeout=10)
        self.assertEqual(cp.returncode, code, cp.stdout + cp.stderr)
        self.assertNotIn("Traceback", cp.stderr)
        return cp.stdout

    def test_public_cases_cover_each_rule_in_each_partition(self):
        first = self.cli("run", CASES, "--json")
        self.assertEqual(first, self.cli("run", CASES, "--json"))
        result = json.loads(first)
        self.assertTrue(result["ok"])
        self.assertEqual(result["source"], "synthetic")
        self.assertEqual(result["rules_sha256"], evaluator.rules_sha256())
        self.assertEqual(result["findings"], [])
        self.assertEqual(result["summary"]["pass"], len(result["groups"]) * 2)
        for split in ("develop", "holdout"):
            part = result["by_split"][split]
            self.assertEqual(set(part["by_rule"]), set(evaluator.RULES))
            for code, metrics in part["by_rule"].items():
                with self.subTest(split=split, rule=code):
                    self.assertGreater(metrics["tp"], 0)
                    self.assertGreater(metrics["tn"], 0)
                    self.assertEqual(metrics["tp"] + metrics["tn"], part["total"])
                    self.assertEqual((metrics["fp"], metrics["fn"]), (0, 0))
        handoffs = [g for g in result["groups"] if "L11" in g["before"]["actual"]]
        self.assertTrue(handoffs)
        self.assertTrue(all(g["removed"] == ["L11"] and not g["added"] for g in handoffs))

    def test_mismatch_reports_fp_fn_without_counting_multiple_hits(self):
        self.data["groups"][0]["before"]["expected"] = ["L02"]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "回归 样本.json"
            path.write_text(json.dumps(self.data), encoding="utf-8-sig")
            result = json.loads(self.cli("run", path, "--json", code=1))
        self.assertFalse(result["ok"])
        self.assertEqual(result["summary"]["fail"], 1)
        self.assertEqual(result["findings"][0]["file"], path.name)
        before = result["groups"][0]["before"]
        self.assertEqual((before["unexpected"], before["missing"]), (["L01"], ["L02"]))
        for code, counts in (("L01", (0, 1, 0, 1)), ("L02", (0, 0, 1, 1)), ("L03", (0, 0, 0, 2))):
            self.assertEqual(result["by_rule"][code], {"label": evaluator.RULES[code],
                                                      **evaluator.confusion(*counts)})

    def test_unlabelled_or_malformed_rows_must_not_pass(self):
        for bad in ({"text": "柜台落灰。"}, {"text": "静帧", "expected": None},
                    {"text": 9, "expected": []}, {"text": "", "expected": []},
                    {"text": "\ud800", "expected": []}, {"text": "电影感，8K。", "expected": ["L01"]},
                    {"text": "纸片落下。", "expected": ["L99"]},
                    {"text": "纸片落下。", "expected": ["L01", "L01"]},
                    {"text": "纸片落下。", "expected": [{}]},
                    {"table": "没有提供上下文", "expected": []},
                    {"text": "稿件", "table": "两稿", "expected": []}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.data["groups"][0]["after"] = bad
                evaluator.evaluate(self.data)

    def test_reject_invalid_schema_and_unpaired_groups(self):
        for invalid in ({"source": "production"}, {"schema": True}, {"groups": []},
                        {"groups": 1}, {"extra": "unexpected"}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                evaluator.evaluate({**self.data, **invalid})
        for field in ("line", "split", "shot", "before", "after"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                copy = deepcopy(self.data)
                del copy["groups"][0][field]
                evaluator.evaluate(copy)

    def test_same_shot_or_relabelled_input_cannot_leak_across_splits(self):
        second = deepcopy(self.data["groups"][0])
        second["split"] = "holdout"
        self.data["groups"].append(second)
        with self.assertRaisesRegex(ValueError, "shot"):
            evaluator.evaluate(self.data)
        second["shot"] = "别名"
        second["before"]["text"] = "  电影感，８Ｋ。  "
        with self.assertRaisesRegex(ValueError, "develop.*holdout"):
            evaluator.evaluate(self.data)

    def test_cli_rejects_duplicate_keys_and_missing_input(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "bad.json"
            self.assertFalse(json.loads(self.cli("run", path, "--json", code=2))["ok"])
            path.write_text('{"schema": 1, "schema": 1}', encoding="utf-8")
            data = json.loads(self.cli("run", path, "--json", code=2))
            self.assertIn("重复", data["findings"][0]["msg"])
            self.data["groups"][0]["shot"] = "\ud800"
            path.write_text(json.dumps(self.data), encoding="utf-8")
            self.assertFalse(json.loads(self.cli("run", path, "--json", code=2))["ok"])
        self.cli(code=2)
        self.cli("--selftest")

    def test_confusion_denominators_and_real_rule_hits(self):
        self.assertIsNone(evaluator.confusion(0, 0, 4, 0)["precision"])
        self.assertIsNone(evaluator.confusion(0, 1, 0, 0)["recall"])
        metrics = evaluator.confusion(2, 2, 3, 5)
        self.assertEqual((metrics["precision"], metrics["recall"]), (0.5, 0.4))
        for count in (-1, 1.5, True):
            with self.assertRaises(ValueError):
                evaluator.confusion(0, count, 0, 0)
        self.assertEqual(evaluator.rule_hits("电影感，镜头推近，8K。"), ["L01", "L02"])
        self.assertEqual(evaluator.rule_hits("她向前迈步。", walk=True), ["L05"])

    def test_rule_hash_is_independent_of_platform_line_endings(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "lint_prompt.py"
            with patch.object(evaluator.lint_prompt, "__file__", str(path)):
                path.write_bytes(b"\xef\xbb\xbfa\r\nb\r\n")
                self.assertEqual(evaluator.rules_sha256(), hashlib.sha256(b"a\nb\n").hexdigest())
