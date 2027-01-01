"""实际归档、冻结与原著 CLI 的落点，均使用临时作品。"""
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import archive_history as archive, input_freeze as freeze, novel_index, studio


class ArchivePaths(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "作品 A"

    @staticmethod
    def put(path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_short_dry_run_and_legacy_history(self):
        src = self.put(self.root / "03_脚本/脚本.md", "初稿")
        history = self.root / "02_项目/history"
        history.parent.mkdir()
        dst = archive.backup_file(self.root, src, apply=False)
        self.assertFalse(history.exists())
        self.assertEqual(dst.parent, history / "快照/03_脚本")
        old = self.put(history / "脚本-md/先前.md.bak-20260101-091500", "旧归档")
        new = archive.backup_file(self.root, src)
        self.assertEqual(new, archive.backup_file(self.root, src))
        self.assertEqual(new.read_bytes(), src.read_bytes())
        self.assertFalse((self.root / "02_项目文档").exists())
        with contextlib.redirect_stdout(io.StringIO()) as text:
            self.assertEqual(archive.cmd_list(self.root), 0)
        self.assertIn(old.name, text.getvalue())
        self.assertIn(new.name, text.getvalue())
        with self.assertRaisesRegex(ValueError, "重复归档"):
            archive.backup_file(self.root, new)

    def test_same_filename_and_stamp_keep_every_version_by_source(self):
        history = self.root / "02_项目文档/history"
        history.mkdir(parents=True)
        with patch.object(archive, "now_stamp", return_value="20260101-000000-000001"):
            for phase in ("04_剧本", "08_提示词"):
                folder = Path(phase) / "第1集"
                src = self.root / folder / "正文.md"
                for i in range(archive.MAX_KEEP + 3):
                    self.put(src, str(i))
                    saved = archive.backup_file(self.root, src)
                    self.assertEqual(saved.parent, history / "快照" / folder)
                live = archive.existing_snaps(history / "快照" / folder, src.name)
                old = archive.existing_snaps(history / "_pruned" / folder, src.name)
                self.assertEqual(len(live), archive.MAX_KEEP)
                self.assertEqual([int(p.read_text()) for p in old + live], list(range(archive.MAX_KEEP + 3)))

    def test_old_layout_does_not_grow_modern_control_folder(self):
        for name in ("00_project", "00_项目文档", "项目文档", ""):
            root = self.root / (name or "v2")
            (root / name).mkdir(parents=True)
            src = self.put(root / ("正文.md" if name else "第1集/剧本.md"), "v1")
            self.assertTrue(archive.backup_file(root, src).is_relative_to(root / name / "history"))
            self.assertFalse((root / "02_项目文档").exists())

    def test_ambiguous_history_and_private_file_are_rejected(self):
        src = self.put(self.root / "07_云端AI key/test.txt", "仅占位")
        (self.root / "02_项目").mkdir()
        with self.assertRaisesRegex(ValueError, "密钥"):
            archive.backup_file(self.root, src)
        (self.root / "02_项目文档").mkdir()
        with self.assertRaises(ValueError):
            archive.backup_file(self.root, self.put(self.root / "稿.md", "v1"))
        self.assertFalse(list(self.root.rglob("*.bak-*")))

    def make_shots(self, root, folder):
        shots = root / folder
        ledger = {"kind": "episode_ledger", "cast": [{"anchor_image": "a.jpg", "reference_index": 1}]}
        self.put(shots / "_ledger.json", json.dumps(ledger))
        self.put(root / "a.jpg", "first")
        self.assertEqual(freeze.cmd_freeze(shots), 0)
        return shots

    @patch("sys.stdout", io.StringIO())
    def test_refreeze_unchanged_then_changed_across_both_forms(self):
        for meta, folder in (("02_项目", "04_分镜"), ("02_项目文档", "07_分镜/第2集")):
            root = self.root / meta
            (root / meta).mkdir(parents=True)
            shots = self.make_shots(root, folder)
            path = shots / "_inputs.json"
            before = path.read_bytes()
            with patch.object(freeze, "now_str", return_value="2027-02-03 00:00:00"):
                self.assertEqual(freeze.cmd_freeze(shots), 0)
            self.assertEqual(path.read_bytes(), before)
            self.assertFalse(list(root.rglob("*.bak-*")))
            self.put(root / "a.jpg", "second")
            self.assertEqual(freeze.cmd_freeze(shots), 0)
            self.assertEqual(freeze.cmd_check(shots), 0)
            backup, = root.rglob("*.bak-*")
            self.assertEqual(backup.parent, root / meta / "history/快照" / folder)
            self.assertEqual(backup.read_bytes(), before)

    @patch("sys.stdout", io.StringIO())
    def test_failed_backup_blocks_refreeze_and_standalone_stays_local(self):
        short = self.make_shots(self.root, "04_分镜")
        frozen = short / "_inputs.json"
        before = frozen.read_bytes()
        self.put(self.root / "a.jpg", "second")
        self.put(self.root / "02_项目/history", "已有同名文件")
        self.assertEqual(freeze.cmd_freeze(short), 2)
        self.assertEqual(frozen.read_bytes(), before)
        root = self.base / "独立"
        standalone = self.make_shots(root, "片段")
        self.put(root / "a.jpg", "second")
        self.assertEqual(freeze.cmd_freeze(standalone), 0)
        self.assertEqual(len(list(standalone.glob("_inputs.json.bak-*"))), 1)
        self.assertFalse((root / "02_项目文档").exists())

    def novel(self, *args, code=0):
        result = subprocess.run([sys.executable, "-B", novel_index.__file__, *args], cwd=self.base,
                                capture_output=True, encoding="utf-8", errors="replace", timeout=15)
        self.assertEqual(result.returncode, code, result.stderr + result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        return result.stdout

    def test_novel_cli_and_workspace_agree_and_reuse_legacy(self):
        source = self.put(self.base / "源稿/原著.txt", "第一章 出发\n\n那一夜雨下得很大。\n")
        meta = self.root / "02_项目文档"
        meta.mkdir(parents=True)
        self.novel("index", source, "--root", self.root)
        current = meta / "_novel/index.json"
        self.assertEqual(studio.load_novel_index(self.root), novel_index.load_index(self.root))
        self.assertEqual(json.loads(self.novel("candidates", self.root, "--json"))["episodes_planned"], 1)
        self.assertFalse((source.parent / "_novel").exists())
        old = self.root / "_novel"
        current.parent.rename(old)
        self.novel("index", source, "--root", self.root)
        self.assertFalse(current.parent.exists())
        self.assertEqual(novel_index.load_index(self.root)["chapter_count"], 1)
        before = (old / "index.json").read_bytes()
        self.put(current, "冲突")
        self.novel("index", source, "--root", self.root, code=2)
        self.novel("candidates", self.root, code=2)
        self.assertEqual(current.read_text(encoding="utf-8"), "冲突")
        self.assertEqual((old / "index.json").read_bytes(), before)

    def test_novel_standalone_and_explicit_output(self):
        src = self.put(self.root / "原著.txt", "第一章 行路\n\n田野里无人经过。\n")
        before = src.read_bytes()
        self.novel("index", src)
        self.assertTrue((self.root / "_novel/index.json").is_file())
        custom = self.base / "其他/分卷.json"
        self.novel("index", src, "--out", custom)
        self.assertTrue(custom.is_file())
        self.novel("index", src, "--root", self.root, "--out", custom, code=2)
        self.novel("index", src, "--out", src, code=2)
        self.assertEqual(src.read_bytes(), before)
