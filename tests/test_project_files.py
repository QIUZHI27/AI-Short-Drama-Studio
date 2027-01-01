"""同时验证两种建档方式、旧数据兼容及整理前后的实际文件。"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import quote

from scripts import (check_refs, init_project, ledger_check, measure_ref, project_files,
                     state_io, studio, task_ledger)


class FileManagement(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "样片 A"

    def put(self, name, text="内容"):
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def snapshot(self):
        return {p.relative_to(self.root): p.read_bytes() if p.is_file() else None
                for p in self.root.rglob("*")}

    def call(self, *args, rc=0):
        result = subprocess.run([sys.executable, "-B", str(studio.HERE / "studio.py"), *args],
                                cwd=self.root.parent, capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(result.returncode, rc, result.stderr + result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        return result.stdout

    def files(self, apply=False, rc=0):
        return json.loads(self.call("files", self.root, "--json", *(["--apply"] if apply else []), rc=rc))

    def test_drama_entrypoints_share_one_clean_tree(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(init_project.init_project(self.root, 2), 0)
        before = self.snapshot()
        self.call("init", self.root, "--episodes", "2")
        self.assertEqual({p for p, data in self.snapshot().items() if data is None},
                         {p for p, data in before.items() if data is None})
        self.assertFalse((self.root / "07_分镜/第1集/场景板").exists())
        self.call("board", self.root)
        self.call("check", self.root, "--incremental", rc=1)
        self.assertTrue((self.root / "02_项目文档/.studio/board.html").is_file())
        self.assertTrue((self.root / "02_项目文档/studio.json").is_file())
        self.assertEqual(task_ledger.ledger_path(self.root), self.root / "02_项目文档/_tasks.jsonl")
        self.assertEqual({p.name for p in self.root.iterdir()}, set(studio.DRAMA_TOP_DIRS))
        self.assertTrue(all(p.is_dir() for p in self.root.iterdir()))
        result = self.files()
        for key in ("moves", "duplicates", "conflicts", "review"):
            self.assertFalse(result[key], key)

    def test_init_preserves_single_old_sources_rejects_mixed_projects(self):
        script = self.put("脚本.md", "唯一底稿")
        self.put("brief.md", "唯一需求")
        self.call("init", self.root, "--form", "short")
        self.assertFalse((self.root / "03_脚本/脚本.md").exists())
        self.assertFalse((self.root / "02_项目/brief.md").exists())
        self.assertEqual(studio.units(self.root, studio.load_config(self.root))[0]["script"], script)
        before = self.snapshot()
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(init_project.init_project(self.root, 3), 2)
        self.assertEqual(before, self.snapshot())
        self.put("03_脚本/脚本.md", "冲突")
        before = self.snapshot()
        self.call("init", self.root, "--form", "short", rc=2)
        self.assertEqual(self.snapshot(), before)

    def test_read_only_routing_and_invalid_targets(self):
        self.assertIn("error", self.files(True, rc=2))
        self.assertFalse(self.root.exists())
        self.put("第1集/剧本.md")
        before = self.snapshot()
        self.files(True, rc=2)
        self.assertEqual(self.snapshot(), before)
        self.root = self.root.parent / "新片"
        self.call("init", self.root)
        plan = studio.route_request("检查项目里有哪些重复文件", self.root)
        self.assertTrue(plan["read_only"])
        self.assertEqual(plan["entry"], "studio.py files")
        self.assertNotIn("--apply", plan["command"])

    def test_short_preview_digest_move_archive_and_rerun(self):
        self.call("init", self.root, "--form", "short")
        self.put("04_分镜/视频段/旁白.srt", "字幕")
        self.put("提示词.txt", "同一段稿件")
        self.put("03_脚本/提示词/提示词.txt", "同一段稿件")
        self.put("01_资产/A.png", "同一张图")
        self.put("01_资产/出场/B.png", "同一张图")
        self.put("04_分镜/成片/a.mp4", "同一部影片")
        self.put("05_最终成片/交付.mp4", "同一部影片")
        self.put("02_项目/history/拷贝.txt", "同一段稿件")
        self.put("07_云端AI key/不要读取.txt", "同一段稿件")
        self.put("02_项目/_eval/blind/a.mp4", "同一部影片")
        before = self.snapshot()
        preview = self.files()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(preview["moves"]), 2)
        self.assertEqual(len(preview["duplicates"]), 3)
        self.assertTrue(all(len(group["paths"]) == 2 for group in preview["duplicates"]))
        self.assertNotIn("不要读取", str(preview))
        result = self.files(True)
        self.assertEqual(result["moves"], preview["moves"])
        log = json.loads((self.root / result["receipt"]).read_text(encoding="utf-8"))
        self.assertEqual(log["state"], "verified")
        for row in log["moves"]:
            self.assertEqual(before[Path(row["source"])], (self.root / row["target"]).read_bytes())
            self.assertFalse((self.root / row["source"]).exists())
        self.assertTrue((self.root / "03_脚本/旁白.srt").exists())
        self.assertTrue((self.root / result["receipt"]).with_name("重复").joinpath("提示词.txt").is_file())
        after = self.snapshot()
        self.assertFalse(self.files(True)["moves"])
        self.assertEqual(after, self.snapshot())
        for p, data in before.items():
            if p.as_posix() not in ("提示词.txt", "04_分镜/视频段/旁白.srt"):
                self.assertEqual(data, after[p])

    def test_drama_routes_only_known_episodes(self):
        self.call("init", self.root, "--episodes", "2")
        self.put("第2集_提示词.md")
        self.put("07_分镜/第1集/成片/字幕.vtt")
        self.put("第3集_字幕.vtt")
        self.put("旁白.srt")
        self.put("08_提示词/剧本.md")
        result = self.files(True)
        self.assertEqual({m["target"] for m in result["moves"]},
                         {"08_提示词/第2集/第2集_提示词.md", "04_剧本/第1集/字幕.vtt"})
        self.assertEqual({r["path"] for r in result["review"]},
                         {"第3集_字幕.vtt", "旁白.srt", "08_提示词/剧本.md"})
        self.assertFalse((self.root / "04_剧本/第3集").exists())

    def test_links_locks_and_bound_evidence_stay_put(self):
        self.call("init", self.root, "--form", "short")
        self.put("播放成片.html", '<track src="' + quote("字幕.srt") + '">')
        self.put("字幕.srt")
        self.put("提示词.md", "[引用](图.png)")
        self.put("旁白.vtt")
        self.put("02_项目/_tasks.jsonl", json.dumps({"path": "旁白.vtt"}))
        self.put("_review_ledger.jsonl")
        self.put("._review_ledger.jsonl.lock", "")
        before = self.snapshot()
        report = self.files(True)
        self.assertFalse(report["moves"])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(report["review"]), 5)

    def test_conflicts_block_all_moves_even_with_apply(self):
        self.call("init", self.root, "--form", "short")
        self.put("脚本.md", "另一稿")
        self.put("提示词.txt")
        self.put("01_资产/角色/阿青.png", "1")
        self.put("01_资产/道具/阿青.jpg", "2")
        self.put("04_分镜/重复.srt")
        self.put("重复.srt")
        self.put("05_最终成片/字幕.vtt")
        before = self.snapshot()
        result = self.files(True, rc=1)
        self.assertEqual(len(result["conflicts"]), 4)
        self.assertFalse(result["applied"])
        self.assertEqual(self.snapshot(), before)

    def test_embedded_board_and_players_subtitles_remain_working(self):
        self.call("init", self.root, "--form", "short")
        self.put("04_分镜/分镜提示词.md", "## 分镜表\n|镜号|画面|\n|---|---|\n|1|推门|")
        self.put("04_分镜/成片/终版.mp4")
        self.put("04_分镜/成片/终版.zh.srt")
        self.put("04_分镜/成片/终版.vtt")
        before = self.snapshot()
        self.assertEqual(len(studio.short_storyboard_root(self.root)), 1)
        report = self.files(True)
        self.assertFalse(report["applied"])
        self.assertEqual(len(report["review"]), 3)
        self.assertEqual(self.snapshot(), before)

    def test_nested_project_and_bad_config_stop_before_first_write(self):
        bad = self.root / "02_项目/studio.json"
        bad.mkdir(parents=True)
        before = self.snapshot()
        self.call("init", self.root, "--form", "short", rc=2)
        self.assertEqual(self.snapshot(), before)
        self.root = self.root.parent / "短剧"
        self.call("init", self.root)
        self.put("07_分镜/第1集/02_项目/studio.json", '{"form":"short"}')
        self.put("07_分镜/第1集/字幕.srt")
        self.put("第1集_提示词.txt")
        before = self.snapshot()
        self.assertIn("嵌套作品", str(self.files(True, rc=1)["conflicts"]))
        self.assertEqual(self.snapshot(), before)

    def test_commerce_with_missing_plan_still_does_not_move_files(self):
        self.call("init", self.root, "--form", "short")
        self.put("02_项目/studio.json", '{"schema":3,"form":"short","profile":"commerce"}')
        self.put("提示词.txt")
        before = self.snapshot()
        self.assertFalse(self.files(True)["applied"])
        self.assertEqual(self.snapshot(), before)

    def test_failed_move_reverses_earlier_files_and_keeps_receipt(self):
        self.call("init", self.root, "--form", "short")
        self.put("A.srt")
        self.put("B.srt")
        report = project_files.inspect(self.root, "short", studio.LAYOUT_SHORT)
        move = project_files._move

        def fail(src, dst):
            if src == self.root / "B.srt":
                raise OSError("模拟占用")
            move(src, dst)

        with patch.object(project_files, "_move", side_effect=fail):
            with self.assertRaisesRegex(ValueError, "整理中断"):
                project_files.organize(self.root, studio.LAYOUT_SHORT, report)
        for name in ("A.srt", "B.srt"):
            self.assertTrue((self.root / name).is_file())
            self.assertFalse((self.root / "03_脚本" / name).exists())
        self.assertEqual(len(list(self.root.rglob("移动记录.json"))), 1)

    def test_preflight_rechecks_source_and_never_overwrites(self):
        self.call("init", self.root, "--form", "short")
        self.put("A.srt")
        report = project_files.inspect(self.root, "short", studio.LAYOUT_SHORT)
        self.put("A.srt", "改过的稿")
        with self.assertRaises(ValueError):
            project_files.organize(self.root, studio.LAYOUT_SHORT, report)
        report = project_files.inspect(self.root, "short", studio.LAYOUT_SHORT)
        self.put("03_脚本/A.srt", "刚刚出现的目标")
        before = self.snapshot()
        with self.assertRaises(ValueError):
            project_files.organize(self.root, studio.LAYOUT_SHORT, report)
        self.assertEqual(self.snapshot(), before)

    def test_hardlink_and_history_are_not_active_sources(self):
        self.call("init", self.root, "--form", "short")
        source = self.put("稿.srt")
        os.link(source, self.root.parent / "外部.srt")
        self.put("01_资产/废弃/人物.png")
        self.put("02_项目/history/旧版/_ledger.json", "{}")
        self.assertEqual(ledger_check.find_ledgers(self.root), [])
        self.assertEqual(check_refs.collect_assets(self.root / "01_资产"), {})
        self.assertFalse(self.files(True)["applied"])
        self.assertTrue(source.exists())

    def test_project_reference_output_and_old_root_conflict(self):
        self.call("init", self.root)
        video = self.put("01_原始素材投放区/参考.mp4")
        args = SimpleNamespace(root=self.root, video=video, out="", frames=False, json=True, threshold=.35)
        with patch.object(measure_ref, "have_ffmpeg", return_value=True), \
                patch.object(measure_ref, "build_spec", return_value={"mock": True}), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(measure_ref.cmd_spec(args), 0)
            self.assertTrue((self.root / "02_项目文档/_refs/参考_spec.json").is_file())
            self.assertEqual(measure_ref.cmd_spec(args), 2)
            self.put("_refs/旧版.json")
            with self.assertRaises(ValueError):
                state_io.project_path(self.root, "_refs")
            self.assertEqual(measure_ref.cmd_spec(args), 2)
