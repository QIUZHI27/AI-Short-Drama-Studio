"""取消实耗与失败重抽分别计费。验证旧台账、真实 CLI 及重试回放。"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts import studio, task_ledger

TOOL = Path(task_ledger.__file__)


class TaskCostTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = task_ledger.ledger_path(self.root)

    def cli(self, action, *args, code=0):
        scope = [] if action in ("report", "recover") else ["--unit", "第1集", "--shot", "组01"]
        cp = subprocess.run([sys.executable, "-B", "-X", "utf8", TOOL, action, self.root, *scope, *args],
                            capture_output=True, check=False, encoding="utf-8", timeout=20)
        self.assertEqual(cp.returncode, code, cp.stderr + cp.stdout)
        return cp.stdout

    def history(self, rows):
        self.path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    def test_paid_cancellation_retry_and_stale_receipts(self):
        self.cli("submit")
        cancel = ("--attempt", "1", "--status", "cancelled", "--actual-credits", "13")
        self.cli("result", *cancel)
        self.cli("result", *cancel, code=3)
        first = json.loads(self.cli("report", "--json"))
        self.assertEqual((first["cancelled_credits"], first["total_credits"], first["pending"]), (13, 13, 0))
        self.assertEqual((first["spent"], first["wasted"], first["waste_share"]), (0, 0, 0))
        self.cli("submit")
        self.cli("result", *cancel, code=3)
        pending = json.loads(self.cli("recover", "--json"))["tasks"][0]
        self.assertEqual((pending["attempts"], pending["cancelled_credits"]), (2, 13))
        self.cli("result", "--attempt", "2", "--status", "failed", "--actual-credits", "7")
        self.cli("submit")
        self.cli("result", "--attempt", "3", "--status", "success", "--actual-credits", "20")
        report = json.loads(self.cli("report", "--json"))
        self.assertEqual((report["spent"], report["wasted"], report["cancelled_credits"]), (20, 7, 13))
        self.assertEqual((report["total_credits"], report["waste_share"], report["waste_ratio"]), (40, .175, .35))
        self.assertEqual(report, studio.cost_summary(self.root))
        self.assertEqual(len(self.path.read_bytes().splitlines()), 6)

    def test_legacy_cancel_and_fractional_cost_by_episode(self):
        old = {"event": "submit", "unit": "第1集", "shot": "组01"}
        new = {**old, "unit": "第2集"}
        self.history([old, {**old, "event": "cancel"},
                      old, {**old, "event": "cancel", "actual_credits": None},
                      old, {**old, "event": "result", "status": "cancelled", "actual_credits": .25},
                      new, {**new, "event": "result", "status": "failed", "actual_credits": .75}])
        before = self.path.read_bytes()
        report = json.loads(self.cli("report", "--json"))
        self.assertEqual((report["total_credits"], report["waste_share"], report["bad_lines"]), (1, .75, 0))
        for unit, expected in (("第1集", (.25, .25, 0)), ("第2集", (0, .75, 1))):
            details = report["by_unit"][unit]
            self.assertEqual((details["cancelled_credits"], details["total_credits"], details["waste_share"]),
                             expected)
        text = self.cli("report")
        self.assertIn("合计 1 分 · 成功 0 分 · 失败重抽 0.75 分（占 75.0%） · 取消实耗 0.25 分", text)
        self.assertIn("第1集 · 合计 0.25 分", text)
        self.assertIn("第2集 · 合计 0.75 分", text)
        self.assertEqual(self.path.read_bytes(), before)

    def test_cancel_command_keeps_free_event_and_empty_totals(self):
        for i in range(2):
            if i:
                self.cli("submit", "--est-credits", "30")
                self.cli("cancel", "--attempt", "1")
                self.assertNotIn("actual_credits", json.loads(self.path.read_bytes().splitlines()[-1]))
            report = json.loads(self.cli("report", "--json"))
            self.assertEqual((report["cancelled_credits"], report["total_credits"], report["waste_share"]),
                             (0, 0, 0))

    def test_invalid_and_duplicate_cancellations_do_not_inflate_cost(self):
        start = {"event": "submit", "unit": "第1集", "shot": "组01", "attempt": 1}
        cancel = {**start, "event": "cancel", "actual_credits": 5}
        self.history([start, {**cancel, "actual_credits": -1}, cancel, cancel,
                      {**start, "attempt": 2}, cancel])
        state, bad = task_ledger.load_state(self.root)
        report = task_ledger.summarize(state, bad)
        self.assertEqual((report["cancelled_credits"], report["bad_lines"], report["pending"]), (5, 3, 1))
