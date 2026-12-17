"""按捕捉的模型与入口诊断，不运行模型，也不读取项目外的文件。"""
import json
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from scripts import generation_trace, review_ledger
from scripts import model_profiles as profiles


def spec(model="Wan2.1", version="2.1", provider=profiles.WAN, **params):
    return {"model": model, "model_version": version, "provider": provider,
            "width": 832, "height": 480, "frames": 81, "fps": 16, "seed": 4,
            "prompt": "纸角弹起。", "references": [], "parameters": params}


def ltx(**params):
    return spec("LTX-Video", "0.9.8", profiles.LTX, pipeline_config=profiles.LTX_CONFIGS[1], **params)


class ProfileTests(unittest.TestCase):
    def test_all_observed_symptoms_have_action_and_verification(self):
        self.assertEqual(set(review_ledger.SYMPTOMS), set(profiles.REPAIRS))
        d = profiles.diagnose(spec(task="i2v-14B"))
        tips = profiles.repair_tips(d, [*review_ledger.SYMPTOMS, "F19"])
        self.assertEqual(len(tips), len(review_ledger.SYMPTOMS))
        self.assertTrue(all(tip["check"] and "输入图" in tip["action"] for tip in tips))
        with self.assertRaises(ValueError):
            profiles.repair_tips(d, ["L04"])

    def test_repository_examples_keep_distinct_profiles_and_private_text(self):
        root = Path(__file__).resolve().parents[1] / "examples"
        for filename, profile in (("wan21", "wan2.1"), ("ltx098", "ltx-video-0.9.8"),
                                  ("seedance25", "seedance-2.5")):
            source = f"prompt-craft/{filename}.example.json"
            original = (root / source).read_bytes()
            p = subprocess.run([sys.executable, "-S", "-X", "utf8", generation_trace.__file__,
                                "preview", root, "--input-spec", source, "--symptom", "F19", "--json"],
                               check=True, capture_output=True, encoding="utf-8", timeout=20)
            report = json.loads(p.stdout)
            self.assertEqual(report["profile"], profile)
            self.assertEqual(report["repairs"][0]["symptom"], "F19")
            self.assertNotIn(json.loads(original)["prompt"], p.stdout)
            self.assertEqual((root / source).read_bytes(), original)

    def inspect(self, trace, profile=None):
        original = deepcopy(trace)
        result = profiles.diagnose(trace, profile)
        self.assertEqual(trace, original)
        findings = result["findings"]
        self.assertEqual(result["summary"]["total"], len(findings))
        self.assertEqual(result["ok"], not any(f["level"] == "FAIL" for f in findings))
        self.assertTrue(all(f["msg"] and f["fix"] for f in findings))
        return result, {f["rule"] for f in findings}

    def test_unknown_versions_and_explicit_conflicts_are_not_overridden(self):
        for trace, requested in ((spec("Wan2.2"), "wan2.1"), (spec(version="2.2"), None),
                                 (spec(), "seedance-2.0"), (spec("LTX-2", "0.9.8"), "auto"),
                                 (spec("seedance-2.5", "2.0"), None),
                                 (spec("LTX-Video", "0.9.8", profiles.LTX,
                                       pipeline_config="configs/ltxv-13b-0.9.7-dev.yaml"), None)):
            with self.subTest(trace=trace, requested=requested):
                result, codes = self.inspect(trace, requested)
                self.assertEqual((result["profile"], result["pinned"], codes), ("unknown", False, {"M00"}))
        with self.assertRaises(ValueError):
            profiles.diagnose(spec(), "wrong")

    def test_wan_cli_and_custom_size_rules(self):
        trace = spec(task="t2v-1.3B", size="1280*720")
        result, codes = self.inspect(trace)
        self.assertEqual(codes, {"W01"})
        self.assertFalse(result["ok"])
        trace["provider"] = "custom"
        result, codes = self.inspect(trace)
        self.assertEqual(codes, {"M01", "W01"})
        self.assertTrue(result["ok"])
        trace["provider"] = "Wan-Video/Wan2.1@9737cba"
        trace["parameters"].update(task="t2v-14B", use_prompt_extend=True)
        trace["frames"] = 80
        result, codes = self.inspect(trace)
        self.assertEqual(codes, {"W02", "W03"})
        self.assertTrue(result["pinned"] and result["ok"])
        trace["parameters"]["task"] = "vace-1.3B"
        self.assertEqual(self.inspect(trace)[1], {"W00"})

    def test_wan_image_modes_use_area_and_ordered_inputs(self):
        trace = spec(task="i2v-14B", size="832*480")
        trace.update(width=640, height=640, references=[{"role": "first_frame", "path": "a.png"}])
        self.assertEqual(self.inspect(trace)[1], set())
        trace["parameters"].update(task="flf2v-14B")
        result, codes = self.inspect(trace)
        self.assertEqual(codes, {"W04", "W05"})
        self.assertTrue(result["ok"])
        trace["references"].append({"role": "last_frame", "path": "b.png"})
        trace["parameters"].update(size="1280*720", first_frame="a.png", last_frame="b.png")
        self.assertEqual(self.inspect(trace)[1], set())
        trace["prompt"] = "Her fingers come to rest on the rim of the bowl."
        result, codes = self.inspect(trace)
        self.assertEqual(codes, {"W06"})
        self.assertTrue(result["ok"])

    def test_ltx_padding_prompt_and_default_strength_are_not_errors(self):
        trace = ltx(conditioning_media_paths=["a.png"], conditioning_start_frames=[80])
        trace.update(width=810, height=477, frames=82, references=[{"role": "image", "path": "a.png"}])
        result, codes = self.inspect(trace)
        self.assertEqual((result["mode"], result["ok"], codes), ("conditioning", True, {"T01", "T02"}))
        trace["prompt"] = "word " * 201
        trace["parameters"]["conditioning_strengths"] = []
        self.assertEqual(self.inspect(trace)[1], {"T02", "T03"})

    def test_ltx_frame_strength_and_list_boundaries(self):
        trace = ltx(conditioning_media_paths=["a.png", "b.png"])
        trace["references"] = [{"role": "image", "path": p} for p in ("a.png", "b.png")]
        for starts, strengths, code in ((None, None, "T05"), ([0], None, "T05"),
                                        ([0, 81], [], "T05"), ([-1, 0], None, "T05"),
                                        ([0, 1], [1], "T06"), ([0, 1], [0, 1.1], "T06"),
                                        ([0, 1], [True, 0.5], "T06"), ([0, 80], [0, 1], None)):
            with self.subTest(starts=starts, strengths=strengths):
                trace["parameters"].update(conditioning_start_frames=starts, conditioning_strengths=strengths)
                result, codes = self.inspect(trace)
                self.assertEqual(result["ok"], code is None)
                if code:
                    self.assertIn(code, codes)

    def test_seedance_versions_get_distinct_advisory_only_limits(self):
        trace = spec("Seedance", "2.0", "local", mode="m2v")
        trace.update(prompt="雨" * 1800 + "@图片3", frames=320,
                     references=[{"role": "image", "path": f"{i}.png"} for i in range(2)])
        result, codes = self.inspect(trace)
        self.assertEqual(codes, {"S01", "S02", "S04", "S05"})
        self.assertTrue(result["ok"])
        trace.update(model="seedance-2.5", model_version="2.5")
        self.assertEqual(self.inspect(trace)[1], {"S04", "S05"})
        trace["prompt"] = "{请看@图片7} 按住纸角。"
        self.assertEqual(self.inspect(trace)[1], {"S05"})
        trace["parameters"]["mode"] = "first_last_frame"
        self.assertNotIn("S06", self.inspect(trace)[1])
        trace.update(model="seedance", model_version="2.0")
        self.assertIn("S06", self.inspect(trace)[1])

    def test_cli_preview_does_not_expose_untracked_media_or_prompt(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "spec.json"
            trace = ltx(input_media_path="a.png", conditioning_media_paths=["private.png"],
                        conditioning_start_frames=[0])
            trace["references"] = [{"role": "image", "path": "a.png"}]
            (root / "a.png").write_bytes(b"test")
            path.write_text(json.dumps(trace), encoding="utf-8")
            cp = subprocess.run([sys.executable, generation_trace.__file__, "preview", root,
                                 "--input-spec", path.name, "--json"], check=False, capture_output=True,
                                text=True, encoding="utf-8", timeout=10)
            self.assertEqual(cp.returncode, 1, cp.stdout + cp.stderr)
            self.assertNotIn("private.png", cp.stdout)
            self.assertNotIn(trace["prompt"], cp.stdout)
            self.assertIn("M03", {f["rule"] for f in json.loads(cp.stdout)["findings"]})
            trace["references"].append({"role": "image", "path": "private.png"})
            (root / "private.png").write_bytes(b"test2")
            path.write_text(json.dumps(trace), encoding="utf-8")
            captured = generation_trace.capture(root, path.name)
            self.assertTrue(self.inspect(captured)[0]["ok"])
            captured["references"].reverse()
            self.assertFalse(self.inspect(captured)[0]["ok"])
