"""用独立进程验证登记超时重试、跨尝试重放和请求冲突。"""
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts import commerce_jobs, quality_report, state_io, studio, task_ledger


class TaskRequestTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ledger = task_ledger.ledger_path(self.root)
        self.spec = {"model": "demo", "model_version": "1", "width": 960, "height": 544,
                     "frames": 48, "fps": 24, "seed": 42, "prompt": "不要输出这段私有正文"}
        self.source = self.root / "输入.json"
        self.source.write_text(json.dumps(self.spec), encoding="utf-8")
        self.video = self.root / "样片.bin"
        self.video.write_bytes(b"first")
        self.submit = ("submit", "--request-id", "submit-1", "--input-spec", self.source.name,
                       "--job-id", "J1", "--note", "私有备注")
        self.result = ("result", "--request-id", "receipt-1", "--attempt", "1", "--status", "success",
                       "--actual-credits", "8", "--artifact", self.video.name)

    def call(self, action, *args, code=0, shot="A", unit="第1集"):
        scope = () if action in ("report", "recover") else ("--unit", unit, "--shot", shot)
        before = self.ledger.read_bytes() if code and self.ledger.exists() else None
        cp = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", task_ledger.__file__, action, self.root,
             *scope, *args, "--json"], capture_output=True, check=False, encoding="utf-8", timeout=30)
        self.assertEqual(cp.returncode, code, cp.stdout + cp.stderr)
        self.assertNotIn("Traceback", cp.stderr)
        self.assertNotIn(self.spec["prompt"], cp.stdout + cp.stderr)
        self.assertNotIn("私有备注", cp.stdout + cp.stderr)
        if code:
            self.assertEqual(before, self.ledger.read_bytes() if self.ledger.exists() else None)
        data = json.loads(cp.stdout)
        if scope:
            self.assertIs(data["ok"], code == 0)
            if code:
                self.assertEqual(data["exit"], code)
                self.assertFalse(data["appended"])
            else:
                self.assertIs(data["replayed"], not data["appended"])
        return data

    def test_lost_fsync_confirmation_is_unknown_then_safe_to_replay(self):
        args = SimpleNamespace(root=self.root, unit="第1集", shot="A", request_id="submit-1", json=True,
                               input_spec=self.source.name, job_id="J1", model="", prompt_sha="",
                               force=False, est_credits=None, note="私有备注")
        response = io.StringIO()
        with (patch.object(state_io.os, "fsync", side_effect=OSError("私有磁盘信息")),
              contextlib.redirect_stdout(response)):
            self.assertEqual(task_ledger.cmd_submit(args), 4)
        self.assertNotIn("私有", response.getvalue())
        failure = json.loads(response.getvalue())
        self.assertFalse(failure["ok"])
        self.assertIsNone(failure["appended"])
        before = self.ledger.read_bytes()
        self.assertTrue(self.call(*self.submit)["replayed"])
        self.assertEqual(self.ledger.read_bytes(), before)
        self.assertEqual(len(before.splitlines()), 1)

    def test_concurrent_repeats_append_once_and_return_the_original_attempt(self):
        for args in (self.submit, self.result):
            with ThreadPoolExecutor(max_workers=6) as pool:
                replies = list(pool.map(lambda _, args=args: self.call(*args), range(6)))
            self.assertEqual(sum(r["appended"] for r in replies), 1)
            self.assertEqual({r["attempt"] for r in replies}, {1})
            self.assertEqual({r["request_id"] for r in replies}, {args[2]})
        self.assertEqual(len(self.ledger.read_bytes().splitlines()), 2)
        self.assertEqual(self.call("report")["total_credits"], 8)

    def test_replay_after_terminal_and_retry_cannot_move_latest_attempt(self):
        first = self.call(*self.submit)
        self.call(*self.result)
        self.assertTrue(self.call(*self.submit)["replayed"])
        later = self.call("submit", "--input-spec", self.source.name, "--request-id", "submit-2")
        self.assertEqual((first["attempt"], later["attempt"]), (1, 2))
        before = self.ledger.read_bytes()
        for args in ((*self.submit, "--force"), self.result):
            reply = self.call(*args)
            self.assertEqual((reply["attempt"], reply["replayed"]), (1, True))
        self.assertEqual(self.ledger.read_bytes(), before)
        self.assertEqual(self.call("recover")["tasks"][0]["attempts"], 2)

    def test_same_key_rejects_changed_target_content_and_cost(self):
        self.call(*self.submit)
        self.call(*self.submit, "--force", shot="B", code=3)
        self.call(*self.submit, unit="第2集", code=3)
        self.call("cancel", "--request-id", "submit-1", "--attempt", "1", code=3)
        self.call(*self.submit, "--est-credits", "9", code=3)
        self.call(*self.submit[:-1], "新备注", code=3)
        self.source.write_text(json.dumps({**self.spec, "seed": 12}), encoding="utf-8")
        self.call(*self.submit, "--force", code=3)
        self.call(*self.result)
        self.call(*self.result[:-3], "10", "--artifact", self.video.name, code=3)
        self.video.write_bytes(b"second")
        self.call(*self.result, code=3)

    def test_opt_in_requires_explicit_attempt_and_safe_identifiers(self):
        for value in ("", "x" * 65, "task/1", "sk-" + "a" * 44):
            self.call("submit", "--request-id", value, code=2)
        self.assertFalse(self.ledger.exists())
        self.call("submit", "--request-id", "add")
        self.call("cancel", code=2)
        self.call("cancel", "--request-id", "end", code=2)
        cancel = ("cancel", "--attempt", "1", "--request-id", "end")
        self.assertTrue(self.call(*cancel)["appended"])
        self.assertTrue(self.call(*cancel)["replayed"])
        self.call("submit")  # 原有未带请求号的调用保持原来的重复保护
        self.call("submit", code=3)
        self.call("cancel")

    def test_duplicate_key_on_disk_is_a_conflict_even_across_shots(self):
        self.call(*self.submit)
        row = json.loads(self.ledger.read_bytes())
        with self.ledger.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({**row, "shot": "B"}) + "\n")
        report = self.call("report")
        self.assertEqual((report["bad_lines"], report["shots"]), (1, 1))
        self.call(*self.submit, code=3)
        self.call(*self.result, code=3)

    def test_unreadable_submit_cannot_be_replaced_by_an_untracked_first_attempt(self):
        for tail in (b'{"event":"submit","request_id":"A","request_id":"B","unit":"E","shot":"A"}',
                     b'{"event":"submit","attempt":1,"trace":',
                     b'{"request_id":"A","note":"\xff',
                     br'{"\u0072equest_id":"a","\u0072equest_id":"b"}'):
            with self.subTest(tail=tail):
                self.ledger.write_bytes(tail)
                self.assertEqual(self.call("recover")["bad_lines"], 1)
                self.call("submit", "--force", code=3)
                self.assertEqual(self.ledger.read_bytes(), tail)

    def test_ambiguous_receipt_in_imported_ledger_cannot_close_forced_replacement(self):
        self.call("submit")
        self.call("submit", "--force")
        self.call("cancel", code=2)
        with self.ledger.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"unit": "第1集", "shot": "A", "event": "result",
                                     "status": "success", "actual_credits": 8}) + "\n")
        recovered = self.call("recover")
        self.assertEqual((recovered["pending"], recovered["bad_lines"]), (1, 1))
        self.assertEqual(recovered["superseded"][0]["attempt"], 1)
        self.assertEqual(self.call("report")["total_credits"], 0)
        self.call("cancel", "--attempt", "2", code=3)

    def test_forced_retry_retains_old_liability_and_settlement_never_closes_current(self):
        receipt = self.call(*self.submit)
        self.call("submit", "--force", "--input-spec", self.source.name, "--job-id", "J2")
        before = self.ledger.read_bytes()
        recover = self.call("recover")
        self.assertEqual(recover["pending"], 1)
        [prior] = recover["superseded"]
        self.assertEqual((prior["attempt"], prior["job_id"]), (1, "J1"))
        self.assertEqual(prior["input_sha256"], receipt["input_sha256"])
        self.assertFalse(self.call("recover", "--unit", "第2集")["superseded"])
        self.assertEqual(self.ledger.read_bytes(), before)
        self.call(*self.result, code=3)
        self.call("cancel", "--attempt", "1", code=3)
        with self.assertRaisesRegex(ValueError, "核销"):
            commerce_jobs.budget(self.root, [], 30)
        args = ("settle", "--status", "success", "--actual-credits", "5", "--attempt", "1")
        self.call(*args[:-1], "2", code=3)
        self.call(*args[:-1], "9", code=3)
        self.call(*args, shot="B", code=3)
        self.call(*args, "--request-id", "old-cost")
        self.assertTrue(self.call(*args, "--request-id", "old-cost")["replayed"])
        self.call(*args, code=3)
        current = self.call("recover")
        self.assertEqual(current["superseded"], [])
        [pending] = current["tasks"]
        self.assertEqual((pending["attempts"], pending["job_id"], pending["artifact"]), (2, "J2", ""))
        self.assertEqual(pending["last"], recover["tasks"][0]["last"])
        self.call("result", "--attempt", "2", "--status", "failed", "--actual-credits", "3")
        report = self.call("report")
        self.assertEqual((report["total_credits"], report["spent"], report["wasted"]), (8, 5, 3))
        self.assertEqual(report, studio.cost_summary(self.root))
        data = quality_report.report(self.root)
        self.assertEqual((data["metrics"]["unsettled"], data["metrics"]["tracked_credits"]), (0, 8))
        self.assertEqual((data["attempts"][0]["status"], data["attempts"][0]["settled_status"]),
                         ("superseded", "success"))
        self.assertEqual(data["summary"]["successful"], 0)

    def test_reconcile_multiple_old_attempts_after_current_completed(self):
        self.call("submit")
        self.call("submit", "--force")
        self.call("submit", "--force")
        self.call("cancel", code=2)
        self.call("result", "--attempt", "3", "--status", "success", "--actual-credits", "12")
        recovered = self.call("recover")
        self.assertEqual(recovered["pending"], 0)
        self.assertEqual([r["attempt"] for r in recovered["superseded"]], [1, 2])
        self.assertEqual(studio.cost_summary(self.root)["unsettled_superseded"], 2)
        self.call("settle", "--attempt", "2", "--status", "cancelled", "--actual-credits", "0.25")
        args = ("settle", "--attempt", "1", "--status", "failed", "--actual-credits", "2")
        with ThreadPoolExecutor(max_workers=4) as pool:
            replies = list(pool.map(lambda _: self.call(*args, "--request-id", "cost-1"), range(4)))
        self.assertEqual(sum(r["appended"] for r in replies), 1)
        self.call(*args[:-1], "7", "--request-id", "cost-1", code=3)
        cost = self.call("report")
        self.assertEqual((cost["total_credits"], cost["unsettled_superseded"]), (14.25, 0))
        self.assertEqual(cost["by_unit"]["第1集"]["cancelled_credits"], .25)
        self.assertEqual(task_ledger.history(self.root)[0][-1]["status"], "success")

    def test_forged_settlements_cannot_bind_a_current_attempt_or_invent_a_video(self):
        self.call(*self.submit)
        self.call("submit", "--input-spec", self.source.name, "--force")
        first = json.loads(self.ledger.read_bytes().splitlines()[0])
        ok = {"event": "settle", "unit": "第1集", "shot": "A", "status": "failed",
              "attempt": 1, "actual_credits": 2, "input_sha256": first["trace"]["sha256"]}
        wrong = [{**ok, "attempt": 2}, {**ok, "input_sha256": "f" * 64}, {**ok, "actual_credits": -1},
                 {**ok, "artifact": "A.bin"}, {k: v for k, v in ok.items() if k != "actual_credits"},
                 {k: v for k, v in ok.items() if k != "attempt"}]
        with self.ledger.open("a", encoding="utf-8") as stream:
            for row in [*wrong, ok, ok]:
                stream.write(json.dumps(row) + "\n")
        cost = self.call("report")
        self.assertEqual((cost["bad_lines"], cost["total_credits"], cost["pending"]), (len(wrong) + 1, 2, 1))
        self.assertEqual(cost["unsettled_superseded"], 0)
