"""连续性随全项目检查执行，改动仅在临时副本里发生。"""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from scripts import studio


class StudioContinuityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "作品"
        shutil.copytree(Path(__file__).resolve().parents[1] / "examples" / "continuity", self.root)
        self.book = self.root / "_continuity.json"

    def test_cold_warm_and_cross_episode_jump(self):
        serial = studio.run_check(self.root, jobs=1)
        self.assertTrue(serial["ok"], serial)
        self.assertEqual(serial["summary"]["passed"], 5)
        cold = studio.run_check(self.root, jobs=4, incremental=True)
        self.assertTrue(cold["ok"], cold)
        self.assertEqual(cold["cache"]["bypassed"], 1)
        data = json.loads(self.book.read_text(encoding="utf-8"))
        first = next(row for row in data["shots"] if row["unit"] == "第2集")
        for section in ("entry", "exit"):
            first[section]["prop.铜钥匙.hand"] = "right"
        self.book.write_text(json.dumps(data), encoding="utf-8")
        warm = studio.run_check(self.root, jobs=4, incremental=True)
        self.assertFalse(warm["ok"])
        self.assertEqual(warm["cache"]["hits"], 4)
        failure, = [r for r in warm["results"] if not r["ok"]]
        self.assertTrue(failure["name"].startswith("continuity"))
        issue = next(f for f in failure["findings"] if f["rule"] == "CT3")
        self.assertEqual((issue["field"], issue["before"], issue["after"]), ("prop.铜钥匙.hand", "left", "right"))
        self.assertEqual((issue["previous"], issue["shot"]), ("第1集/4", "第2集/1"))

    def test_invalid_book_blocks_but_legacy_project_stays_compatible(self):
        self.book.write_text('{"version":1,', encoding="utf-8")
        problem = studio.run_check(self.root)
        self.assertFalse(problem["ok"])
        self.assertEqual(problem["results"][-1]["findings"][0]["rule"], "CT0")
        self.book.unlink()
        legacy = studio.run_check(self.root)
        self.assertTrue(legacy["ok"])
        self.assertEqual(legacy["summary"]["total"], 4)
