"""仅替换媒体测量后端，真实解析参数、文件清单和验收结果。"""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from scripts import qa_batch


class BatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.manifest = self.root / "_manifest.json"
        self.shots = []
        for name in ("A", "B"):
            path = self.root / f"{name}.mp4"
            path.touch()
            self.shots.append({"shot": name, "file": path.name, "status": "定稿",
                               "script_version": "v1", "scene_state": "S-01",
                               "prompt_sha256": "abc123abc123"})
        self.rows = [{"seam": 1, "from": "A", "to": "B", "score": 0.4, "ssim": 0.2,
                      "dlum": 0.0, "dhue": 0.0, "dsat": 0.0, "flow": None}]
        self.metrics = SimpleNamespace(
            check_pairs=Mock(return_value=self.rows), fmt_table=Mock(return_value="接缝 1"),
            TH_DLUM=0.03, TH_DHUE=0.06, TH_DSAT=0.01, TH_FLOW=0.55)

    def save(self, **metadata):
        self.manifest.write_text(json.dumps({"shots": self.shots, **metadata}), encoding="utf-8")

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with (patch.object(qa_batch, "cs", self.metrics),
              patch.object(sys, "argv", ["qa_batch.py", str(self.root), *args]),
              contextlib.redirect_stdout(out), contextlib.redirect_stderr(err),
              self.assertRaises(SystemExit) as stopped):
            qa_batch.main()
        return stopped.exception.code, out.getvalue(), err.getvalue()

    def test_failed_manifest_all_formats_keep_measurements(self):
        self.shots[1].update(status="候选", script_version="v2")
        self.save()
        code, out, err = self.cli("--json")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out), self.rows)
        self.assertIn("非定稿", err)
        self.assertIn("脚本版本不一致", err)
        code, out, _ = self.cli("--report-json")
        report = json.loads(out)
        self.assertEqual(code, 1)
        self.assertFalse(report["ok"])
        self.assertFalse(report["manifest_ok"])
        self.assertEqual(report["seams"], self.rows)
        self.assertEqual(report["summary"]["fail"], 2)
        self.assertFalse(list(self.root.glob("*.md")))
        path = self.root / "底账.md"
        code, _, _ = self.cli("--out", str(path))
        self.assertEqual(code, 1)
        self.assertIn("非定稿", path.read_text(encoding="utf-8"))

    def test_no_manifest_is_unverified(self):
        code, out, err = self.cli("--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), self.rows)
        self.assertIn("未核对", err)
        code, out, _ = self.cli("--report-json")
        report = json.loads(out)
        self.assertEqual(code, 0)
        self.assertIsNone(report["manifest_ok"])
        self.assertEqual(report["summary"], {"fail": 0, "warn": 1, "total": 1})

    def test_invalid_manifest_does_not_count_as_missing(self):
        self.manifest.write_text("{", encoding="utf-8")
        code, out, _ = self.cli("--report-json")
        report = json.loads(out)
        self.assertEqual(code, 1)
        self.assertFalse(report["manifest_ok"])
        self.assertIn("清单读取失败", report["findings"][0]["msg"])

    def test_unlisted_missing_and_duplicate_paths(self):
        self.shots.append(dict(self.shots[0], shot="A2"))
        self.shots[1]["file"] = "B.mov"
        (self.root / "B.mov").touch()
        self.save()
        code, out, err = self.cli("--json", "--pattern", "*.mp4")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out), self.rows)
        self.assertIn("参检视频未登记：B.mp4", err)
        self.assertIn("清单视频未参检：B.mov", err)
        self.assertIn("视频重复登记：A.mp4", err)

    def test_threshold_and_transition_only_warn(self):
        self.save()
        self.rows[0].update(dlum=0.05, transition={"type": "gradual"})
        code, out, _ = self.cli("--report-json")
        report = json.loads(out)
        self.assertEqual(code, 0)
        self.assertTrue(report["ok"])
        self.assertTrue(report["manifest_ok"])
        self.assertEqual({f["rule"] for f in report["findings"]}, {"seam", "transition"})
        self.assertEqual(report["summary"], {"fail": 0, "warn": 2, "total": 2})

    def test_bound_source_change_blocks_batch(self):
        board = self.root / "sb.json"
        shots = []
        for s in self.shots:
            text = f"人物 {s['shot']} 入镜"
            s.update(prompt_source=board.name, prompt_shot=s["shot"],
                     prompt_sha256=qa_batch.manifest.prompt_hash(text))
            shots.append({"shot_number": s["shot"], "prompt_text": text})
        board.write_text(json.dumps({"shots": shots}), encoding="utf-8")
        self.save(prompt_mode="per_shot")
        code, out, _ = self.cli("--report-json")
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["manifest_ok"])
        shots[1]["prompt_text"] = "人物 B 回身"
        board.write_text(json.dumps({"shots": shots}), encoding="utf-8")
        code, out, err = self.cli("--json")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out), self.rows)
        self.assertIn("sb.json#B", err)
        self.assertNotIn("sb.json#A", err)

    def test_measurement_failure_is_not_content_failure(self):
        self.metrics.check_pairs.side_effect = RuntimeError("模拟抽帧失败")
        code, out, err = self.cli("--json")
        self.assertEqual(code, 4)
        self.assertFalse(out)
        self.assertIn("模拟抽帧失败", err)


if __name__ == "__main__":
    unittest.main()
