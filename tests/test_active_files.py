"""项目进度只统计当期作品，避免历史、附件和错位的稿件冒充交付。"""
import tempfile
import unittest
from pathlib import Path

from scripts import dual_review, studio


class ActiveFiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def put(self, name, body="内容"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        return path

    def test_drama_does_not_count_archives_or_review_frames(self):
        self.put("04_剧本/第1集/剧本.md")
        self.put("05_资产/角色/history/阿青.png")
        self.put("09_场景板/备份/旧场景.json")
        for folder in ("审核", "废弃", "_eval", "_旧版归档", "07_云端AI key"):
            self.put(f"07_分镜/第1集/{folder}/旧稿.png")
        info = studio.collect(self.root)
        self.assertEqual(info["episodes_detail"][0]["plates"], [])
        self.assertEqual(info["stages"][5]["done"], 0)
        self.put("05_资产/角色/阿青.PNG")
        self.put("09_场景板/客厅/场景.json")
        frame = self.put("07_分镜/第1集/首帧/定稿.png")
        info = studio.collect(self.root)
        self.assertEqual(info["episodes_detail"][0]["plates"], [str(frame.relative_to(self.root))])
        self.assertIn("素材 1 件 · 场景板 1 件", info["stages"][5]["detail"])

    def test_short_review_tracks_ignore_nested_clips(self):
        self.put("03_脚本/脚本.md")
        shots = self.root / "04_分镜"
        self.put("04_分镜/视频段/备选/段01.mp4")
        self.put("04_分镜/成片/试看/整片.mov")
        self.put("03_脚本/视频段/误放.mp4")
        self.assertEqual(studio.video_segments(shots), [])
        self.assertEqual(studio.final_videos(shots), [])
        self.assertIn("本片皆缺", studio.collect(self.root)["stages"][8]["detail"])
        self.put("04_分镜/视频段/段01.MP4")
        self.put("04_分镜/成片/整片.mov")
        review = dual_review.collect(shots)
        self.assertEqual(studio.video_segments(shots), review["segments"])
        self.assertEqual(studio.final_videos(shots), review["whole"])

    def test_publish_ignores_preserved_packages_and_system_files(self):
        self.put("03_脚本/脚本.md")
        (self.root / "04_分镜").mkdir()
        self.put("05_最终成片/本片.mp4")
        self.put("10_发布/旧文案.md")
        self.assertEqual(studio.publish_files(self.root), [])
        for name in ("history/旧发布包.json", "归档/封面.jpg", ".DS_Store", "Thumbs.db", ".gitkeep"):
            self.put("06_发布/" + name)
        self.assertEqual(studio.collect(self.root)["stages"][-1]["done"], 0)
        active = self.put("06_发布/平台/文案.md")
        self.assertEqual(studio.publish_files(self.root), [active])
        self.assertEqual(studio.collect(self.root)["stages"][-1]["done"], 1)

    def test_only_markdown_with_storyboard_rows_counts(self):
        self.put("03_脚本/脚本.md", "## 分镜表\n| 镜号 | 画面 |\n|---|---|")
        self.put("04_分镜/修订说明.md", "## 核对\n| 日期 | 人员 |\n|---|---|\n|周三|小张|")
        self.put("04_分镜/模板.md", "## 分镜示例\n| 时间 | 画面 |\n|---|---|\n|0-3s|走近|")
        self.put("04_分镜/待补.md", "## 分镜表\n|镜号|画面|\n|---|---|\n|01|待填|")
        self.assertEqual(studio.collect(self.root)["episodes_detail"][0]["storyboard"], [])
        board = self.put("04_分镜/镜头.md", "镜号 | 画面\n---|---\n01 | 转头")
        script = self.put("03_脚本/脚本.md", "## 镜头切分\n| 镜号 | actual 秒 | 动作 |\n|---|---|---|\n|1|3|进门|")
        self.assertEqual(studio.short_storyboard_root(self.root), [board, script])

    def test_root_script_is_compatible_but_cannot_shadow_the_active_script(self):
        for folder in ("03_脚本", "04_分镜"):
            (self.root / folder).mkdir()
        old = self.put("脚本.md", "|0-3s|进入|")
        self.assertEqual(studio.short_storyboard_root(self.root), [old])
        self.put("03_脚本/脚本.md", "|0-3s|离开|")
        with self.assertRaisesRegex(ValueError, "脚本.md"):
            studio.short_storyboard_root(self.root)

    def test_legacy_short_and_shared_folders(self):
        old = self.put("脚本.md", "|0-3s|离开|")
        shot = self.put("07_分镜/sb.json", "{}")
        self.assertEqual(studio.short_storyboard_root(self.root), [shot, old])
        self.assertEqual(studio.short_storyboard_root(self.root, {"schema": 2, "form": "short"}), [shot, old])
        old.rename(self.root / "旧稿.md")
        shared = self.put("04_剧本/脚本.md", "## 分镜表\n|镜号|动作|\n|---|---|\n|1|离开|")
        self.assertEqual(studio.short_storyboard_root(self.root, {"schema": 3, "form": "short"}), [shot, shared])
