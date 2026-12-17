"""检查接缝取样计划，只使用模拟时间戳和数值，不调用媒体工具。"""
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from scripts import check_seams as seams
except ModuleNotFoundError as exc:
    if exc.name not in ("numpy", "PIL"):
        raise
    seams = None


@unittest.skipIf(seams is None, "接缝模块需要 numpy 和 Pillow")
class SeamSampling(unittest.TestCase):
    def test_static_hard_cut_does_not_look_like_a_dissolve(self):
        with patch.object(seams, "_gray_arr", side_effect=lambda v: seams.np.array([v])):
            result = seams.classify_transition([20] * 4, [200] * 4)
        self.assertEqual(result["type"], "cut")
        self.assertEqual(result["smoothness"], 0)

    def measure(self, tail, head, short=False):
        pairs = [("A", "a", "B", "b"), ("B", "b", "C", "c")]
        with (patch.object(seams, "probe_duration", return_value=0.2 if short else 3) as probe,
              patch.object(seams, "grab_frame", side_effect=lambda path, t, out: (path, round(t, 3))) as grab,
              patch.object(seams, "seam_metrics", side_effect=lambda *args: {}),
              patch.object(seams, "classify_transition", return_value={"type": "cut"}),
              patch.object(seams, "composite_score", return_value=0),
              patch.object(seams, "motion_flow_metrics", return_value={}) as motion):
            rows = seams.check_pairs(pairs, Path("."), tail, head)
        self.assertEqual(len(rows), 2)
        self.assertEqual(probe.call_count, 3)
        return grab.call_count, motion.call_args_list[0].args

    def test_shared_motion_samples(self):
        calls, samples = self.measure(.12, .12)
        self.assertEqual(calls, 16)
        self.assertEqual(samples, (("a", 2.76), ("a", 2.88), ("b", .12), ("b", .24)))

    def test_asymmetric_window_and_short_clip_keep_original_timepoints(self):
        _, samples = self.measure(.12, .15)
        self.assertEqual(samples[-1], ("b", .3))
        _, samples = self.measure(.12, .12, short=True)
        self.assertEqual(samples, (("a", -.04), ("a", .08), ("b", .12), ("b", .24)))
