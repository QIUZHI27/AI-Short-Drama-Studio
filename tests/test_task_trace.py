"""生成任务输入、回执和历史尝试的关联校验。测试产物只用少量普通字节。"""
import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import manifest, task_ledger


class TaskTraceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ledger = task_ledger.ledger_path(self.root)
        self.spec = {"model": "seedance", "model_version": "2.5", "prompt": "檐下传来三下敲击声。",
                     "seed": 42, "width": 960, "height": 544, "frames": 96, "fps": 24}
        self.spec_name = "输入.json"
        (self.root / self.spec_name).write_text(json.dumps(self.spec, ensure_ascii=False), encoding="utf-8")
        self.artifact = self.root / "产物.mp4"
        self.artifact.write_bytes(b"sample output bytes")
        self.job_id = "task-1234567890123456_01.a"
        self.tracked = ("--input-spec", self.spec_name, "--job-id", self.job_id)
        self.success = ("--status", "success", "--actual-credits", "9")

    def cli(self, action, *args, unit="第1集", shot="组01", code=0):
        before = self.ledger.read_bytes() if self.ledger.exists() else None
        scope = [] if action in ("report", "recover") else ["--unit", unit, "--shot", shot]
        cp = subprocess.run([sys.executable, "-B", "-X", "utf8", task_ledger.__file__,
                             action, self.root, *scope, *args],
                            check=False, capture_output=True, encoding="utf-8", timeout=20)
        self.assertEqual(cp.returncode, code, cp.stdout + cp.stderr)
        self.assertNotIn("Traceback", cp.stderr)
        self.assertNotIn(self.spec["prompt"], cp.stdout + cp.stderr)
        if code or not scope:
            self.assertEqual(self.ledger.read_bytes() if self.ledger.exists() else None, before)
        return cp.stdout

    def test_capture_recover_and_result_use_submitted_trace(self):
        self.cli("submit", *self.tracked)
        event = json.loads(self.ledger.read_bytes())
        self.assertEqual(event["model"], self.spec["model"])
        self.assertEqual(event["prompt_sha256"], manifest.prompt_hash(self.spec["prompt"]))
        current = json.loads(self.cli("recover", "--json"))["tasks"][0]
        self.assertEqual(current["job_id"], self.job_id)
        self.assertEqual(current["input_sha256"], event["trace"]["sha256"])
        self.assertNotIn("trace", current)
        self.cli("recover")
        self.cli("report", "--json")
        self.cli("report")
        (self.root / self.spec_name).unlink()
        self.cli("result", *self.success, "--attempt", "1", "--artifact", self.artifact.name)
        receipt = json.loads(self.ledger.read_bytes().splitlines()[-1])
        digest = hashlib.sha256(self.artifact.read_bytes()).hexdigest()
        self.assertEqual(receipt["input_sha256"], current["input_sha256"])
        self.assertEqual(receipt["artifact_sha256"], digest)
        rows, bad = task_ledger.history(self.root)
        self.assertEqual(bad, 0)
        self.assertEqual(rows, [{"unit": "第1集", "shot": "组01", "attempt": 1, "status": "success",
                                 "model": "seedance", "prompt_sha256": event["prompt_sha256"],
                                 "trace": event["trace"], "artifact": self.artifact.name,
                                 "artifact_sha256": digest, "job_id": self.job_id, "actual_credits": 9}])

    def test_must_explicitly_link_tracked_receipts(self):
        self.cli("submit", *self.tracked)
        self.cli("result", *self.success, "--artifact", self.artifact.name, code=2)
        self.cli("cancel", code=2)
        self.cli("result", *self.success, "--attempt", "1", code=2)
        self.cli("result", *self.success, "--attempt", "1", "--artifact", "../外部.mp4", code=2)
        self.cli("cancel", "--attempt", "1")
        submit, cancel = (json.loads(line) for line in self.ledger.read_bytes().splitlines())
        self.assertEqual(cancel["input_sha256"], submit["trace"]["sha256"])
        self.assertEqual(task_ledger.history(self.root)[0][0]["status"], "cancelled")

    def test_conflicts_or_unsafe_metadata_do_not_append(self):
        for args in (("--prompt-sha", "bogus"), ("--model", "other"), ("--job-id", "raw url/?a=1"),
                     ("--job-id", "A" * 65), ("--job-id", ""), ("--job-id", "sk-" + "a" * 38)):
            with self.subTest(args=args):
                self.cli("submit", "--input-spec", self.spec_name, *args, code=2)
        self.cli("submit", "--input-spec", str(self.root / self.spec_name), code=2)
        self.cli("submit", *self.tracked, unit="第1集/场1", code=2)
        self.cli("submit", *self.tracked, shot="场1\\组01", code=2)
        self.cli("submit", *self.tracked, "--model", "seedance",
                 "--prompt-sha", manifest.prompt_hash(self.spec["prompt"]))
        self.assertEqual(len(self.ledger.read_bytes().splitlines()), 1)

    def test_history_is_ordered_and_only_pending_attempts_are_superseded(self):
        self.cli("submit", *self.tracked)
        self.cli("submit", "--job-id", "legacy", shot="组02")
        self.cli("submit", *self.tracked, "--force")
        self.cli("cancel", "--attempt", "1", code=3)
        self.cli("result", "--attempt", "2", "--status", "failed", "--actual-credits", "3")
        self.cli("result", *self.success, shot="组02")
        self.cli("submit", "--input-spec", self.spec_name)
        rows, bad = task_ledger.history(self.root)
        self.assertEqual(bad, 0)
        self.assertEqual([(r["shot"], r["attempt"], r["status"]) for r in rows], [
            ("组01", 1, "superseded"), ("组02", 1, "success"),
            ("组01", 2, "failed"), ("组01", 3, "pending")])
        self.assertEqual([r["actual_credits"] for r in rows], [0, 9, 3, 0])
        self.assertIsNone(rows[1]["trace"])
        self.assertIsNotNone(rows[3]["trace"])
        self.assertEqual(rows[3]["job_id"], "")
        self.assertEqual(json.loads(self.cli("report", "--json"))["total_credits"], 12)

    def test_same_shot_cannot_revert_to_untracked_after_upgrade(self):
        self.cli("submit")
        self.cli("cancel")
        self.cli("submit", *self.tracked)
        self.cli("submit", "--force", code=3)
        self.cli("result", *self.success, "--attempt", "2", "--artifact", self.artifact.name)
        self.cli("submit", "--job-id", "new-run", code=3)
        self.cli("submit", shot="组02")
        old = {"unit": "第1集", "shot": "组01", "attempt": 3}
        with self.ledger.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({**old, "event": "submit"}) + "\n")
            stream.write(json.dumps({**old, "event": "result", "status": "success", "actual_credits": 99}) + "\n")
        rows, bad = task_ledger.history(self.root)
        self.assertEqual(bad, 2)
        self.assertEqual([r["status"] for r in rows], ["cancelled", "success", "pending"])
        self.assertIsNotNone(rows[1]["trace"])
        self.assertEqual(json.loads(self.cli("report", "--json"))["total_credits"], 9)

    def test_malformed_or_misbound_records_cannot_close_pending_or_charge(self):
        self.cli("submit", *self.tracked)
        submit = json.loads(self.ledger.read_bytes())
        self.cli("result", *self.success, "--attempt", "1", "--artifact", self.artifact.name)
        result = json.loads(self.ledger.read_bytes().splitlines()[-1])
        invalid = [{k: v for k, v in result.items() if k != omit}
                   for omit in ("event", "input_sha256", "artifact", "artifact_sha256", "attempt", "actual_credits")]
        invalid.extend([{**result, "input_sha256": "0" * 64}, {**result, "attempt": 2},
                        {**result, "artifact_sha256": "short"}, {**result, "artifact": "../escape.mp4"},
                        {**submit, "unit": "第1集/场1"}, {**submit, "shot": "场1\\组01"},
                        {**submit, "attempt": 2, "prompt_sha256": "wrong"},
                        {**submit, "attempt": 2, "trace": {**submit["trace"], "seed": 43}}])
        self.ledger.write_text("".join(json.dumps(ev) + "\n" for ev in [submit, *invalid]), encoding="utf-8")
        rows, bad = task_ledger.history(self.root)
        self.assertEqual((len(rows), bad, rows[0]["status"]), (1, len(invalid), "pending"))
        report = json.loads(self.cli("report", "--json"))
        self.assertEqual((report["bad_lines"], report["pending"], report["total_credits"]), (len(invalid), 1, 0))
        self.cli("result", *self.success, "--attempt", "1", "--artifact", self.artifact.name, code=3)
        self.cli("cancel", "--attempt", "1", code=3)
        self.cli("submit", *self.tracked, "--force", code=3)

    def test_corruption_cannot_reuse_attempt_or_silently_drop_tracking(self):
        self.ledger.write_text("broken\n", encoding="utf-8")
        self.cli("submit", *self.tracked, code=3)
        self.cli("submit", "--job-id", "legacy", code=3)
        self.cli("submit")  # 纯旧账没有跟踪字段，保留原有兼容处理
        with self.ledger.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"unit": "第1集", "shot": "组01", "attempt": 2,
                                     "event": "submit", "trace": {}}) + "\n")
        self.cli("cancel", "--attempt", "1", code=3)
        self.cli("submit", "--force", code=3)
        rows, bad = task_ledger.history(self.root)
        self.assertEqual((len(rows), bad, rows[0]["status"]), (1, 2, "pending"))

    def test_legacy_attempt_does_not_accept_another_tasks_linked_receipt(self):
        self.cli("submit")
        forged = {"event": "cancel", "unit": "第1集", "shot": "组01", "attempt": 1, "input_sha256": "0" * 64}
        with self.ledger.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(forged) + "\n")
        rows, bad = task_ledger.history(self.root)
        self.assertEqual((rows[0]["status"], bad), ("pending", 1))
        self.assertEqual(task_ledger.load_state(self.root)[1], bad)

    def test_io_failure_does_not_expose_details_or_write_receipt(self):
        self.cli("submit", *self.tracked)
        before = self.ledger.read_bytes()
        args = argparse.Namespace(root=self.root, unit="第1集", shot="组01", status="success",
                                  actual_credits=3, attempt=1, artifact=self.artifact.name, note="")
        with patch.object(task_ledger.generation_trace, "hash_file", side_effect=OSError("private payload")), \
                patch("sys.stderr") as err:
            self.assertEqual(task_ledger.cmd_result(args), 4)
            self.assertNotIn("private payload", str(err.write.call_args_list))
        self.assertEqual(self.ledger.read_bytes(), before)
