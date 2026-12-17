"""媒体信号边界及可选实机回归。STUDIO_TEST_CUDA=1 启用临时 NVENC + CUDA 样片。"""
import io
import json
import os
import queue
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts import media_signals as ms


class SignalTests(unittest.TestCase):
    def test_no_cpu_fallback_for_bad_device_missing_gpu_or_missing_dependency(self):
        source = Path(__file__)
        for opts in ({"device": "cpu"}, {"sample_count": 33}, {"sample_count": 0}, {"timeout": 0}):
            self.assertFalse(ms.inspect_media(source, **opts)["available"])
        fake = SimpleNamespace(device=lambda name: name, cuda=SimpleNamespace(is_available=lambda: False))
        samples = []
        with (patch.object(ms.shutil, "which", return_value="ffmpeg"),
              patch.object(ms, "_probe") as probe, patch.object(ms.importlib, "import_module", return_value=fake) as load):
            result = ms.inspect_media(source, samples=samples)
            self.assertFalse(result["available"])
            self.assertIn("CUDA", result["reason"])
            self.assertEqual(result["findings"], [])
            self.assertEqual(samples, [])
            load.side_effect = ImportError("private value")
            self.assertNotIn("private value", json.dumps(ms.inspect_media(source)))
            probe.assert_not_called()

    def test_timeout_is_unavailable_without_partial_samples_or_raw_errors(self):
        fake = SimpleNamespace(device=lambda _: SimpleNamespace(index=0),
                               cuda=SimpleNamespace(is_available=lambda: True, device_count=lambda: 1))
        samples = []
        with (patch.object(ms.shutil, "which", return_value="ffmpeg"),
              patch.object(ms.subprocess, "run", side_effect=subprocess.TimeoutExpired("private", 1)) as run,
              patch.object(ms.importlib, "import_module", return_value=fake)):
            result = ms.inspect_media(__file__, samples=samples)
        self.assertNotIn("-show_frames", run.call_args.args[0])
        self.assertGreater(run.call_args.kwargs["timeout"], 0)
        self.assertFalse(result["available"])
        self.assertIn("超时", result["reason"])
        self.assertNotIn("private", json.dumps(result))
        self.assertEqual(samples, [])

    def test_cuda_pipeline_preserves_timing_and_shape(self):
        cmd = ms._video_cmd(Path("demo.mp4"), 3, 2, 448, 252)
        for flag, expected in (("-hwaccel", "cuda"), ("-hwaccel_device", "2"), ("-map", "0:3"),
                               ("-hwaccel_output_format", "cuda"), ("-fps_mode", "passthrough")):
            self.assertEqual(cmd[cmd.index(flag) + 1], expected)
        filters = cmd[cmd.index("-vf") + 1]
        self.assertEqual(filters, "scale_cuda=448:252:format=nv12:passthrough=0,"
                                  "hwdownload,format=nv12,showinfo=checksum=0")
        self.assertIn("-copyts", cmd)
        self.assertEqual(ms._geometry({"width": 1920, "height": 1080}), (448, 252, 0))
        self.assertEqual(ms._geometry({"width": 1080, "height": 1920}), (252, 448, 0))
        self.assertEqual(ms._geometry({"width": 720, "height": 576, "sample_aspect_ratio": "64:45",
                                       "side_data_list": [{"rotation": -90}]}), (448, 252, 3))

    def test_read_real_integer_pts_including_negative_offsets(self):
        logs = (b"[Parsed_showinfo_3 @ x] config in time_base: 1/1000, frame_rate: 30/1\n"
                b"[Parsed_showinfo_3 @ x] n: 0 pts: -125 pts_time:-0.125 duration: 40 duration_time:0.04\n"
                b"[Parsed_showinfo_3 @ x] n: 1 pts: -85 pts_time:-0.085 duration: 250 duration_time:0.25\n")
        stamps = queue.SimpleQueue()
        ms._read_pts(io.BytesIO(logs), stamps)
        self.assertEqual(stamps.get_nowait(), (0, -0.125, 0.04))
        self.assertEqual(stamps.get_nowait(), (1, -0.085, 0.25))
        self.assertIsNone(stamps.get_nowait())

    def test_vfr_boundaries_and_flash_do_not_double_count(self):
        times = [0, .035, .20, .40, 1.15, 1.20, 1.25]
        rows = [(1, 0, 0, 0), (1, 0, 0, 0), (0, .5, .5, .5), (0, .5, .001, .5),
                (0, 1, .5, .5), (0, .5, .5, .007)]
        findings = list(ms._video_events(times, rows))
        result = {f["rule"]: (f["frame"], f["end_frame"], f["start"], f["end"]) for f in findings}
        self.assertEqual(result, {"MS1": (1, 2, 0, .2), "MS2": (3, 4, .2, 1.15),
                                  "MS3": (3, 3, .2, .4), "MS4": (5, 5, 1.15, 1.2)})
        self.assertEqual(len(findings), 4)
        self.assertTrue(all(f["level"] == "WARN" for f in findings))
        self.assertEqual(list(ms._video_events([0, .1, .19], rows[:2])), [])

    def test_silence_clipping_and_offset_are_separate_signals(self):
        times = [i / 10 for i in range(11)]
        video = {"start_time": 3.0}
        audio = {"present": True, "sample_rate": 48000, "start_time": 3.2, "duration": 1.0}
        events = list(ms._audio_events(times, video, audio, [0] * 25 + [1] * 25,
                                       [0] * 25 + [1] + [0] * 24, .02))
        self.assertEqual([f["rule"] for f in events], ["MS6", "MS7", "MS8"])
        self.assertEqual([events[0][k] for k in ("frame", "end_frame", "start", "end")], [3, 7, .2, .7])
        self.assertEqual(events[1]["evidence"]["peak"], 1)
        self.assertEqual(events[2]["evidence"], {"start_delta": .2, "duration_delta": 0, "end_delta": .2})
        absent = list(ms._audio_events(times, video, {"present": False}, [], [], 0))
        self.assertEqual([(f["rule"], f["level"]) for f in absent], [("MS5", "WARN")])

    @unittest.skipUnless(os.environ.get("STUDIO_TEST_CUDA") == "1", "需显式启用 CUDA/NVENC 实机回归")
    def test_real_nvenc_and_torch_cuda_preserve_batch_boundaries(self):
        import torch

        self.assertTrue(torch.cuda.is_available())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "短片.mov"
            sound = Path(tmp) / "音轨.f32"
            # 在显卡生成 NV12 与 PCM；仅在输送给 FFmpeg 时拷回主存。
            x = torch.full((40, 192, 192), 128, dtype=torch.uint8, device="cuda:0")
            x[:5, :128] = 16
            x[15, :128] = 235
            signal = torch.zeros(105600, device="cuda:0", dtype=torch.float32)
            signal[95999:96002] = 1
            sound.write_bytes(signal.cpu().numpy().tobytes())
            subprocess.run(["ffmpeg", "-v", "error", "-f", "rawvideo", "-pixel_format", "nv12",
                            "-video_size", "192x128", "-framerate", "20", "-i", "-",
                            "-f", "f32le", "-ar", "48000", "-ac", "1", "-i", str(sound),
                            "-c:v", "h264_nvenc", "-gpu", "0", "-c:a", "pcm_f32le", str(path)],
                           input=x.cpu().numpy().tobytes(), timeout=20, capture_output=True, check=True)
            for n, expected in ((1, [1]), (2, [1, 40]), (5, [1, 11, 21, 31, 40])):
                samples = []
                result = ms.inspect_media(path, samples=samples, sample_count=n)
                self.assertTrue(result["ok"], result)
                json.dumps(result, allow_nan=False)
                self.assertEqual([s["frame"] for s in samples], expected)
                for sample in samples:
                    rgb = sample["rgb"]
                    self.assertTrue(rgb.is_cuda)
                    self.assertEqual((rgb.dtype, tuple(rgb.shape)), (torch.uint8, (128, 192, 3)))
                self.assertEqual(result["backend"]["device"], "cuda:0")
                self.assertEqual(result["video"]["frames"], 40)
                self.assertEqual(result["audio"]["duration"], 2.2)
                found = {row["rule"]: row for row in result["findings"]}
                self.assertEqual(set(found), {"MS1", "MS2", "MS3", "MS4", "MS6", "MS7", "MS8"})
                self.assertEqual(found["MS4"]["frame"], 16)
                self.assertEqual(found["MS2"]["frame"], 17)
                self.assertEqual(found["MS8"]["evidence"]["duration_delta"], .2)
