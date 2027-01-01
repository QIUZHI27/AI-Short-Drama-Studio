"""增量检查必须与原全量检查逐项一致。全部在临时项目中操作。"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts import check_cache, studio

DEMO = Path(studio.__file__).resolve().parents[1] / "examples" / "demo-v3"


class CheckCacheTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # Windows 的 TEMP 可能是 8.3 短路径，模拟 lstat 时须与项目入口使用同一路径。
        self.root = Path(tmp.name).resolve(strict=True) / "项目"
        shutil.copytree(DEMO, self.root, ignore=shutil.ignore_patterns(".studio"))
        self.file = self.root / "02_项目文档/.studio" / check_cache.FILENAME
        self.script = self.root / "04_剧本/第1集/剧本.md"
        self.board = self.root / "07_分镜/第1集/sb.json"

    def check(self, hits, misses, bypassed=0, *, jobs=4, expected=None):
        report = studio.run_check(self.root, jobs=jobs, incremental=True)
        if expected is None:
            expected = studio.run_check(self.root, jobs=1)
        self.assertEqual(report.pop("cache"), {"hits": hits, "misses": misses, "bypassed": bypassed})
        self.assertEqual(report, expected)
        return report

    def test_full_is_read_only_and_warm_hit_reconstructs_warnings_without_text(self):
        full = studio.run_check(self.root)
        self.assertFalse(self.file.parent.exists())
        self.assertNotIn("cache", full)
        self.check(0, 3, expected=full)
        self.assertEqual([x["rule"] for x in full["results"][0]["findings"]], ["C3", "C11"])
        before = self.file.stat().st_mtime_ns
        with patch.object(studio, "_execute_checks", side_effect=AssertionError("热命中不能启动子检查")):
            self.check(3, 0, jobs=1, expected=full)
        self.assertEqual(self.file.stat().st_mtime_ns, before)
        for key, entry in json.loads(self.file.read_bytes())["entries"].items():
            self.assertRegex(key, r"^[0-9a-f]{64}$")
            self.assertRegex(entry[0], r"^[0-9a-f]{64}$")
            self.assertTrue(all(type(v) is int for v in entry[1:]))

    def test_same_size_and_mtime_edits_and_c11_dependency(self):
        self.check(0, 3)
        raw = self.board.read_bytes()
        old = self.board.stat()
        changed = raw.replace("顾寒".encode(), "李甲".encode())
        self.assertNotEqual(raw, changed)
        self.board.write_bytes(changed)
        os.utime(self.board, ns=(old.st_atime_ns, old.st_mtime_ns))
        self.assertFalse(self.check(1, 2)["ok"])
        self.assertFalse(self.check(2, 1)["ok"])  # 断链不可缓存
        self.board.write_bytes(raw)
        self.check(1, 2)
        self.script.write_text(self.script.read_text(encoding="utf-8") + "\n新动作。\n", encoding="utf-8")
        self.check(1, 2)  # 同集剧本影响 C11 及剧本，引用清单没变

    def test_reference_inventory_and_non_board_text(self):
        self.check(0, 3)
        note = self.root / "02_项目文档" / "临时说明.txt"
        note.write_text("@纸伞", encoding="utf-8")
        self.assertFalse(self.check(2, 1)["ok"])
        asset = self.root / "05_资产" / "道具" / "纸伞.png"
        asset.parent.mkdir(exist_ok=True)
        asset.write_bytes(b"stub")
        self.assertTrue(self.check(2, 1)["ok"])
        self.check(3, 0)
        renamed = asset.with_name("雨伞.png")
        asset.rename(renamed)
        self.assertFalse(self.check(2, 1)["ok"])
        renamed.rename(asset)
        self.assertTrue(self.check(2, 1)["ok"])
        asset.unlink()
        self.assertFalse(self.check(2, 1)["ok"])

    def test_references_track_escaped_json_and_never_reuse_pending_warnings(self):
        note = self.root / "02_项目文档" / "临时说明.json"
        note.write_text(r'{"note": "\u0040顾寒 正面"}', encoding="utf-8")
        full = self.check(0, 3)
        note.write_text('{"note": "@顾寒 背面"}', encoding="utf-8")
        self.check(3, 0, expected=full)
        note.write_text(r'{"note": "\u0040不存在的道具 待补"}', encoding="utf-8")
        pending = self.check(2, 1)
        self.assertTrue(pending["ok"])
        self.assertIn("待补引用", pending["results"][1]["output"])
        note.write_text(r'{"note": "\u0040不存在的道具"}', encoding="utf-8")
        self.assertFalse(self.check(2, 1)["ok"])

    def test_multi_episode_cold_preload_and_single_edit(self):
        for number in range(2, 5):
            for src in (self.board, self.script):
                target = src.parents[1] / f"第{number}集" / src.name
                target.parent.mkdir()
                text = src.read_text(encoding="utf-8").replace("第1集", f"第{number}集")
                target.write_text(text.replace("第 1 集", f"第 {number} 集"), encoding="utf-8")
        cfg = self.root / "studio.json"
        data = json.loads(cfg.read_bytes())
        data["episodes"] = 4
        cfg.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        full = studio.run_check(self.root)
        self.assertTrue(full["ok"])
        self.check(0, 9, expected=full)
        self.check(9, 0, expected=full)
        self.board.write_bytes(self.board.read_bytes() + b"\n")
        self.check(8, 1, expected=full)

    def test_lint_failure_and_dynamic_checks(self):
        prompt = self.root / "08_提示词" / "第1集" / "独有稿件.txt"
        prompt.parent.mkdir(parents=True, exist_ok=True)
        prompt.write_text("机位固定，伞尖点地，水珠从伞面滑落。", encoding="utf-8")
        (self.root / "_tasks.jsonl").touch()
        self.check(0, 4, 1)
        self.check(4, 0, 1)
        self.assertNotIn("伞尖", self.file.read_text(encoding="utf-8"))
        prompt.write_text("电影感，伞尖点地。", encoding="utf-8")
        self.assertFalse(self.check(3, 1, 1)["ok"])
        self.assertFalse(self.check(3, 1, 1)["ok"])
        (self.board.parent / "_manifest.json").write_text('{"shots":[]}', encoding="utf-8")
        self.assertFalse(self.check(3, 1, 2)["ok"])

    def test_corrupt_cache_and_failed_writes_do_not_change_verdict(self):
        full = self.check(0, 3)
        original = json.loads(self.file.read_bytes())
        for entry in original["entries"].values():
            entry[0] = "f" * 64
        for text in (json.dumps(original), "{truncated", '{"version":1,"entries":[]}'):
            self.file.write_text(text, encoding="utf-8")
            with patch.object(check_cache.state_io, "write_json", side_effect=OSError("只读")):
                self.check(0, 3, expected=full)
            self.assertEqual(self.file.read_text(encoding="utf-8"), text)

    def test_old_cache_stays_in_place_and_double_cache_fails_closed(self):
        self.check(0, 3)
        old = self.root / ".studio"
        self.file.parent.rename(old)
        before = (old / check_cache.FILENAME).read_bytes()
        self.check(3, 0)
        self.assertFalse(self.file.parent.exists())
        self.file.parent.mkdir()
        with self.assertRaisesRegex(ValueError, "均有 .studio"):
            studio.run_check(self.root, incremental=True)
        self.assertEqual((old / check_cache.FILENAME).read_bytes(), before)
        self.assertFalse(self.file.exists())

    def test_cache_target_link_and_input_escape_bypass(self):
        full = self.check(0, 3)
        other = self.root.parent / "外部内容"
        os.link(self.file, other)
        before = other.read_bytes()
        self.check(0, 0, 3, expected=full)
        self.assertEqual(other.read_bytes(), before)
        self.file.unlink()
        linked = self.root.parent / "外部剧本"
        os.link(self.script, linked)
        self.check(0, 0, 3, expected=full)
        self.assertFalse(self.file.exists())

    def test_cache_directory_reparse_point_before_read_and_before_write(self):
        full = self.check(0, 3)
        original = Path.lstat
        linked = True

        def lstat(path):
            if path == self.file.parent and linked:
                # 模拟 Windows 目录联接。普通用户没有创建符号链接的系统权限也可覆盖此路径。
                return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return original(path)

        run = studio._execute_checks

        def switched(*args):
            nonlocal linked
            linked = True
            return run(*args)

        with patch.object(Path, "lstat", lstat), patch.object(check_cache.state_io, "write_json") as write:
            self.check(0, 0, 3, expected=full)
            linked = False
            self.file.unlink()
            with patch.object(studio, "_execute_checks", side_effect=switched):
                self.check(0, 3, expected=full)
            write.assert_not_called()

    def test_live_footage_reference_appears_and_disappears(self):
        note = self.root / "02_项目文档/选材.txt"
        note.write_text("@河岸 只参考摇镜速度。", encoding="utf-8")
        self.assertFalse(self.check(0, 3)["ok"])
        video = self.root / "01_原始素材投放区/实拍视频/河岸.MOV"
        video.parent.mkdir(parents=True, exist_ok=True)
        video.touch()
        self.assertTrue(self.check(2, 1)["ok"])
        self.check(3, 0)
        video.unlink()
        self.assertFalse(self.check(2, 1)["ok"])

    def test_reference_check_hashes_text_but_does_not_read_image_bytes(self):
        read = Path.read_bytes

        def text_only(path):
            self.assertNotIn(path.suffix.lower(), check_cache.check_refs.ASSET_EXTS)
            return read(path)

        with patch.object(Path, "read_bytes", text_only):
            full = self.check(0, 3)
            (self.root / "05_资产/顾寒.png").write_bytes(b"new pixels")
            self.check(3, 0, expected=full)

    def test_rule_and_runtime_changes_invalidate_previous_results(self):
        full = self.check(0, 3)
        digest = check_cache._file_digest

        def changed(path):
            return "0" * 64 if path.name == "lint_prompt.py" else digest(path)

        with patch.object(check_cache, "_file_digest", side_effect=changed):
            self.check(2, 1, expected=full)
        with patch.dict(os.environ, {"PYTHONHASHSEED": "913482"}):
            self.check(0, 3, expected=full)

    def test_timeout_and_edits_during_check_are_not_stored(self):
        original = studio._execute_checks

        def run(root, checks, jobs):
            rows = original(root, checks, jobs)
            rows[2] = studio._failed(checks[2][0], 124, "模拟超时")
            self.board.write_text(self.board.read_text(encoding="utf-8") + "\n", encoding="utf-8")
            return rows

        with patch.object(studio, "_execute_checks", side_effect=run):
            res = studio.run_check(self.root, incremental=True)
        self.assertFalse(res["ok"])
        self.assertEqual(res["results"][2]["exit"], 124)
        self.check(1, 2)

    def test_cli_incremental_flag_preserves_standard_result(self):
        def cli(*extra):
            cp = subprocess.run([sys.executable, "-B", "-X", "utf8", studio.__file__,
                                 "check", self.root, "--json", *extra], capture_output=True,
                                encoding="utf-8", check=True, timeout=30)
            return json.loads(cp.stdout)

        full = cli()
        cold = cli("--incremental", "--jobs", "1")
        warm = cli("--jobs", "4", "--incremental")
        self.assertEqual(cold.pop("cache")["misses"], 3)
        self.assertEqual(warm.pop("cache")["hits"], 3)
        self.assertEqual(full, cold)
        self.assertEqual(full, warm)
