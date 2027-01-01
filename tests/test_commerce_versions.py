"""多次带货改稿、时段审片和单一实体的离线回归。只替换编码及硬件探测。"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import unquote

from scripts import commerce, commerce_media as media, commerce_versions as versions, history_index

if __package__:
    from .test_commerce_media import _fake_probe, _video
    from .test_commerce_script import BOARD, META, SCRIPT, _read, _write, make_fixture
else:
    from test_commerce_media import _fake_probe, _video
    from test_commerce_script import BOARD, META, SCRIPT, _read, _write, make_fixture


class CommerceVersionsTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = make_fixture(Path(folder.name).resolve())
        (self.root / "05_发布").rename(self.root / "06_发布")
        (self.root / "06_云端AI key").rename(self.root / "07_云端AI key")
        (self.root / "05_最终成片").mkdir()
        plan = self.root / META / "plan.json"
        _write(plan, {**_read(plan), "disclosure": {"ad": "mark", "ai": "not_applicable", "basis": "模拟测试"}})

        def encode(root, edit, inputs, staging):
            (staging / "out.mp4").write_bytes(edit["render_sha256"].encode())

        for name, params in (("_encode", dict(side_effect=encode)), ("_probe", dict(side_effect=_fake_probe)),
                             ("_inspect", dict(return_value={"video": _video()}))):
            mock = patch.object(media, name, **params)
            mock.start()
            self.addCleanup(mock.stop)

    def decide(self, scope, decision="approve"):
        args = self.root, scope, decision, "模拟验收", "隔离测试"
        expected = commerce.review(*args, None)["sha256"]
        commerce.review(*args, expected, apply=True)

    def approve(self):
        for scope in ("product", "segments", "whole", "disclosure"):
            self.decide(scope)
        self.assertTrue(commerce.review_gate(self.root)["ok"])

    def revise(self, n):
        for rel in (SCRIPT, BOARD):
            path = self.root / rel
            path.write_text(path.read_text("utf-8").replace("左窗", "左窗" + str(n)), encoding="utf-8")

    def test_intervals_move_delivery_and_no_approval_reuse(self):
        base = self.root / "04_分镜"
        receipts = []
        for i in (1, 2, 3):
            if i > 1:
                self.revise(i)
                self.assertFalse(commerce.review_gate(self.root)["ok"])
                self.assertFalse(commerce.review_page(self.root)["ready"])
            result = commerce.render(self.root, apply=True)
            self.assertTrue(result["written"])
            self.assertEqual(result["artifact"], f"04_分镜/成片/当前送审版_v{i:03}.mp4")
            self.assertEqual(commerce.review_page(self.root)["segments"], 2)
            self.assertFalse(commerce.review_gate(self.root)["ok"])
            self.assertEqual(commerce.check(self.root, "release", quick=True)["approvals"], {})
            self.assertFalse(list((self.root / "05_最终成片").iterdir()))
            receipts.append((result["receipt"], (self.root / result["receipt"]).read_bytes()))
            self.approve()
            packaged = commerce.package(self.root, apply=True)
            self.assertTrue(packaged["ok"], packaged)
            self.assertTrue(commerce.package(self.root, apply=True)["ok"])
            self.assertFalse(packaged["publication_authorized"])
            self.assertEqual(packaged["artifact"], f"05_最终成片/核准成片_v{i:03}.mp4")
            self.assertEqual(_read(self.root / "06_发布/release.json")["artifact"], packaged["artifact"])
            self.assertTrue(commerce.render(self.root, apply=True)["reused"])
            self.assertFalse(list((base / "成片").glob("*.mp4")))
            self.assertFalse(list((base / "视频段").iterdir()))
            self.assertEqual(len(list(self.root.rglob("*.mp4"))), i)
            page = unquote((self.root / versions.REVIEW).read_text("utf-8"))
            self.assertIn(packaged["artifact"], page)
            self.assertNotIn("历史版本/整片", page)
            doc = versions.manifest(self.root)
            self.assertEqual(doc["shots"]["01"]["end_frame"], 72)
            self.assertEqual(doc["shots"]["02"]["path"], packaged["artifact"])
            for (name, raw), row in zip(receipts, [*doc["history"], doc["film"]], strict=True):
                self.assertEqual((self.root / name).read_bytes(), raw)
                self.assertEqual(history_index.resolve(self.root, _read(self.root / name)["artifact"], row["sha256"]),
                                 row["path"])

    def test_rejection_hides_movie_and_cannot_bypass_gate(self):
        result = commerce.render(self.root, apply=True)
        self.approve()
        self.assertTrue(commerce.package(self.root, apply=True)["ok"])
        self.decide("segments", "reject")
        self.assertFalse(commerce.review_gate(self.root)["ok"])
        self.assertFalse(commerce.review_page(self.root, apply=True)["ready"])
        self.assertFalse(list((self.root / "05_最终成片").iterdir()))
        self.assertNotIn("<video", (self.root / versions.REVIEW).read_text("utf-8"))
        self.assertIn("驳回", (self.root / versions.HISTORY).read_text("utf-8"))
        self.assertFalse(commerce.package(self.root, apply=True)["ok"])
        self.decide("segments")
        self.assertTrue(commerce.review_gate(self.root)["ok"])
        self.assertTrue((self.root / result["artifact"]).is_file())
        self.decide("segments", "reject")
        self.assertIn("<video", (self.root / versions.HISTORY).read_text("utf-8"))

    def test_deleted_or_rolled_back_manifest_does_not_fall_back_to_an_old_receipt(self):
        commerce.render(self.root, apply=True)
        path = self.root / versions.MANIFEST
        original = path.read_bytes()
        self.revise(2)
        commerce.render(self.root, apply=True)
        path.write_bytes(original)
        self.assertFalse(commerce.review_page(self.root)["ready"])
        self.assertFalse(commerce.review_gate(self.root)["ok"])
        path.unlink()
        with self.assertRaisesRegex(ValueError, "缺失当前版本清单"):
            commerce.render(self.root, apply=True)

    def test_missing_replaced_and_tampered_manifest(self):
        result = commerce.render(self.root, apply=True)
        self.approve()
        path = self.root / result["artifact"]
        original = path.read_bytes()
        path.unlink()
        self.assertFalse(commerce.review_page(self.root, apply=True)["ready"])
        self.assertNotIn("<video", (self.root / versions.REVIEW).read_text("utf-8"))
        path.write_bytes(b"different")
        self.assertFalse(commerce.review_gate(self.root)["ok"])
        self.assertFalse(commerce.package(self.root, apply=True)["ok"])
        path.write_bytes(original)
        self.assertTrue(commerce.review_page(self.root, apply=True)["ready"])
        doc = versions.manifest(self.root)
        doc["shots"]["01"]["end_frame"] += 1
        _write(self.root / versions.MANIFEST, doc)
        self.assertFalse(commerce.review_gate(self.root)["ok"])

    def test_move_log_failure_restores_review(self):
        result = commerce.render(self.root, apply=True)
        self.approve()
        with patch.object(history_index, "record_moves", side_effect=OSError("simulated")):
            with self.assertRaisesRegex(OSError, "simulated"):
                commerce.package(self.root, apply=True)
        self.assertTrue((self.root / result["artifact"]).is_file())
        self.assertFalse(list((self.root / "05_最终成片").iterdir()))
        self.assertTrue(commerce.review_gate(self.root)["ok"])
