"""短片独立目录迁移，覆盖旧管理目录、文件归属及不安全的部分迁移。"""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

from scripts import migrate_short_layout as migration, studio


class ShortMigration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.write("02_项目文档/studio.json", '{"form":"short"}')
        self.write("04_剧本/脚本.md", "旧稿")
        self.write("07_分镜/视频段/片段.mp4", "片段")

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def execute(self, code, *, apply=True):
        log = io.StringIO()
        before = self.inventory()
        with contextlib.redirect_stdout(log):
            actual = migration.run(self.root, apply)
        self.assertEqual(actual, code, log.getvalue())
        if code or not apply:
            self.assertEqual(self.inventory(), before)
        return log.getvalue()

    def inventory(self):
        return {p.relative_to(self.root): None if p.is_dir() else p.read_bytes()
                for p in self.root.rglob("*")}

    def test_nested_config_scripts_subtitles_and_prompt_assets(self):
        files = {"04_剧本/台词.txt": "03_脚本/台词.txt",
                 "04_剧本/字幕.srt": "03_脚本/字幕.srt",
                 "04_剧本/视频提示词.txt": "03_脚本/提示词/视频提示词.txt",
                 "04_剧本/提示词/复制.html": "03_脚本/提示词/复制.html",
                 "08_提示词/初稿.txt": "03_脚本/提示词/初稿.txt",
                 "08_提示词/旧版/草案.md": "03_脚本/提示词/旧版/草案.md"}
        for src in files:
            self.write(src, Path(src).name)
        self.execute(0, apply=False)
        self.execute(0)
        for src, dst in files.items():
            self.assertEqual((self.root / dst).read_text(encoding="utf-8"), Path(src).name)
        self.assertFalse((self.root / "04_剧本").exists())
        self.assertFalse((self.root / "08_提示词").exists())
        self.assertEqual(studio.load_config(self.root)["form"], "short")
        for name in studio.project_directories("short"):
            self.assertTrue((self.root / name).is_dir(), name)
        before = self.inventory()
        self.assertIn("studio.py files", self.execute(0))
        self.assertEqual(before, self.inventory())

    def test_competing_destinations_fail_before_any_move(self):
        self.write("04_剧本/提示词/同名.txt", "同")
        self.write("08_提示词/同名.txt", "同")
        self.execute(1)

    def test_existing_parent_file_conflict(self):
        self.write("01_原始素材投放区/人物", "文件")
        self.write("05_资产/人物/甲.png", "图片")
        self.execute(1)

    def test_nested_evidence_blocks_move(self):
        for name in ("02_项目文档/_tasks.jsonl", "02_项目文档/_eval/media/批次/report.json",
                     "02_项目文档/_review_ledger.jsonl", "07_分镜/_inputs.json"):
            with self.subTest(name=name):
                record = self.write(name, json.dumps({"source": "05_资产/甲.png"}))
                self.execute(1)
                record.unlink()

    def test_linked_page_blocks_move(self):
        self.write("播放.html", '<video src="' + quote("07_分镜/视频段/片段.mp4") + '">')
        self.execute(1)

    def test_symbolic_link_blocks_move(self):
        link = self.root / "04_剧本/引用.txt"
        try:
            link.symlink_to(self.root / "04_剧本/脚本.md")
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise
            # Windows 无创建链接权限时仅替换探测结果，仍走真实盘点与拒绝分支。
            link.touch()
            with patch.object(Path, "is_symlink", lambda p: p == link):
                self.assertIn("发现链接", self.execute(1))
        else:
            self.assertIn("发现链接", self.execute(1))

    def test_new_markers_do_not_hide_old_files(self):
        for name in ("03_脚本", "04_分镜"):
            (self.root / name).mkdir()
        self.assertIn("studio.py files", self.execute(1))

    def test_partial_new_layout_is_not_reported_as_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.root = Path(tmp)
            self.write("03_脚本/脚本.md", "脚本")
            (self.root / "04_分镜").mkdir()
            self.assertIn("studio.py files", self.execute(1))

    def test_multiple_configs_are_never_resolved_implicitly(self):
        self.write("studio.json", '{"form":"short"}')
        self.execute(1)

    def test_duplicate_controls_or_scripts_are_never_resolved_implicitly(self):
        for name, old in (("脚本.md", "04_剧本/脚本.md"), ("brief.md", "02_项目文档/brief.md")):
            with self.subTest(name=name):
                self.write(old, "旧")
                other = self.write(name, "新")
                self.execute(1)
                other.unlink()

    def test_episode_under_short_config_refuses_migration(self):
        self.write("07_分镜/第1集/sb.json", "{}")
        self.execute(2)
