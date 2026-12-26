"""电商剪辑单、审片页、收据与可选的真实 CUDA/NVENC 往返。"""
import copy
import hashlib
import json
import os
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

from scripts import commerce_media as media


def _front(path):
    # 纯色测试占位图，无需图像库或网络。
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))
    with path.open("xb") as out:
        out.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 64, 64, 8, 2, 0, 0, 0))
                  + chunk(b"IDAT", zlib.compress((b"\x00" + b"\x24\x60\x9d" * 64) * 64)) + chunk(b"IEND", b""))


def generate_media(root, seconds=6):
    """仅用于空白测试作品。禁止覆盖已有视频、录音或静图。"""
    base = Path(root) / "01_资产"
    base.mkdir(exist_ok=True)
    if not (base / "front.png").exists():
        _front(base / "front.png")
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-n", "-f", "lavfi", "-i",
                    f"testsrc2=size=270x480:rate=24:duration={seconds}", "-f", "lavfi", "-i",
                    f"sine=sample_rate=48000:duration={seconds}", "-c:v", "h264_nvenc",
                    "-c:a", "aac", base / "take.mp4", "-map", "1:a", "-c:a", "aac", base / "master.m4a"],
                   check=True, timeout=45)


def _data(root):
    assets = {}
    for name, role in (("front.png", "image"), ("take.mp4", "capture"), ("master.m4a", "audio")):
        path = Path("01_资产") / name
        assets[path.stem] = {"path": path.as_posix(), "role": role,
                             "sha256": hashlib.sha256((root / path).read_bytes()).hexdigest()}
    rows = []
    for i, name in enumerate(("take", "take", "front")):
        number = "0" + str(i + 1)
        binding = {"unit": "本片", "shot_number": number, "asset_id": name,
                   "source": assets[name]["role"], "claim_ids": ["C1"]}
        if name == "take":
            binding.update(start_frame=i * 48, end_frame=i * 48 + 48, proof_group="action")
        else:
            binding["price_text"] = "19.90元（满两件）"
        rows.append({"shot_number": number, "start": i * 2, "end": i * 2 + 2,
                     "visual": "蓝色 & <script>test</script>", "spoken": "看看杯盖",
                     "subtitle": "蓝色水杯", "binding": binding})
    return {"product": {"sku_id": "BLUE-500"}, "offer": {"price_minor": 1990, "conditions": "满两件"},
            "rows": rows, "assets": assets, "plan": {"audio_master": "master", "offer_shots": ["03"],
                                                     "bindings": [r["binding"] for r in rows]},
            "packaging": {"cover": "封面", "copy": "文案", "tags": "#杯", "comment": "留言"},
            "target": 6, "render_sha256": "a" * 64}


def _video():
    return {"codec": "h264", "duration": 6.0, "start": 0.0, "width": 1080, "height": 1920, "pixels": "yuv420p",
            "rotation": 0, "sar": "1:1", "frames": 144, "fps": 24.0}


def _sound():
    return {"codec": "aac", "duration": 6.0, "start": 0.0, "sample_rate": 48000, "channels": 1, "peak_db": -16.1}


def _fake_probe(path, image=False):
    if image:
        return {"video": {"codec": "png", "width": 64, "height": 64, "rotation": 0, "sar": "1:1"}}
    return {"video": _video(), "audio": _sound()}


class EditTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        base = self.root / "01_资产"
        base.mkdir()
        for name in ("take.mp4", "front.png", "master.m4a"):
            (base / name).write_bytes(name.encode())
        self.data = _data(self.root)

    def test_no_io_preview_and_edit(self):
        before = list(self.root.rglob("*"))
        with patch.object(media, "_run", side_effect=AssertionError):
            edit = media.edit_list(self.root, self.data)
            self.assertEqual([s["output_end_frame"] for s in edit["segments"]], [48, 96, 144])
            with patch.object(media, "_probe", side_effect=_fake_probe):
                preview = media.render(self.root, self.data)
        self.assertFalse(preview["written"])
        self.assertEqual(before, list(self.root.rglob("*")))
        self.assertEqual(edit["audio_master"], "master")
        page = media._page(edit, preview)
        self.assertIn("&lt;script&gt;test&lt;/script&gt;", page)
        self.assertEqual(page.count("<button data-start="), 3)
        self.assertIn("19.90元（满两件）", page)
        text = media._layers(edit)
        self.assertIn("Dialogue: 1,0:00:04.00,0:00:06.00,Offer", text)
        self.assertEqual(text.count(",Sub,"), 3)

    def test_source_integrity_and_links(self):
        source = self.root / "01_资产/take.mp4"
        other = self.root / "alias.mp4"
        os.link(source, other)
        with self.assertRaisesRegex(ValueError, "独立文件"):
            media.edit_list(self.root, self.data)
        other.unlink()
        source.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "指纹"):
            media.edit_list(self.root, self.data)
        self.data["assets"]["take"]["path"] = "../take.mp4"
        with self.assertRaisesRegex(ValueError, "相对路径"):
            media.edit_list(self.root, self.data)

    def test_invalid_segments_proofs_and_master(self):
        changes = (
            lambda d: d.update(rows=[]),
            lambda d: d.update(target=7),
            lambda d: d["plan"].update(audio_master=None),
            lambda d: d["plan"].update(audio_master="front"),
            lambda d: d["plan"].update(offer_shots=[]),
            lambda d: d["rows"][0].update(start=0.1),
            lambda d: d["rows"][0].update(end=float("nan")),
            lambda d: d["rows"][1]["binding"].update(start_frame=49),
            lambda d: d["rows"][1]["binding"].update(start_frame=47),
            lambda d: d["rows"][1]["binding"].update(start_frame=True),
            lambda d: d["rows"][1]["binding"].pop("end_frame"),
            lambda d: d["rows"][1]["binding"].update(proof_group="other"),
            lambda d: d["rows"][1]["binding"].update(proof_group=None),
            lambda d: d["rows"][2]["binding"].update(proof_group="action"),
            lambda d: d["rows"][2]["binding"].update(source="generated"),
        )
        for index, change in enumerate(changes):
            d = copy.deepcopy(self.data)
            change(d)
            with self.subTest(index=index), self.assertRaises(ValueError):
                media.edit_list(self.root, d)
        d = copy.deepcopy(self.data)
        d["assets"]["other"] = d["assets"]["take"]
        d["rows"][1]["binding"]["asset_id"] = "other"
        with self.assertRaisesRegex(ValueError, "换源"):
            media.edit_list(self.root, d)

    def test_ass_safety(self):
        for bad in ("abc\nDialogue: xyz", r"{\an5}test", "长" * 30):
            self.data["rows"][1]["subtitle"] = bad
            with self.assertRaisesRegex(ValueError, "字幕"):
                media.render(self.root, self.data)

    def test_measure_no_stretch_or_truncated_voice(self):
        edit = media.edit_list(self.root, self.data)
        for row in ({"audio": dict(_sound(), duration=6.5)}, {"audio": dict(_sound(), duration=5.5)},
                    {"video": _video()}, {"audio": _sound(), "video": dict(_video(), frames=95)},
                    {"audio": _sound(), "video": dict(_video(), fps=25.0)}):
            with self.subTest(row=row), patch.object(media, "_probe", return_value=row), self.assertRaises(ValueError):
                media._measure(self.root, edit)

    def test_no_cpu_fallback_or_partial_receipt(self):
        with patch.object(media, "_probe", side_effect=_fake_probe), \
                patch.object(media, "_run", side_effect=ValueError("no NVENC")) as run, \
                self.assertRaisesRegex(ValueError, "NVENC"):
            media.render(self.root, self.data, True)
        run.assert_called_once()
        cmd = run.call_args.args[0]
        self.assertIn("h264_nvenc", cmd)
        self.assertIn("cuda", cmd)
        self.assertNotIn("libx264", cmd)
        self.assertFalse(list(self.root.rglob("render-*.json")))
        self.assertFalse(list((self.root / "04_分镜").rglob("*.mp4")))

    def test_reuse_and_verify_every_artifact(self):
        def encode(_root, _edit, _media, folder):
            (folder / "out.mp4").write_bytes(b"fixture-only")
        with patch.object(media, "_probe", side_effect=_fake_probe), \
                patch.object(media, "_encode", side_effect=encode) as render, \
                patch.object(media, "_inspect", return_value={"video": _video(), "audio": _sound()}):
            out = media.render(self.root, self.data, True)
            self.assertEqual(out["page_version"], 2)
            self.assertTrue(media.render(self.root, self.data, True)["reused"])
            render.assert_called_once()
            self.assertEqual(media.verify(self.root, self.data)["receipt_sha256"], out["receipt_sha256"])
        for key in ("review", "timeline", "layers", "artifact", "receipt"):
            path = self.root / out[key]
            original = path.read_bytes()
            path.write_bytes(b"{}")
            with self.subTest(key=key), self.assertRaises(ValueError):
                media.verify(self.root, self.data, quick=True)
            path.write_bytes(original)
        self.data["rows"][0]["subtitle"] = "替换"
        with self.assertRaises(ValueError):
            media.verify(self.root, self.data, quick=True)

    def test_old_receipt_is_reusable_but_never_accepts_a_replaced_page(self):
        edit = media.edit_list(self.root, self.data)
        paths = media._paths(self.data["render_sha256"])
        old = media._files(edit, paths, legacy=True)
        # 此摘要取自 v4.5.0 原版在同一剪辑单上的输出。
        self.assertEqual(hashlib.sha256(old["review"].encode()).hexdigest(),
                         "f6505097e6b8928ea023e4b765a6b9d1c2965fd3a0e2b6b64a0b2993d0a68256")
        for key in paths:
            (self.root / paths[key]).parent.mkdir(parents=True, exist_ok=True)
        for key, text in old.items():
            (self.root / paths[key]).write_bytes(text.encode())
        (self.root / paths["artifact"]).write_bytes(b"fixture")
        info = {"video": _video(), "audio": _sound()}
        receipt = media._receipt(edit, paths, old, hashlib.sha256(b"fixture").hexdigest(), info, legacy=True)
        self.assertNotIn("page_version", receipt)
        meta = self.root / paths["receipt"]
        meta.write_text(json.dumps(receipt), encoding="utf-8")
        with patch.object(media, "_probe", side_effect=_fake_probe), patch.object(media, "_inspect", return_value=info):
            self.assertTrue(media.render(self.root, self.data, True)["reused"])
        page = self.root / paths["review"]
        self.assertEqual(page.read_bytes(), old["review"].encode())
        for replacement in (old["review"] + " ", media._page(edit, paths)):
            page.write_bytes(replacement.encode())
            with self.assertRaisesRegex(ValueError, "审片页"):
                media.verify(self.root, self.data, quick=True)
        page.write_bytes(old["review"].encode())
        meta.write_text(json.dumps({**receipt, "page_version": 9}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "收据"):
            media.verify(self.root, self.data, quick=True)

    def test_refuse_orphan_and_preserve_old_movie(self):
        target = self.root / media._paths(self.data["render_sha256"])["artifact"]
        target.parent.mkdir(parents=True)
        target.write_bytes(b"original")
        with patch.object(media, "_probe", side_effect=_fake_probe), self.assertRaisesRegex(ValueError, "拒绝覆盖"):
            media.render(self.root, self.data, True)
        self.assertEqual(target.read_bytes(), b"original")

    def test_generated_receipt_dimensions_and_frames(self):
        edit = media.edit_list(self.root, self.data)
        clip = edit["sources"]["take"]
        clip.update(role="generated", expected_video={"width": 1080, "height": 1920, "frames": 144, "fps": 24})
        with patch.object(media, "_probe", side_effect=_fake_probe):
            media._measure(self.root, edit)
            for key in ("fps", "frames", "width", "height"):
                clip["expected_video"][key] += 1
                with self.assertRaisesRegex(ValueError, "生成规格"):
                    media._measure(self.root, edit)
                clip["expected_video"][key] -= 1

    def test_decoding_rejects_silent_missing_or_short_audio_and_truncated_video(self):
        edit = media.edit_list(self.root, self.data)
        self.assertEqual(media._sound_intervals(edit, "silence_start: 0 silence_end: 1")["01"], 1.0)
        with self.assertRaisesRegex(ValueError, "镜 01"):
            media._sound_intervals(edit, "silence_start: 0 silence_end: 2")
        for level, samples, frames in ((-91, 288000, 144), (-10, 249000, 144), (-16, 288000, 143)):
            result = subprocess.CompletedProcess([], 0, f"frame={frames}\nprogress=end",
                                                 f"n_samples: 0 n_samples: {samples} max_volume: {level} dB")
            with patch.object(media, "_probe", return_value=_fake_probe(None)), \
                    patch.object(media, "_run", return_value=result), self.assertRaises(ValueError):
                media._inspect(self.root / "tmp.mp4", edit)
        with self.assertRaisesRegex(ValueError, "主音轨"):
            media._check_output({"video": _video()}, edit)


@unittest.skipUnless(os.environ.get("STUDIO_COMMERCE_NVENC") == "1", "显式启用 GPU 实测")
class RealRenderTests(unittest.TestCase):
    def test_mixed_clip_silent_and_generated(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "中文 & clip"
            root.mkdir()
            generate_media(root)
            data = _data(root)
            data["plan"]["audio_master"] = "take"
            self.assertTrue(media.render(root, data, True)["written"])
            result = media.verify(root, data)
            self.assertEqual(result["media"]["video"], _video())
            self.assertEqual(result["media"]["audio"]["active_seconds"]["01"], 2.0)
            self.assertGreater(result["media"]["audio"]["peak_db"], -60)
            timeline = json.loads((root / result["timeline"]).read_text(encoding="utf-8"))
            self.assertEqual(timeline["audio_master"], "take")
            self.assertTrue(media.render(root, data, True)["reused"])
            data["render_sha256"] = "b" * 64
            data["plan"]["audio_master"] = None
            for row in data["rows"]:
                row["spoken"] = ""
            data["assets"]["gen1"] = dict(data["assets"]["take"], role="generated")
            data["rows"][2]["binding"].update(asset_id="gen1", source="generated")
            self.assertNotIn("audio", media.render(root, data, True)["media"])
            self.assertEqual(len(list((root / "04_分镜/成片").glob("*.mp4"))), 2)
            data["render_sha256"] = "c" * 64
            for r in data["rows"]:
                r["binding"] = {**r["binding"], "source": "image", "asset_id": "front"}
                for k in ("start_frame", "end_frame", "proof_group"):
                    r["binding"].pop(k, None)
            self.assertEqual(media.render(root, data, True)["media"]["video"]["frames"], 144)
