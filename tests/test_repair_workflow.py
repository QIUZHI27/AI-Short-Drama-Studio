"""以临时文件验证从提交到推荐的真实命令路径。合成数据不用于估计模型质量。"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts import generation_trace, repair_catalog, review_ledger, task_ledger


class RepairWorkflowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.spec = self.root / "spec.json"
        self.write_spec()

    def write_spec(self, prompt="私有脚本", **options):
        data = {"model": "seedance", "model_version": "2.5", "provider": "test-provider", "seed": 17,
                "width": 960, "height": 544, "frames": 120, "fps": 24, "prompt": prompt,
                "parameters": {"mode": "t2v"}, **options}
        self.spec.write_text(json.dumps(data), encoding="utf-8")

    def cli(self, tool, action, *args, code=0):
        path = Path(task_ledger.__file__).with_name(tool + ".py")
        target = [] if action == "catalog" else [self.root]
        proc = subprocess.run([sys.executable, "-S", "-X", "utf8", path, action, *target, *args],
                              text=True, encoding="utf-8", capture_output=True, timeout=20, check=False)
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        if "--json" in args:
            for hidden in ("私有脚本", "私有笔记", str(self.root), "私人审片员"):
                self.assertNotIn(hidden, proc.stdout)
            return json.loads(proc.stdout)
        return proc.stdout

    def preview(self, *args):
        return self.cli("generation_trace", "preview", "--input-spec", "spec.json", "--symptom", "F19",
                        "--use-feedback", "--json", *args)

    def test_catalog_and_bad_labels_do_not_mutate_ledger(self):
        catalog = self.cli("prompt_eval", "catalog", "--json")["strategies"]
        self.assertEqual({i["symptom"] for i in catalog}, set(review_ledger.SYMPTOMS))
        self.assertTrue(all(i["action"] and i["check"] for i in catalog))
        self.assertEqual(len(catalog), len(repair_catalog.STRATEGIES))
        common = ("task_ledger", "submit", "--unit", "第1集", "--shot", "甲")
        tag = ("--strategy", "F19.contact")
        spec = ("--input-spec", self.spec.name)
        self.cli(*common, *tag, code=2)
        self.cli(*common, *spec, "--strategy", "F99.unknown", code=2)
        self.cli(*common, *spec, *tag, "--strategy", "F19.occlusion", code=2)
        self.cli(*common, *spec, *tag, code=3)
        self.assertFalse(task_ledger.ledger_path(self.root).exists())
        self.cli(*common, *spec)
        self.cli(*common, *spec, *tag, "--force", code=3)
        rows, bad = task_ledger.history(self.root)
        self.assertEqual((len(rows), bad), (1, 0))
        self.assertNotIn("strategy", rows[0])
        self.assertFalse(task_ledger._valid_event({"event": "cancel", "unit": "第1集", "shot": "甲",
                                                  "strategy": "F19.contact"}))
        self.assertFalse(task_ledger._valid_event({"event": "submit", "unit": "第1集", "shot": "甲",
                                                  "strategy": ["F19.contact"]}))

    def test_empty_sample_and_explicit_opt_in(self):
        info = self.preview()
        self.assertEqual(info["feedback"]["status"], "unavailable")
        self.assertEqual(info["feedback"]["candidates"], [])
        self.assertEqual(info["repairs"][0]["symptom"], "F19")
        self.assertEqual(self.cli("prompt_eval", "strategies", "--json", code=1)["strategies"], [])
        self.cli("generation_trace", "preview", "--input-spec", "spec.json", "--holdout-unit", "第2集", code=2)
        self.assertEqual(list(self.root.iterdir()), [self.spec])

    def review(self, shot, attempt, verdict, unit="第1集"):
        extra = ("--symptom", "F19", "--note", "私有笔记") if verdict == "fail" else ("--usable-seconds", "4")
        self.cli("review_ledger", "mark", "--shot", f"{unit}/{shot}", "--attempt", str(attempt),
                 "--verdict", verdict, "--checked", "F19", "--reviewer", "私人审片员", *extra)

    def test_actual_cli_pairing_feedback_is_scoped_and_reversible(self):
        for shot in ("取碗", "开锁"):
            key = ("--unit", "第1集", "--shot", shot)
            for n in (1, 2):
                path = self.root / f"{shot}-{n}.bin"
                path.write_bytes(path.name.encode())
                self.write_spec(f"私有脚本 {shot} " + ("右手伸向桌边。" if n == 1 else "指尖在边缘停住，手指扣紧。"))
                tag = ("--strategy", "F19.contact") if n == 2 else ()
                digest = generation_trace.capture(self.root, self.spec.name)["sha256"]
                self.cli("task_ledger", "submit", *key, "--input-spec", self.spec.name, "--expect-input-sha",
                         digest, *tag)
                self.cli("task_ledger", "result", *key, "--attempt", str(n), "--status", "success",
                         "--artifact", path.name, "--actual-credits", "7")
                self.review(shot, n, "fail" if n == 1 else "pass")
            if shot == "取碗":
                self.assertEqual(self.preview()["feedback"]["status"], "no_match")
        info = self.cli("generation_trace", "show", *key, "--json")
        self.assertEqual(info["strategy"], "F19.contact")
        self.assertEqual(info["input_sha256"], digest)
        self.assertNotIn("feedback", info)
        report = self.cli("prompt_eval", "strategies", "--json")
        self.assertEqual(report["summary"]["candidates"], 1)
        self.assertIn("F19.contact", self.cli("prompt_eval", "strategies"))
        self.assertEqual(report["strategies"][0]["added_credits"], 14)
        current = self.preview()
        history = self.cli("generation_trace", "show", *key, "--attempt", "1", "--use-feedback", "--json")
        self.assertEqual(history["feedback"], current["feedback"])
        candidate, = current["feedback"]["candidates"]
        self.assertEqual((candidate["strategy"], candidate["independent_shots"]), ("F19.contact", 2))
        self.assertEqual(candidate["credits_per_effective"], 7)
        self.assertIsNone(candidate["holdout"])
        self.assertEqual(self.preview("--line", "walk")["feedback"]["candidates"], [])
        for delta in ({"provider": "another"}, {"model_version": "2.0"}, {"parameters": {"mode": "m2v"}}):
            self.write_spec(**delta)
            self.assertEqual(self.preview()["feedback"]["status"], "no_match")
        self.write_spec()
        self.assertEqual(self.preview("--holdout-unit", "未审集")["feedback"]["status"], "unavailable")
        for n in (1, 2):
            self.write_spec(f"私有脚本 留出核对 {n}")
            other = ("--unit", "第2集", "--shot", "提灯")
            tag = ("--strategy", "F19.contact") if n == 2 else ()
            path = self.root / f"提灯-{n}.bin"
            path.write_bytes(path.name.encode())
            self.cli("task_ledger", "submit", *other, "--input-spec", self.spec.name, *tag)
            self.cli("task_ledger", "result", *other, "--attempt", str(n), "--status", "success",
                     "--artifact", path.name, "--actual-credits", "8")
            self.review("提灯", n, "fail", unit="第2集")
        separate = self.preview("--holdout-unit", "第2集")["feedback"]["candidates"]
        self.assertEqual(separate[0]["independent_shots"], 2)
        self.assertEqual(separate[0]["holdout"]["counterexamples"], 1)
        self.assertEqual(self.preview()["feedback"]["candidates"], [])
        self.review("开锁", 2, "fail")
        self.assertEqual(self.preview("--holdout-unit", "第2集")["feedback"]["candidates"], [])
        self.assertEqual(self.cli("prompt_eval", "strategies", "--json")["strategies"][0]["counterexamples"], 2)
