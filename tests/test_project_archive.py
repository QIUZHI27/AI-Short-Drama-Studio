"""归档只操作临时作品，针对只读预览、失败回退、引用保护和恢复核对。"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

from scripts import project_archive, project_files, studio


class Archive(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "小屋 & 放映"
        self.cli("init", "--form", "short")
        self.history = self.root / "02_项目/history/归档"

    def cli(self, action, *flags, reject=False):
        args = ["studio.py", action, str(self.root), *map(str, flags)]
        output = io.StringIO()
        with patch.object(sys, "argv", args), contextlib.redirect_stdout(output), \
                contextlib.redirect_stderr(output), self.assertRaises(SystemExit) as result:
            studio.main()
        self.assertEqual(result.exception.code, 2 if reject else 0, output.getvalue())
        return json.loads(output.getvalue()) if "--json" in args else output.getvalue()

    def arc(self, *flags, reject=False):
        return self.cli("archive", *flags, "--json", reject=reject)

    def put(self, path, data=b"obsolete"):
        file = self.root / path
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_bytes(data)
        return file

    def snapshot(self):
        return {p.relative_to(self.root): p.read_bytes() if p.is_file() else None
                for p in self.root.rglob("*")}

    def test_project_is_retired_in_place_and_restore_rechecks_hashes(self):
        media = self.put("04_分镜/视频段/测试.mp4")
        self.put("07_云端AI key/示例.txt", b"ignored")
        before = self.snapshot()
        self.assertEqual(self.arc("--list")["records"], [])
        self.assertFalse(self.arc("--project")["applied"])
        self.assertEqual(before, self.snapshot())
        report = self.arc("--project", "--apply", "--reason", "暂停制作")
        batch = report["id"]
        self.assertEqual(report["moves"], [])
        self.assertEqual(self.arc("--list")["records"][0]["reason"], "暂停制作")
        self.assertNotIn("示例.txt", (self.history / batch / "记录.json").read_text("utf-8"))
        self.assertTrue(self.arc("--verify", batch)["verified"])
        status = self.cli("status", "--brief", "--json")
        self.assertEqual(status["guide"]["kind"], "archived")
        self.assertIn("--restore", studio.route_request("继续写脚本", self.root)["archive"])
        self.assertEqual(studio.route_request("继续审片", self.root)["intent"], "status")
        self.assertEqual(studio.route_request("封存项目")["action"], "clarify")
        self.assertTrue(studio.route_request("检查项目进度", self.root)["read_only"])
        self.cli("board")
        self.cli("files", "--json")
        for op, flags in (("init", ("--form", "short")), ("files", ("--apply",)), ("keys", ())):
            self.cli(op, *flags, reject=True)
        self.arc("--project", "--apply", reject=True)
        self.arc("--file", "废弃.txt", "--apply", reject=True)
        media.write_bytes(b"tamper")
        self.arc("--verify", batch, reject=True)
        self.arc("--restore", batch, "--apply", reject=True)
        self.assertEqual(project_archive.active(self.root), batch)
        media.write_bytes(b"obsolete")
        self.assertFalse(self.arc("--restore", batch)["applied"])
        self.assertEqual(self.arc("--restore", batch, "--apply")["state"], "restored")
        self.arc("--restore", batch, "--apply", reject=True)
        self.assertIsNone(project_archive.active(self.root))
        self.assertIn("--project", studio.route_request("封存项目", self.root)["archive"])
        self.assertIn("--list", studio.route_request("查看归档清单", self.root)["command"])
        for name, value in before.items():
            if value is not None:
                self.assertEqual((self.root / name).read_bytes(), value)

    def test_isolate_files_once_restore_only_with_valid_hash_and_clear_destination(self):
        names = ["旧文案.txt", "04_分镜/废弃/未选.mp4", "01_资产/参考/旧照.png"]
        sources = [self.put(p) for p in names]
        args = [a for p in names for a in ("--file", p)]
        before = self.snapshot()
        self.assertEqual(len(self.arc(*args)["moves"]), 3)
        self.assertEqual(before, self.snapshot())
        result = self.arc(*args, "--apply")
        batch = result["id"]
        self.assertFalse(any(p.exists() for p in sources))
        self.assertFalse(self.cli("files", "--json")["duplicates"])
        self.assertTrue(self.arc("--verify", batch)["verified"])
        held = self.root / result["moves"][1]["to"]
        held.write_bytes(b"corrupt")
        self.arc("--restore", batch, "--apply", reject=True)
        held.write_bytes(b"obsolete")
        sources[-1].write_bytes(b"another")
        self.arc("--restore", batch, "--apply", reject=True)
        self.assertEqual(sources[-1].read_bytes(), b"another")
        self.assertFalse(sources[0].exists())
        sources[-1].unlink()
        self.arc("--restore", batch, "--apply")
        self.assertTrue(all(p.read_bytes() == b"obsolete" for p in sources))
        self.assertFalse(held.exists())

    def test_protected_categories_links_and_recorded_inputs_are_never_moved(self):
        names = ["04_分镜/视频段/a.mp4", "04_分镜/成片/b.mp4", "05_最终成片/c.mp4",
                 "06_发布/海报.jpg", "04_分镜/审核/入口.html", "07_云端AI key/a.txt", "02_项目/确认.txt",
                 "04_分镜/_ledger.json", "04_分镜/废弃/丢弃 #1.mp4", "01_资产/角色/小秋.png",
                 "01_资产/参考/待审核.png", "01_资产/参考/原照.jpg"]
        for name in names:
            self.put(name)
        self.put(names[4], quote(Path(names[-4]).name).encode())
        self.put("03_脚本/脚本.md", "@小秋".encode())
        self.put(names[7], json.dumps({"clip": names[-2]}).encode())
        self.put("02_项目/_reviews/审查.md", "原照.jpg".encode())
        before = self.snapshot()
        for p in [*names, "03_脚本/脚本.md", "03_脚本/脚本.MD", "../非法.txt", r"C:\非法.txt", "非法.txt:abc", "04_分镜"]:
            with self.subTest(p=p):
                self.arc("--file", p, reject=True)
        self.arc("--restore", "../错误", reject=True)
        for op in ("--restore", "--verify"):
            self.arc(op, "", "--apply", reject=True)
            self.arc(op, "", reject=True)
        self.arc("--list", "--apply", reject=True)
        self.assertEqual(before, self.snapshot())

    def test_mixed_batch_failure_rolls_back_even_if_a_later_move_fails(self):
        a, b = self.put("旧甲.txt"), self.put("旧乙.txt")
        move = project_files._move

        def fail_second(src, dst):
            if src == b:
                raise OSError("模拟占用")
            move(src, dst)

        with patch.object(project_files, "_move", fail_second):
            self.arc("--file", a.name, "--file", b.name, "--apply", reject=True)
        self.assertEqual(a.read_bytes(), b.read_bytes())
        self.assertEqual(self.arc("--list")["records"][0]["state"], "rolled_back")

    def test_interrupted_batch_can_resume_and_modified_receipt_fails_closed(self):
        a, b = self.put("停甲.txt"), self.put("停乙.txt")
        move = project_files._move

        def stop_second(src, dst):
            if src == b:
                raise KeyboardInterrupt
            move(src, dst)

        with patch.object(project_files, "_move", stop_second), self.assertRaises(KeyboardInterrupt):
            self.arc("--file", a.name, "--file", b.name, "--apply")
        self.assertFalse(a.exists())
        batch = self.arc("--list")["records"][0]["id"]
        self.arc("--file", b.name, reject=True)
        self.arc("--restore", batch, "--apply")
        self.assertEqual(a.read_bytes(), b.read_bytes())
        receipt = self.history / batch / "记录.json"
        data = json.loads(receipt.read_text("utf-8"))
        data["items"][0]["path"] = "../被改写"
        receipt.write_text(json.dumps(data), encoding="utf-8")
        self.arc("--verify", batch, reject=True)

    def test_legacy_short_locations_and_new_review_events(self):
        from scripts import review_ledger, task_ledger
        (self.root / "02_项目/studio.json").rename(self.root / "studio.json")
        (self.root / "06_发布").rename(self.root / "05_发布")
        (self.root / "07_云端AI key").rename(self.root / "06_云端AI key")
        self.cli("keys")
        self.assertFalse((self.root / "07_云端AI key").exists())

        def cli(module, *args, code=0):
            import subprocess
            result = subprocess.run([sys.executable, "-B", module.__file__, args[0], self.root, *args[1:]],
                                    capture_output=True, timeout=20)
            self.assertEqual(result.returncode, code, result.stdout + result.stderr)

        batch = self.arc("--project", "--apply")["id"]
        cli(task_ledger, "submit", "--unit", "本片", "--shot", "01", code=2)
        cli(review_ledger, "mark", "--shot", "本片/01", "--verdict", "pass")
        self.arc("--verify", batch)
        self.arc("--restore", batch, "--apply")
        batch = self.arc("--project", "--apply")["id"]
        cli(review_ledger, "mark", "--shot", "本片/02", "--verdict", "pass")
        self.arc("--verify", batch)
        other = self.put("04_分镜/视频段/新片.mp4")
        self.arc("--verify", batch, reject=True)
        other.unlink()
        ledger = review_ledger.ledger_path(self.root)
        ledger.write_bytes(ledger.read_bytes().replace(b"/01", b"/09"))
        self.arc("--restore", batch, "--apply", reject=True)

    def test_pending_tasks_and_hard_links_block_archiving(self):
        with patch.object(studio, "cost_summary", return_value={"pending": 1}):
            self.arc("--project", "--apply", reject=True)
        self.assertFalse(self.history.exists())
        file = self.put("原本.txt")
        os.link(file, self.root / "链接.txt")
        self.arc("--file", file.name, reject=True)
        with patch.object(Path, "is_symlink", lambda p: p == self.history):
            self.arc("--project", reject=True)

    def test_keys_only_on_demand_and_existing_values_are_preserved(self):
        folder = self.root / studio.LAYOUT_SHORT["keys"]
        self.assertEqual(list(folder.iterdir()), [])
        first = self.put(folder / studio.CLOUD_KEY_FILES[0], b"safe fixture")
        self.cli("keys")
        self.cli("keys")
        self.assertEqual(len(list(folder.iterdir())), 4)
        self.assertEqual(first.read_bytes(), b"safe fixture")
        self.assertTrue(all(p.stat().st_size == 0 for p in folder.iterdir() if p != first))
