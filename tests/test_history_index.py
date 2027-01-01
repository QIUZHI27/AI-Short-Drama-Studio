"""定位只对历史开放。当前页面、版本清单和被引用原件必须原址校验。"""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import quote

from scripts import history_index, project_archive, project_files, state_io, studio, versions


def digest(data):
    return hashlib.sha256(data).hexdigest()


class HistoryIndex(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.names = studio.LAYOUT_SHORT
        self.put("02_项目/studio.json", '{"schema":3,"form":"short"}')

    def put(self, rel, data):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, bytes):
            path.write_bytes(data)
        else:
            path.write_text(data, "utf-8")
        return path

    def archive(self, **values):
        args = dict(file=None, project=False, isolate=None, locate=None, reason="临时样本", restore=None,
                    verify=None, list=False, apply=True)
        return project_archive.run(self.root, self.names, SimpleNamespace(**{**args, **values}), lambda: None)

    def audit(self):
        return project_files.inspect(self.root, "short", self.names, refs=True)

    def versions(self):
        old = "04_分镜/历史版本/整片/v001.mp4"
        new = "04_分镜/成片/当前送审版_v002.mp4"
        first = "04_分镜/成片/当前送审版_v001.mp4"
        clip = "04_分镜/视频段/段01_v002.mp4"
        self.put(old, b"previous")
        self.put(new, b"current")
        self.put(clip, b"segment")
        previous = {"path": old, "artifact": first, "sha256": digest(b"previous"), "shot": "整片", "version": 1}
        data = {"schema": 1, "mode": "shots", "version": 2, "history": [previous],
                "shots": {"01": {"path": clip, "sha256": digest(b"segment"), "version": 2}},
                "film": {"path": new, "sha256": digest(b"current"), "version": 2}}
        self.put("04_分镜/当前版本清单.json", json.dumps(data))
        self.put("04_分镜/审核/审核记录/送审_v002.json", json.dumps({
            "selection_sha256": versions._digest(data), "shots": data["shots"], "film": data["film"], "version": 2}))
        history_index.record_move(self.root, first, old, previous["sha256"])
        return old, new, first

    def test_reused_paths_are_resolved_only_with_original_digest(self):
        root = self.root
        self.put("01_资产/一.mp4", b"one")
        self.put("01_资产/二.mp4", b"two")
        self.put("01_资产/三.mp4", b"three")
        old = "01_资产/通用.mp4"
        for target, data in (("一", b"one"), ("二", b"two")):
            history_index.record_move(root, old, f"01_资产/{target}.mp4", digest(data))
        self.assertEqual(history_index.resolve(root, old, digest(b"one")), "01_资产/一.mp4")
        self.assertEqual(history_index.resolve(root, old, digest(b"two")), "01_资产/二.mp4")
        with self.assertRaises(ValueError):
            history_index.resolve(root, old)
        with self.assertRaises(ValueError):
            history_index.resolve(root, old, digest(b"three"))
        for path in ("../逃逸.mp4", "07_云端AI key/不可读", "C:/外部.mp4"):
            with self.assertRaises(ValueError):
                history_index.record_move(root, path, "01_资产/三.mp4", digest(b"three"))
        index = history_index.location(root)
        data = state_io.strict_json(index.read_text("utf-8"))
        data["moves"][0]["target"] = "01_资产/三.mp4"
        state_io.write_json(index, data)
        with self.assertRaises(ValueError):
            history_index.resolve(root, old, digest(b"one"))
        self.assertFalse(self.audit()["ok"])

    def test_restore_preserves_receipts_and_cannot_substitute_for_current(self):
        old, new, first = self.versions()
        artifact = {"artifact": first, "artifact_sha256": digest(b"previous")}
        ledger = self.put("02_项目/_tasks.jsonl", json.dumps(artifact))
        before = ledger.read_bytes()
        current = self.put("04_分镜/审核/双轨审核.html", '<video src="../历史版本/整片/v001.mp4"></video>')
        with self.assertRaisesRegex(ValueError, "正在引用"):
            self.archive(isolate=[old])
        current.write_text('<video src="../成片/当前送审版_v002.mp4"></video>', "utf-8")
        for p in (new, old + ".bak"):
            with self.assertRaises(ValueError):
                self.archive(isolate=[p])
        with patch.object(project_archive, "_refresh") as refresh:
            report = self.archive(isolate=[old])
            self.assertEqual(report["count"], 1)
            dst = report["moves"][0]["to"]
            self.assertIn("/废弃/", dst)
            self.assertEqual(history_index.resolve(self.root, first, digest(b"previous")), dst)
            self.assertTrue(self.audit()["ok"])
            self.put(dst, b"broken")
            self.assertFalse(self.audit()["ok"])
            with self.assertRaises(ValueError):
                self.archive(restore=report["id"])
            self.put(dst, b"previous")
            self.archive(restore=report["id"])
            self.assertEqual(refresh.call_count, 2)
        self.assertEqual(history_index.resolve(self.root, first, digest(b"previous")), old)
        self.assertEqual(ledger.read_bytes(), before)
        self.assertTrue(self.audit()["ok"])
        self.put(new, b"previous")
        self.assertFalse(self.audit()["ok"])

    def test_manual_location_never_inferred_from_name_or_digest_alone(self):
        old, _, first = self.versions()
        held = "04_分镜/废弃/此前手动隔离/v001.mp4"
        self.put(held, b"previous")
        pair = old + "=" + held
        with self.assertRaises(ValueError):
            self.archive(locate=[pair])
        (self.root / old).unlink()
        self.put(held, b"wrong")
        with self.assertRaises(ValueError):
            self.archive(locate=[pair])
        self.put(held, b"previous")
        self.assertFalse(self.audit()["ok"])
        self.assertFalse(self.archive(locate=[pair], apply=False)["applied"])
        with patch.object(project_archive, "_refresh"):
            report = self.archive(locate=[pair])
            self.assertFalse(report["moves"])
            self.assertEqual(history_index.resolve(self.root, first, digest(b"previous")), held)
            self.assertTrue(self.audit()["ok"])
            with self.assertRaises(ValueError):
                self.archive(locate=[pair])
            self.archive(restore=report["id"])
        self.assertTrue((self.root / old).is_file())

    def test_all_reference_surfaces_and_duplicate_roles(self):
        name = "片 #1.mp4"
        self.put("04_分镜/视频段/" + name, b"same")
        self.put("04_分镜/视频段/_manifest.json", json.dumps({"file": name, "prompt_source": "../sb.json"}))
        self.put("04_分镜/审核/入口.html", '<video src="../视频段/' + quote(name) + '#t=1"></video>')
        self.put("04_分镜/sb.json", '{"shots":[{"prompt_text":"@灯笼 "}]}')
        self.put("01_资产/角色/灯笼.png", "image")
        self.put("05_最终成片/交付.mp4", b"same")
        self.put("02_项目/history/快照/旧稿.md", "old")
        self.put("03_脚本/当前.md", "old")
        self.put("02_项目/.cache/a.mp4", b"cache")
        self.put("01_资产/实拍视频/b.mp4", b"cache")
        self.put("01_资产/角色/a.jpg", b"copy")
        self.put("01_资产/角色/b.jpg", b"copy")
        result = self.audit()
        self.assertTrue(result["ok"], result["conflicts"])
        self.assertFalse(any("_manifest.json" in str(r) for r in result["review"]))
        self.assertCountEqual([r["kind"] for r in result["duplicate_inventory"]],
                              ["交付副本", "疑似误重复", "历史快照", "临时缓存"])
        self.put("02_项目/_tasks.jsonl", '{"artifact":"04_分镜/成片/遗失.mp4"}')
        self.put("02_项目/history/快照/04_分镜/sb.json.bak-001", '{"path":"历史断链.mp4"}')
        self.put("04_分镜/sb.json", '{"shots":[{"prompt_text":"@断链 ","path":"画面.png"}]}')
        self.put("04_分镜/审核/入口.html", '<a href="../../../越界.html">x</a><video src="丢失.mp4"></video>')
        errors = " ".join(self.audit()["conflicts"])
        for text in ("遗失.mp4", "历史断链.mp4", "@断链", "画面.png", "不安全", "丢失.mp4"):
            self.assertIn(text, errors)

    def test_manifests_in_each_supported_location_use_the_original_snapshot_base(self):
        self.put("04_分镜/sb.json", '{"shots":[]}')
        self.put("04_分镜/视频段/段01_v003.mp4", b"new")
        stored = "04_分镜/历史版本/片段/段01/v002.mp4"
        self.put(stored, b"old")
        history_index.record_move(self.root, "04_分镜/视频段/段01_v002.mp4", stored, digest(b"old"))
        for base, prefix, board in (("04_分镜", "视频段/", "sb.json"), ("04_分镜/视频段", "", "../sb.json")):
            with self.subTest(base=base):
                self.put(f"{base}/_manifest.json", json.dumps({
                    "file": prefix + "段01_v003.mp4", "sha256": digest(b"new"), "prompt_source": board}))
                self.put(f"02_项目/history/快照/{base}/_manifest.json.bak-001", json.dumps({
                    "file": prefix + "段01_v002.mp4", "sha256": digest(b"old"), "prompt_source": board}))
                result = self.audit()
                self.assertTrue(result["ok"], result["conflicts"])
                self.assertEqual(result["review"], [])
                self.assertTrue(any(base + "/_manifest.json.bak" in r["source"] and r["to"] == stored
                                    for r in result["references"]["resolved"]))

    def test_failed_index_update_rolls_back_physical_move_and_receipt(self):
        old, _, _ = self.versions()
        before = history_index.entries(self.root)
        with patch.object(history_index, "record_moves", side_effect=OSError("模拟写入失败")):
            with self.assertRaises(OSError):
                self.archive(isolate=[old])
        self.assertEqual((self.root / old).read_bytes(), b"previous")
        self.assertEqual(history_index.entries(self.root), before)
        self.assertEqual(next(project_archive.records(self.root))["state"], "rolled_back")
