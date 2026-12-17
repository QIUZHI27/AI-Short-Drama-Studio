"""预检、相似度归并和可选依赖边界。使用固定的分数替身，不启动模型或处理媒体。"""
import hashlib
import json
import os
import sys
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from scripts import media_semantics as semantics

ROI = [0.25, 0.25, 0.75, 0.75]
ANCHOR = {"label": "红色袖口", "positive": "a red cuff", "negative": "a blue cuff", "roi": ROI}
REF = {"label": "袖口纹样", "path": "衣袖.png", "roi": ROI, "reference_roi": [0, 0, 0.5, 1]}


class Tensor:
    device = "cuda:1"
    dtype = "uint8"
    shape = (180, 320, 3)
    ndim = 3


class MediaSemanticsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.frames = [{"frame": i, "time": t, "rgb": Tensor()} for i, t in ((1, 0), (13, 0.46), (28, 1.09))]
        self.config = self.root / "config.json"
        self.config.write_text('{"model_type":"clip"}', encoding="utf-8")
        self.weights = self.root / "model.safetensors"
        self.weights.write_bytes(b"fixture")
        for name in ("merges.txt", "vocab.json", REF["path"]):
            (self.root / name).write_bytes(b"fixture")
        self.torch = SimpleNamespace(
            Tensor=Tensor, uint8="uint8", cuda=SimpleNamespace(is_available=lambda: True, device_count=lambda: 2),
            inference_mode=nullcontext, tensor=lambda *a, **k: SimpleNamespace(view=lambda *s: None))
        # 即使开发机已安装依赖也不触发真实导入。
        modules = patch.dict(sys.modules, {"torch": self.torch, "transformers": SimpleNamespace()})
        modules.start()
        self.addCleanup(modules.stop)

    def inspect(self, **overrides):
        kwargs = {"root": self.root, "model_dir": self.root, "device": "cuda:1", "samples": self.frames}
        return semantics.inspect_semantics(**{**kwargs, **overrides})

    def assert_unchecked(self, report, status="unavailable"):
        self.assertFalse(report["ok"])
        self.assertEqual(report["status"], status)
        self.assertIn("未检查", report["reason"])
        self.assertEqual(report["evidence"], [])
        self.assertNotIn(str(self.root), str(report))
        json.dumps(report, allow_nan=False)

    def test_english_anchor_contrast_and_bounds_are_required(self):
        semantics.validate_inputs([ANCHOR], [REF], root=self.root)
        for item in (dict(ANCHOR, positive="红袖口"), dict(ANCHOR, negative="123"),
                     dict(ANCHOR, negative="A   red CUFF"), dict(ANCHOR, positive=False),
                     dict(ANCHOR, label="sk-12345678901234567890"), dict(ANCHOR, guess=True),
                     {"label": "袖口", "positive": "red cuff"}, {"text": "红衣服"}):
            with self.subTest(item=item):
                self.assert_unchecked(self.inspect(anchors=[item]), "invalid")
        for region in ([0, 0, 0, 1], [0, 0, 1], [-0.1, 0, 1, 1], [0, 1, 1, 0], [0, 0, 1, 1.1],
                       [0, 0, True, 1], [0, 0, float("nan"), 1], ["0", 0, 1, 1], None):
            with self.subTest(region=region):
                self.assert_unchecked(self.inspect(anchors=[dict(ANCHOR, roi=region)]), "invalid")
                self.assert_unchecked(self.inspect(references=[dict(REF, reference_roi=region)]), "invalid")
        self.assert_unchecked(self.inspect(anchors=[ANCHOR, ANCHOR]), "invalid")
        self.assert_unchecked(self.inspect(anchors={}), "invalid")

    def test_reference_scope_extensions_and_hard_links(self):
        for name in ("../photo.png", "https://example.org/x.jpg", ".ssh/key.png", "missing.png",
                     "C:/local.png", "file.gif", str(self.root / REF["path"])):
            with self.subTest(name=name):
                self.assert_unchecked(self.inspect(references=[dict(REF, path=name)]), "invalid")
        self.assert_unchecked(self.inspect(references=[REF], root=None), "invalid")
        os.link(self.root / REF["path"], self.root / "copy.png")
        self.assert_unchecked(self.inspect(references=[REF]), "invalid")

    def test_no_weights_no_tokenizer_adapter_and_wrong_architecture(self):
        with patch.object(semantics, "_measure") as measure:
            self.assert_unchecked(self.inspect(model_dir=None))
            self.assert_unchecked(self.inspect(model_dir=self.root / "missing"))
            self.weights.rename(self.root / "pytorch_model.bin")
            self.assert_unchecked(self.inspect())
            self.weights.write_bytes(b"fixture")
            (self.root / "vocab.json").rename(self.root / "old_vocab.json")
            self.assert_unchecked(self.inspect(anchors=[ANCHOR]))
            self.config.write_text('{"model_type":"not-clip"}', encoding="utf-8")
            self.assert_unchecked(self.inspect())
            self.config.write_text('{"model_type":"clip", "auto_map":{}}', encoding="utf-8")
            self.assert_unchecked(self.inspect())
            self.config.write_text('{"model_type":"clip"}', encoding="utf-8")
            (self.root / "adapter_config.json").write_text("{}", encoding="utf-8")
            self.assert_unchecked(self.inspect())
            measure.assert_not_called()

    def test_never_falls_back_or_sends_invalid_tensors_to_gpu(self):
        with patch.object(semantics, "_model") as model:
            for device in ("cpu", "cuda:-1", "cuda:2", "mps"):
                self.assert_unchecked(self.inspect(device=device))
            self.assert_unchecked(self.inspect(device="cuda:0"), "invalid")
            self.frames[0]["rgb"].device = "cpu"
            self.assert_unchecked(self.inspect(), "invalid")
            self.torch.cuda.is_available = lambda: False
            self.assert_unchecked(self.inspect())
            with patch.dict(sys.modules, {"torch": None}):
                self.assert_unchecked(self.inspect())
            model.assert_not_called()

    def test_missing_first_frame_duplicate_reversed_or_nonfinite_times(self):
        for frames in ([], self.frames[1:], self.frames[::-1], [self.frames[0]] * 2,
                       [dict(self.frames[0], time=float("inf"))], [dict(self.frames[0], frame=True)],
                       [self.frames[0], dict(self.frames[1], time=0)], [dict(self.frames[0], rgb=None)]):
            with self.subTest(frames=frames):
                self.assert_unchecked(self.inspect(samples=frames), "invalid")
        self.assert_unchecked(self.inspect(samples=self.frames[:1]))

    def test_effective_clip_field_of_view_after_center_crop(self):
        region, size, offset, visible = semantics._geometry(320, 160, semantics.FULL, 224)
        self.assertEqual((region, size, offset), ((0, 0, 320, 160), (224, 448), (0, 112)))
        self.assertEqual(visible, [0.25, 0, 0.75, 1])
        region, size, offset, visible = semantics._geometry(320, 160, (0, 0, 0.5, 1), 224)
        self.assertEqual(region, (0, 0, 160, 160))
        self.assertEqual(visible, [0, 0, 0.5, 1])
        with self.assertRaises(semantics.Invalid):
            semantics._geometry(320, 160, (0, 0, 0.001, 1), 224)

    def test_negatives_not_probabilities_tie_breaking_and_bad_scores(self):
        report = semantics._series("text", "衣物", ROI, self.frames, [[0.5, -0.75], [0.25, 0.5], [0.25, 0.5]])
        self.assertEqual(report["metric"], "cosine_margin")
        self.assertEqual(report["frames"][0]["score"], 1.25)
        self.assertEqual(report["worst"], {"frame": 13, "time": 0.46, "positive": 0.25,
                                          "negative": 0.5, "score": -0.25})
        self.assertEqual(report["mean"], 0.25)
        for invalid in ([], [[0]], [[0], [1.1], [1]], [[0], [1], [float("nan")]]):
            with self.assertRaises(semantics.Unavailable):
                semantics._series("reference", "衣物", ROI, self.frames, invalid)

    def test_loader_requests_local_safetensors_and_rejects_partial_model(self):
        loader = MagicMock()
        sys.modules["transformers"].CLIPModel = loader
        fake = MagicMock()
        fake.to.return_value.eval.return_value.parameters.return_value = [Tensor()]
        loader.from_pretrained.return_value = (fake, {})
        semantics._model(self.root, "cuda:1")
        loader.from_pretrained.assert_called_once_with(str(self.root), use_safetensors=True,
                                                       output_loading_info=True, local_files_only=True,
                                                       trust_remote_code=False)
        fake.to.assert_called_once_with("cuda:1")
        for key in ("missing_keys", "unexpected_keys", "mismatched_keys", "error_msgs"):
            loader.from_pretrained.return_value = (fake, {key: ["projection"]})
            with self.assertRaises(semantics.Unavailable):
                semantics._model(self.root, "cuda:1")
        loader.from_pretrained.return_value = (fake, {})
        with self.assertRaises(semantics.Unavailable):
            semantics._model(self.root, "cuda:0")

    def test_tokenizer_local_only_never_silently_truncates(self):
        loader = MagicMock()
        sys.modules["transformers"].CLIPTokenizer = loader
        tokenizer = loader.from_pretrained.return_value
        tokenizer.return_value = {"input_ids": SimpleNamespace(shape=(2, 78))}
        model = MagicMock()
        model.config.text_config.max_position_embeddings = 77
        with self.assertRaises(semantics.Invalid):
            semantics._texts(self.root, [ANCHOR], model, "cuda:1")
        loader.from_pretrained.assert_called_once_with(str(self.root), local_files_only=True, trust_remote_code=False)
        tokenizer.assert_called_once_with(["a red cuff", "a blue cuff"], padding=True, truncation=False,
                                          return_tensors="pt")
        model.get_text_features.assert_not_called()

    def test_end_to_end_aggregation_reuses_each_roi_and_keeps_true_times(self):
        model = MagicMock()
        model.config.vision_config = SimpleNamespace(image_size=224, hidden_size=768, num_hidden_layers=12,
                                                    patch_size=32)
        full, local, ref = MagicMock(), MagicMock(), MagicMock()
        full.__getitem__.return_value.__matmul__.return_value.tolist.return_value = [[0.7], [0.55]]
        local.__matmul__.side_effect = [SimpleNamespace(tolist=lambda: [[0.25, 0.1], [0.2, 0.3], [0.5, 0.1]]),
                                        SimpleNamespace(tolist=lambda: [[0.9], [0.6], [0.8]])]
        with (patch.object(semantics, "_model", return_value=model),
              patch.object(semantics, "_images", side_effect=[
                  (full, list(semantics.FULL)), (local, ROI), (ref, REF["reference_roi"])]) as images,
              patch.object(semantics, "_texts", return_value=MagicMock()),
              patch.object(semantics, "_reference", return_value=(Tensor(), "b" * 64))):
            report = self.inspect(anchors=[ANCHOR], references=[REF])
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["model"], "CLIP-ViT-B/32")
        self.assertEqual(report["weights_sha256"], hashlib.sha256(b"fixture").hexdigest())
        self.assertRegex(report["model_sha256"], "^[a-f0-9]{64}$")
        self.assertEqual(images.call_count, 3)
        motion, text, ref = report["evidence"]
        self.assertEqual([v["kind"] for v in report["evidence"]], ["continuity", "text", "reference"])
        self.assertEqual([r["frame"] for r in motion["frames"]], [13, 28])
        self.assertEqual(motion["worst"]["time"], 1.09)
        self.assertEqual(text["worst"]["frame"], 13)
        self.assertLess(text["worst"]["score"], 0)
        self.assertEqual(text["roi"], ROI)
        self.assertEqual(ref["reference_sha256"], "b" * 64)
        self.assertEqual(ref["worst"]["score"], 0.6)
        self.assertEqual(ref["reference_roi"], REF["reference_roi"])
        serialized = json.dumps(report, allow_nan=False)
        for hidden in (ANCHOR["positive"], "identity", "face_id", str(self.root), "rgb"):
            self.assertNotIn(hidden, serialized)

    def test_model_changed_mid_run_or_external_exception_discards_result(self):
        def replace(*args):
            self.weights.write_bytes(b"changed while running")
            return {"evidence": [{"kind": "text"}]}

        with patch.object(semantics, "_measure", side_effect=replace):
            self.assert_unchecked(self.inspect())
        with patch.object(semantics, "_measure", side_effect=RuntimeError(str(self.root))):
            self.assert_unchecked(self.inspect())
