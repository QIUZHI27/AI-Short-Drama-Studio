"""跨脚本评测。测试产物仅为普通字节，绝不运行视频生成或自动登记真实审片。"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts import generation_trace, manifest, quality_report, review_ledger

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


class QualityReportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "07_分镜" / "第1集"
        self.folder.mkdir(parents=True)
        self.spec = {"model": "demo", "model_version": "v1", "width": 960, "height": 544,
                     "frames": 96, "fps": 24, "seed": 42, "prompt": "她朝前走，白鞋沿地砖移动。"}

    def cli(self, tool, action, *args, code=0):
        cp = subprocess.run([sys.executable, "-X", "utf8", SCRIPTS / (tool + ".py"),
                             action, self.root, *map(str, args)], capture_output=True,
                            check=False, encoding="utf-8", timeout=30)
        self.assertEqual(code, cp.returncode, cp.stdout + cp.stderr)
        self.assertNotIn("Traceback", cp.stderr)
        return cp.stdout

    def submit(self, n=1, shot="A", status="success", credits=6):
        spec = f"{shot}.json"
        (self.root / spec).write_text(json.dumps(self.spec), encoding="utf-8")
        args = ("--unit", "第1集", "--shot", shot)
        self.cli("task_ledger", "submit", *args, "--input-spec", spec)
        if status == "pending":
            return
        artifact = self.folder / f"{shot}-{n}.bin"
        output = ()
        if status == "success":
            artifact.write_bytes(f"output {shot}-{n}".encode())
            output = ("--artifact", artifact.relative_to(self.root))
        self.cli("task_ledger", "result", *args, "--attempt", n, "--status", status,
                 "--actual-credits", credits, *output)
        return artifact

    def mark(self, n, verdict, *extra, shot="A", code=0):
        args = ("--attempt", n) if n else ()
        self.cli("review_ledger", "mark", "--shot", "第1集/" + shot, "--verdict", verdict,
                 "--note", "核对记录", *args, *extra, code=code)

    def test_revision_confusion_and_cost_are_bound_to_correct_attempt(self):
        self.submit()
        self.mark(1, "fail", "--symptom", "F07", "--symptom", "F19", "--line", "walk")
        self.spec["prompt"] = "她朝前走，脚跟先落地，左右脚交替，始终有一只脚着地。"
        self.submit(2)
        self.mark(2, "pass", "--line", "walk", "--checked", "F07", "--usable-seconds", 3)
        self.cli("review_ledger", "gate")
        data = self.cli("prompt_eval", "report", "--json")
        self.assertNotIn("朝前走", data)
        self.assertNotIn("核对记录", data)
        report = json.loads(data)
        self.assertEqual(report["metrics"]["first_usable_rate"], 0)
        self.assertEqual(report["metrics"]["retry_rate"], 1)
        self.assertEqual(report["metrics"]["credits_per_usable_second"], 4)
        self.assertEqual(report["metrics"]["prompt_only_pairs"], 1)
        self.assertEqual(report["by_symptom"]["F07"]["risk"]["tp"], 1)
        self.assertEqual(report["by_symptom"]["F07"]["risk"]["tn"], 1)
        self.assertEqual(report["by_symptom"]["F19"], {"observed": 1, "checked": 1})
        self.assertEqual(report["revisions"][0]["symptoms_resolved"], ["F07"])
        self.assertIn("脚跟先落地", self.cli("prompt_eval", "report", "--show-diff"))
        # 事后复审旧片不会冲掉当前版本。
        self.mark(1, "fail", "--symptom", "F19")
        self.cli("review_ledger", "gate")

    def test_pending_new_result_provisional_or_changed_file_cannot_inherit_pass(self):
        self.submit()
        self.mark(1, "pass", "--usable-seconds", 2)
        artifact = self.submit(2)
        self.cli("review_ledger", "gate", code=1)
        self.mark(None, "pass", code=2)
        self.mark(2, "pass", "--file", "A-1.bin", code=2)
        self.mark(2, "provisional", "--checked", "F10")
        draft = quality_report.report(self.root)
        self.assertEqual(draft["summary"]["unreviewed"], 1)
        self.assertEqual(draft["by_symptom"]["F10"]["checked"], 0)
        self.assertIsNone(draft["metrics"]["credits_per_usable_second"])
        self.cli("review_ledger", "gate", code=1)
        self.mark(2, "pass")
        self.cli("review_ledger", "gate")
        self.assertIsNone(quality_report.report(self.root)["metrics"]["credits_per_usable_second"])
        artifact.write_bytes(b"different bytes")
        self.mark(2, "pass", code=2)
        self.cli("review_ledger", "gate", code=1)
        self.assertIsNone(json.loads(self.cli("prompt_eval", "report", "--json", code=1))["metrics"])

    def test_no_false_causal_claim_or_double_count(self):
        self.submit()
        self.mark(1, "pass", "--checked", "F07", "--line", "walk")
        self.spec.update(seed=99, prompt="她走进门，脚跟先落地。")
        self.submit(2)
        self.mark(2, "fail", "--symptom", "F07", "--line", "walk")
        self.mark(2, "fail", "--symptom", "F07", "--line", "walk")
        data = quality_report.report(self.root)
        self.assertEqual(data["metrics"]["prompt_only_pairs"], 0)
        self.assertEqual(data["revisions"][0]["changed"], ["prompt", "seed"])
        stats = data["by_symptom"]["F07"]["risk"]
        self.assertEqual((stats["n"], stats["fp"], stats["fn"]), (2, 1, 1))
        self.assertEqual((stats["false_alarm_rate"], stats["miss_rate"]), (1, 1))
        self.assertIsNone(data["by_symptom"]["F05"]["risk"]["recall"])

    def test_mixed_outcomes_no_fake_denominators(self):
        empty = quality_report.report(self.root)
        self.assertIsNone(empty["metrics"]["first_usable_rate"])
        self.assertIsNone(empty["metrics"]["credits_per_usable_second"])
        self.submit(status="failed", credits=3)
        self.submit(2, status="cancelled", credits=1)
        self.submit(3)
        self.mark(3, "pass", "--usable-seconds", 2)
        self.submit(shot="B")
        report = quality_report.report(self.root)
        self.assertEqual(report["metrics"]["first_known"], 1)
        self.assertEqual(report["metrics"]["review_coverage"], 0.5)
        self.assertIsNone(report["metrics"]["credits_per_usable_second"])
        self.mark(1, "pass", "--usable-seconds", 2, shot="B")
        self.assertEqual(quality_report.report(self.root)["metrics"]["credits_per_usable_second"], 4)
        self.submit(shot="C", status="pending")
        self.assertIsNone(quality_report.report(self.root)["metrics"]["credits_per_usable_second"])

    def test_bad_labels_and_mismatched_reviews_are_not_counted(self):
        self.submit()
        self.mark(1, "pass", "--symptom", "F11", code=2)
        self.mark(1, "pass", "--usable-seconds", "NaN", code=2)
        self.mark(1, "pass", "--usable-seconds", 4000, code=2)
        self.mark(1, "fail", "--usable-seconds", 1, code=2)
        self.mark(1, "pass", "--checked", "F20")
        path = review_ledger.ledger_path(self.root)
        event = json.loads(path.read_bytes())
        event["input_sha256"] = "a" * 64
        path.write_text(json.dumps(event), encoding="utf-8")
        self.cli("review_ledger", "gate", code=1)
        report = quality_report.report(self.root)
        self.assertFalse(report["ok"])
        self.assertIsNone(report["metrics"])
        self.assertEqual(report["findings"][0]["rule"], "Q02")

    def test_legacy_then_tracked_counts_retry_without_inventing_a_unit_price(self):
        args = ("--unit", "第1集", "--shot", "A")
        self.cli("task_ledger", "submit", *args)
        self.cli("task_ledger", "result", *args, "--status", "failed", "--actual-credits", 36)
        self.submit(2)
        self.mark(2, "pass", "--usable-seconds", 3)
        metrics = quality_report.report(self.root)["metrics"]
        self.assertEqual(metrics["retry_rate"], 1)
        self.assertEqual(metrics["partial_history_shots"], ["第1集/A"])
        self.assertIsNone(metrics["credits_per_usable_second"])
        self.assertIsNone(metrics["first_usable_rate"])

    def test_two_shots_cannot_share_one_approved_file(self):
        artifact = self.submit()
        self.mark(1, "pass", "--usable-seconds", 4)
        self.submit(shot="B", status="pending")
        self.cli("task_ledger", "result", "--unit", "第1集", "--shot", "B",
                 "--attempt", 1, "--status", "success", "--actual-credits", 6,
                 "--artifact", artifact.relative_to(self.root))
        self.mark(1, "pass", "--usable-seconds", 4, shot="B")
        self.assertIn("G05", self.cli("review_ledger", "gate", code=1))
        data = quality_report.report(self.root)
        self.assertIsNone(data["metrics"])
        self.assertEqual(data["findings"][0]["rule"], "Q04")

    def test_versioned_filenames_do_not_create_extra_shots_without_manifest(self):
        clips = self.folder / "视频段"
        clips.mkdir()
        for n in (1, 2):
            self.submit(n, status="pending")
            output = clips / f"A-v{n}.mp4"
            output.write_bytes(f"placeholder-{n}".encode())
            self.cli("task_ledger", "result", "--unit", "第1集", "--shot", "A", "--attempt", n,
                     "--status", "success", "--actual-credits", 8, "--artifact", output.relative_to(self.root))
            self.mark(n, "pass")
        self.assertEqual(review_ledger.analyze(self.root)[0], ["第1集/A"])
        self.cli("review_ledger", "gate")
        (clips / "B.mp4").write_bytes(b"other clip")
        self.assertIn("第1集/B", self.cli("review_ledger", "gate", code=1))

    def test_correct_filename_in_wrong_episode_is_rejected(self):
        output = self.submit()
        row = {"shot": "A", "file": output.name, "status": "定稿"}
        (self.folder / "_manifest.json").write_text(json.dumps({"shots": [row]}), encoding="utf-8")
        with self.subTest("清单的集号与真实回执冲突"):
            issues = manifest.trace_issues(self.root, [{"unit": "第2集", "shot": "A", "attempt": 1,
                                                       "artifact": output.relative_to(self.root).as_posix()}])
            self.assertIn("集号", issues[0])

    def test_preview_precondition_and_private_history(self):
        spec = self.root / "spec.json"
        self.spec.update(negative_prompt="不要字幕", parameters={"adapter": "本地版本"})
        spec.write_text(json.dumps(self.spec), encoding="utf-8")
        scope = ("--unit", "第1集", "--shot", "A")
        args = ("--input-spec", "spec.json")
        preview = self.cli("generation_trace", "preview", *args, "--json")
        self.assertNotIn("不要字幕", preview)
        self.assertNotIn("本地版本", preview)
        digest = json.loads(preview)["input_sha256"]
        self.assertEqual(len(digest), 64)
        spec.write_text(json.dumps(dict(self.spec, seed=99)), encoding="utf-8")
        self.cli("task_ledger", "submit", *scope, *args, "--expect-input-sha", digest, code=3)
        self.assertFalse((self.root / "_tasks.jsonl").exists())
        spec.write_text(json.dumps(self.spec), encoding="utf-8")
        self.cli("task_ledger", "submit", *scope, *args, "--expect-input-sha", digest)
        spec.write_text("{}", encoding="utf-8")
        public = self.cli("generation_trace", "show", *scope, "--attempt", 1, "--json")
        self.assertNotIn("白鞋", public)
        self.assertNotIn("本地版本", public)
        self.assertEqual(json.loads(public)["input_sha256"], digest)
        private = self.cli("generation_trace", "show", *scope, "--include-content", "--json")
        self.assertEqual(json.loads(private)["trace"]["prompt"], self.spec["prompt"])
        self.cli("generation_trace", "show", *scope, "--attempt", 2, code=2)

    def test_manifest_binding_and_studio_detect_real_drift(self):
        output = self.submit()
        row = {"shot": "A", "file": output.name, "status": "定稿",
               "prompt_sha256": manifest.prompt_hash(self.spec["prompt"])}
        mf = self.folder / "_manifest.json"
        mf.write_text(json.dumps({"shots": [row]}), encoding="utf-8")
        self.assertTrue(generation_trace.verify(self.root)["ok"])
        row["prompt_sha256"] = manifest.prompt_hash("改写")
        mf.write_text(json.dumps({"shots": [row]}), encoding="utf-8")
        self.assertEqual(generation_trace.verify(self.root)["findings"][0]["rule"], "G05")
        row.update(file="B.bin", prompt_sha256="")
        mf.write_text(json.dumps({"shots": [row]}), encoding="utf-8")
        self.assertIn("产物路径", generation_trace.verify(self.root)["findings"][0]["msg"])
        self.spec["prompt"] = "白鞋停在门口。"
        (self.root / "A.json").write_text(json.dumps(self.spec), encoding="utf-8")
        for jobs in (1, 4):
            data = json.loads(self.cli("studio", "check", "--json", "--jobs", jobs, code=1))
            [trace] = [r for r in data["results"] if r["name"].startswith("generation_trace")]
            self.assertEqual([f["rule"] for f in trace["findings"]], ["G03", "G05"])


if __name__ == "__main__":
    unittest.main()
