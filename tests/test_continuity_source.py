"""分镜绑定、改稿复核与跨集样例。每次写入均在临时目录完成。"""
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

from scripts import continuity, continuity_source

EXAMPLE = Path(continuity.__file__).resolve().parents[1] / "examples" / "continuity"


def write(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def board(shot="1", text="雨点落在窗台上。"):
    return {"shots": [{"shot_number": shot, "prompt_text": text}]}


class ContinuitySourceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # Windows 的 TEMP 可能是 8.3 短路径，模拟 lstat 时须与项目入口使用同一路径。
        self.root = Path(tmp.name).resolve(strict=True) / "带空格 的项目"
        self.root.mkdir()
        self.args = SimpleNamespace(root=self.root, unit="第1集", shot="3", reviewed=True)
        self.file = self.root / continuity_source.FILENAME
        self.source = self.root / "07_分镜/第1集/sb.json"

    def example(self):
        shutil.copytree(EXAMPLE, self.root, dirs_exist_ok=True)

    def cli(self, command, *args):
        cp = subprocess.run([sys.executable, "-B", "-X", "utf8", continuity.__file__,
                             command, self.root, *args, "--json"], encoding="utf-8",
                            capture_output=True, check=False, timeout=20)
        self.assertFalse(cp.stderr, cp.stderr)
        result = json.loads(cp.stdout)
        self.assertEqual(cp.returncode == 0, result["ok"])
        return result

    def test_example_matches_real_sources_and_tracks_key_across_episodes(self):
        report = continuity.check(EXAMPLE, entity="prop.铜钥匙")
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["summary"]["shots"], 8)
        self.assertEqual([row["exit"]["prop.铜钥匙.hand"] for row in report["history"]],
                         ["none", "right", "left", "left", "left", "left", "none", "none"])

    def test_init_is_pending_not_green_and_never_overwrites(self):
        write(self.root / "第1集/分镜/sb.json", board(1))
        result = self.cli("init")
        self.assertTrue(result["ok"])
        self.assertEqual(result["pending"], 1)
        self.assertFalse(result["ready"])
        self.assertFalse(self.cli("check")["ok"])
        saved = self.file.read_bytes()
        row = json.loads(saved)["shots"][0]
        self.assertEqual(row["scene"], "待填")
        self.assertEqual(row["shot"], "1")
        self.assertEqual(row["source"], "第1集/分镜/sb.json")
        self.assertRegex(row["source_sha256"], r"^[0-9a-f]{64}$")
        self.assertNotIn("雨点", saved.decode())
        self.assertFalse(self.cli("init")["ok"])
        self.assertEqual(saved, self.file.read_bytes())

    def test_natural_episode_and_board_order_preserves_shots_array(self):
        (self.root / "02_script").mkdir()
        for ep, index, number in [(10, 2, "A"), (2, 10, "C"), (2, 2, "B")]:
            file = self.root / "05_shots" / f"第{ep}集" / f"场{index}.json"
            write(file, board(number))
        file.write_text("\ufeff" + chr(96) * 3 + "json\n" + json.dumps(
            {"shots": board("B")["shots"] + board("A")["shots"]}) + "\n" + chr(96) * 3,
            encoding="utf-8")
        continuity_source.init(self.args)
        rows = continuity.load(self.root)["shots"]
        self.assertEqual([(r["unit"], r["shot"]) for r in rows],
                         [("第2集", "B"), ("第2集", "A"), ("第2集", "C"), ("第10集", "A")])

    def test_short_project_flat_layout_and_legacy_paths(self):
        for i, (schema, folder) in enumerate(((3, "04_分镜"), (2, "07_分镜"), (2, "."))):
            with self.subTest(folder=folder):
                root = self.root / str(i)
                write(root / "studio.json", {"form": "short", "schema": schema})
                if schema == 3:
                    (root / "03_脚本").mkdir()
                write(root / folder / "短片.json", board("Q2"))
                continuity_source.init(SimpleNamespace(root=root))
                data = continuity.load(root)
                self.assertEqual(data["shots"][0]["unit"], "本片")
                self.assertFalse(continuity_source.check_sources(root, data))

    def test_short_nested_ledger_keeps_board_paths_relative_to_project(self):
        meta = self.root / "02_项目"
        write(meta / "studio.json", {"form": "short", "schema": 3})
        (self.root / "03_脚本").mkdir()
        source = self.root / "04_分镜/短片.json"
        write(source, board("01"))
        report = continuity_source.init(self.args)
        ledger = meta / continuity_source.FILENAME
        self.assertFalse(self.file.exists())
        self.assertTrue((meta / f".{ledger.name}.lock").is_file())
        self.assertEqual(report["findings"][0]["file"], "02_项目/_continuity.json")
        self.assertEqual(continuity.check(self.root)["findings"][0]["file"], "02_项目/_continuity.json")
        data = continuity.load(self.root)
        row = data["shots"][0]
        self.assertEqual(row["source"], "04_分镜/短片.json")
        row.update(scene="S1", entry={"scene.light": "暗"}, exit={"scene.light": "暗"})
        write(ledger, data)
        write(source, board("01", "雨点落在屋檐。"))
        self.args.unit, self.args.shot = "本片", "01"
        self.assertEqual(continuity_source.refresh(self.args)["updated"], 1)
        self.assertTrue(continuity.check(self.root)["ok"])
        self.file.touch()
        with self.assertRaises(ValueError):
            continuity_source.refresh(self.args)

    def test_content_changes_only_affect_one_shot_and_refresh_preserves_state(self):
        self.example()
        original = continuity.load(self.root)
        before = self.file.read_bytes()
        source = json.loads(self.source.read_bytes())
        source["shots"][2]["video_prompt"] += "她迟疑半秒。"
        write(self.source, source)
        findings = self.cli("check")["findings"]
        self.assertEqual([f["rule"] for f in findings], ["CS4"])
        self.assertEqual(findings[0]["shot"], "第1集/3")
        self.assertEqual(findings[0]["file"], "07_分镜/第1集/sb.json")
        self.assertIn("第1集 镜 3", findings[0]["msg"])
        self.assertIn("复核", findings[0]["fix"])
        self.assertEqual(self.file.read_bytes(), before)
        options = ["--unit", "第1集", "--shot", "3"]
        self.assertFalse(self.cli("refresh", *options)["ok"])
        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual(self.cli("refresh", *options, "--reviewed")["updated"], 1)
        current = continuity.load(self.root)
        self.assertNotEqual(current["shots"][2]["source_sha256"], original["shots"][2]["source_sha256"])
        original["shots"][2]["source_sha256"] = current["shots"][2]["source_sha256"]
        self.assertEqual(original, current)
        self.assertTrue(continuity.check(self.root)["ok"])
        self.assertEqual(continuity_source.refresh(self.args)["updated"], 0)

    def test_scene_changes_require_manual_alignment_and_do_not_approve_other_edits(self):
        self.example()
        source = json.loads(self.source.read_bytes())
        source["shots"][0]["prompt_text"] += "山风入窗。"
        source["shots"][2]["scene_id"] = "S2"
        write(self.source, source)
        self.assertEqual([f["rule"] for f in continuity.check(self.root)["findings"]], ["CS4", "CS5"])
        before = self.file.read_bytes()
        with self.assertRaises(ValueError):
            continuity_source.refresh(self.args)
        self.assertEqual(self.file.read_bytes(), before)
        manual = continuity.load(self.root)
        manual["shots"][2]["scene"] = "S2"
        write(self.file, manual)
        continuity_source.refresh(self.args)
        self.assertEqual([f["rule"] for f in continuity.check(self.root)["findings"]], ["CS4"])

    def test_add_remove_duplicate_move_and_reorder(self):
        self.example()
        old = json.loads(self.source.read_bytes())
        before = self.file.read_bytes()
        rows = old["shots"]
        for change, rule in [(rows + board(5)["shots"], "CS2"), (rows[:-1], "CS2"),
                             (rows + board(1)["shots"], "CS1"), (list(reversed(rows)), "CS6")]:
            write(self.source, {"shots": change})
            self.assertEqual([f["rule"] for f in continuity.check(self.root)["findings"]], [rule])
        write(self.source, old)
        renamed = self.source.with_name("改名.json")
        self.source.rename(renamed)
        self.assertEqual([f["rule"] for f in continuity.check(self.root)["findings"]], ["CS3"] * 4)
        write(self.source, board(1))  # 不同分镜文件中的同集重号也需拦截。
        self.assertEqual(continuity.check(self.root)["findings"][0]["rule"], "CS1")
        self.assertEqual(self.file.read_bytes(), before)

    def test_new_row_can_be_bound_without_hand_calculating_a_hash(self):
        self.example()
        source = json.loads(self.source.read_bytes())
        source["shots"].extend(board("5")["shots"])
        write(self.source, source)
        data = continuity.load(self.root)
        end = data["shots"][3]["exit"]
        data["shots"].insert(4, {"unit": "第1集", "shot": "5", "scene": "S1", "entry": end, "exit": end})
        write(self.file, data)
        self.assertFalse(continuity.check(self.root)["ok"])
        self.args.shot = "5"
        self.assertEqual(continuity_source.refresh(self.args)["updated"], 1)
        self.assertTrue(continuity.check(self.root)["ok"])

    def test_no_or_invalid_sources_do_not_create_a_ledger(self):
        with self.assertRaises(ValueError):
            continuity_source.init(self.args)
        path = self.root / "第1集/分镜/sb.json"
        path.parent.mkdir(parents=True)
        for raw in ("{", "[]", '{"shots":[]}', '{"shots":[{"shot_number":1}]}',
                    '{"shots":[], "shots":[{"shot_number":1,"prompt_text":"有"}]}',
                    json.dumps(board(True)), json.dumps(board("A", "")), json.dumps(board("*"))):
            path.write_text(raw, encoding="utf-8")
            with self.assertRaises(ValueError):
                continuity_source.init(self.args)
            self.assertFalse(self.file.exists())
        self.assertFalse(self.cli("init")["ok"])

    def test_unsafe_or_unknown_ledger_fields_are_not_written_back(self):
        self.example()
        base = self.file.read_bytes()
        for key, value in (("source", "../outside.json"), ("source", "C:/x.json"),
                           ("source", "其它目录/冒名.json"), ("typo", True)):
            data = json.loads(base)
            data["shots"][2][key] = value
            write(self.file, data)
            before = self.file.read_bytes()
            self.assertFalse(continuity.check(self.root)["ok"])
            with self.assertRaises(ValueError):
                continuity_source.refresh(self.args)
            self.assertEqual(self.file.read_bytes(), before)

    def test_linked_source_directory_and_hardlinked_board_are_rejected(self):
        self.example()
        original = Path.lstat

        def linked(path):
            if path == self.source.parent.parent:
                return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return original(path)

        with patch.object(Path, "lstat", linked):
            self.assertEqual(continuity.check(self.root)["findings"][0]["rule"], "CS1")
        os.link(self.source, self.root.parent / "外部.json")
        self.assertEqual(continuity.check(self.root)["findings"][0]["rule"], "CS1")
        with self.assertRaises(ValueError):
            continuity_source.refresh(self.args)

    def test_linked_lock_and_ledger_are_not_written(self):
        self.example()
        outside = self.root.parent / "外部.txt"
        outside.write_bytes(b"external")
        os.link(outside, self.file.with_name(f".{self.file.name}.lock"))
        with self.assertRaises(ValueError):
            continuity_source.refresh(self.args)
        self.file.unlink()
        os.link(outside, self.file)
        with self.assertRaises(ValueError):
            continuity_source.init(self.args)
        self.assertEqual(outside.read_bytes(), b"external")
