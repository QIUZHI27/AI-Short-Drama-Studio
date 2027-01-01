"""工程内的分镜验收记录和迁移备份。媒体测量用桩，路径与文件均真实。"""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from scripts import migrate_storyboard, qa_batch, validate_storyboard


class SidecarPaths(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.short = self.root / "短片" / "04_分镜"
        self.drama = self.root / "短剧" / "07_分镜"
        (self.short.parent / "02_项目").mkdir(parents=True)
        (self.drama.parent / "02_项目文档").mkdir(parents=True)

    def board(self, folder):
        folder.mkdir(parents=True, exist_ok=True)
        sb = folder / "sb.json"
        data = {"shots": [{"shot_number": "1", "prompt_text": "无时间码，无字幕。"}]}
        sb.write_text(json.dumps(data), encoding="utf-8")
        return sb

    def validate(self, *args, code=0):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            self.assertEqual(validate_storyboard.main(list(map(str, args))), code, out.getvalue())
        return out.getvalue()

    def test_log_and_stats_same_location_and_read_only(self):
        for folder in (self.short, self.drama / "第2集"):
            with self.subTest(folder=folder):
                sb = self.board(folder)
                audit = folder / "审核"
                self.validate(sb, "--no-log")
                self.validate(sb, "--stats")
                self.assertFalse(audit.exists())
                self.validate(sb)
                self.assertEqual([sb], [p for p in folder.iterdir() if p.is_file()])
                log = audit / validate_storyboard.GATE_LOG_NAME
                self.assertEqual(json.loads(log.read_text(encoding="utf-8"))["file"], "sb.json")
                self.assertIn("运行 1 次", self.validate(sb, "--stats"))

    def test_existing_log_is_reused_and_conflict_needs_explicit_path(self):
        sb = self.board(self.short)
        old = self.short / validate_storyboard.GATE_LOG_NAME
        old.touch()
        self.validate(sb)
        self.assertIn("运行 1 次", self.validate(sb, "--stats"))
        audit = self.short / "审核"
        audit.mkdir(exist_ok=True)
        new = audit / old.name
        new.touch()
        self.assertIn("--log-file", self.validate(sb, "--stats", code=2))
        self.assertIn("--log-file", self.validate(sb))
        self.assertEqual(new.read_bytes(), b"")
        self.validate(sb, "--log-file", new)
        for path in (old, new):
            self.assertIn("运行 1 次", self.validate(sb, "--stats", "--log-file", path))

    def test_migration_history_by_episode_and_original_bytes(self):
        for folder, project in ((self.short, self.short.parent / "02_项目"),
                                (self.drama / "第1集", self.drama.parent / "02_项目文档"),
                                (self.drama / "第2集", self.drama.parent / "02_项目文档")):
            with self.subTest(folder=folder):
                sb = self.board(folder)
                original = sb.read_bytes()
                shots = json.loads(original)["shots"]
                backup = migrate_storyboard.apply_plan(sb, shots, {1: "S1"})
                self.assertTrue(backup.is_relative_to(project / "history"))
                self.assertEqual(backup.parent.name, folder.name)
                self.assertEqual(backup.read_bytes(), original)
                self.assertFalse(list(folder.glob("*.bak-*")))
                self.assertEqual(migrate_storyboard.verify(sb), ([], {"S1"}))
                second = migrate_storyboard.apply_plan(sb, shots, {1: "S2"})
                self.assertNotEqual(second, backup)
                self.assertEqual(backup.read_bytes(), original)

    def test_invalid_history_keeps_source_and_does_not_fall_back_to_adjacent_backup(self):
        sb = self.board(self.short)
        original = sb.read_bytes()
        (self.short.parent / "02_项目" / "history").write_bytes(b"keep")
        with self.assertRaises(ValueError):
            migrate_storyboard.apply_plan(sb, json.loads(original)["shots"], {1: "S1"})
        self.assertEqual(sb.read_bytes(), original)
        self.assertFalse(list(sb.parent.glob("*.bak-*")))

    def qa(self, folder, out=None):
        folder.mkdir(parents=True, exist_ok=True)
        for name in ("A.mp4", "B.mp4"):
            (folder / name).touch()
        args = SimpleNamespace(dir=str(folder), pattern="*.mp4", batch="", out=out, json=False)
        metrics = Mock()
        metrics.check_pairs.return_value = []
        metrics.fmt_table.return_value = "量化结果"
        with patch.object(qa_batch, "cs", metrics), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(qa_batch.run(args), 0)

    def test_qa_reports_do_not_overwrite_other_batches_or_versions(self):
        for folder in (self.short, self.drama / "第2集"):
            with self.subTest(folder=folder):
                self.qa(folder / "视频段")
                audit = folder / "审核"
                first, = audit.glob("_qa底账_*.md")
                first.write_bytes(b"first")
                self.qa(folder / "视频段")
                self.qa(folder / "成片")
                self.qa(folder / "成片", self.root / "指定.md")
                self.assertTrue((self.root / "指定.md").is_file())
                self.assertEqual(first.read_bytes(), b"first")
                self.assertEqual(len(list(audit.glob("_qa底账_*.md"))), 3)
                for source in ("成片", "视频段"):
                    self.assertFalse(list((folder / source).glob("*.md")))

    def test_standalone_and_legacy_are_local(self):
        for folder in (self.root / "散稿" / "04_分镜", self.root / "旧" / "第1集" / "分镜"):
            with self.subTest(folder=folder):
                sb = self.board(folder)
                self.qa(folder)
                self.validate(sb)
                self.assertTrue((folder / validate_storyboard.GATE_LOG_NAME).is_file())
                self.assertEqual(len(list(folder.glob("_qa底账_*.md"))), 1)
                bak = migrate_storyboard.apply_plan(sb, [{}], {1: "S1"})
                self.assertEqual(bak.parent, folder)
                self.assertFalse((folder / "审核").exists())
