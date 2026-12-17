"""编译只做本地文本和文件核对，参考输入用临时字节样本代替。"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import generation_trace, prompt_compiler


class CompilerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.script = Path(prompt_compiler.__file__)
        examples = self.script.parents[1] / "examples" / "prompt-compiler"
        for path in examples.glob("*.json"):
            shutil.copyfile(path, self.root / path.name)
        self.zh = self.load("intent.zh.json")
        self.en = self.load("intent.en.json")
        self.seedance = self.load("seedance.json")
        self.wan = self.load("wan.json")
        self.ltx = self.load("ltx.json")

    def load(self, file):
        return json.loads((self.root / file).read_text(encoding="utf-8"))

    def save(self, file, data):
        (self.root / file).write_text(json.dumps(data), encoding="utf-8")

    def cli(self, *extra, intent="intent.zh.json", target="seedance.json", code=0):
        cmd = [sys.executable, "-B", "-S", "-X", "utf8", self.script, "compile", self.root,
               "--intent", intent, "--target", target, "--json", *extra]
        result = subprocess.run(cmd, capture_output=True, encoding="utf-8", timeout=15, check=False)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        if "--include-content" not in extra:
            for private in ("林舟", "木匣", "等一下", "Lin pinches", "秘密", self.root.name, target, intent):
                self.assertNotIn(private, result.stdout + result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["ok"], code == 0)
        return data

    def compile(self, target, *, intent="intent.zh.json", **kwargs):
        self.save("target.json", target)
        return prompt_compiler.compile_spec(self.root, intent, "target.json", **kwargs)

    def refs(self, *roles, en=False):
        refs = []
        for i, role in enumerate(roles):
            name = f"秘密素材{i}.bin"
            (self.root / name).write_bytes(name.encode())
            purpose = f"preserve the pose in view {i}" if en else f"固定第{i}个动作的手势"
            refs.append({"path": name, "role": role, "purpose": purpose})
        return refs

    def test_cli_read_only_preview_source_map_and_capture(self):
        original = set(self.root.iterdir())
        preview = self.cli()
        self.assertEqual(set(self.root.iterdir()), original)
        self.assertFalse(preview["written"])
        self.assertNotIn("spec", preview)
        self.assertNotIn("input_sha256", preview)
        output = "_inputs/成品.json"
        result = self.cli("--output", output, "--include-content")
        spec = self.load(output)
        self.assertEqual(result["spec"], spec)
        self.assertEqual(preview["spec_sha256"], hashlib.sha256(generation_trace._canonical(spec)).hexdigest())
        self.assertEqual(preview["spec_sha256"], result["spec_sha256"])
        trace = generation_trace.capture(self.root, output)
        generation_trace.validate(trace)
        self.assertEqual(trace["sha256"], result["input_sha256"])
        self.assertEqual(spec["compiled"]["segments"], preview["segments"])
        cursor = 0
        for segment in preview["segments"]:
            self.assertEqual(cursor, segment["start"])
            self.assertGreater(segment["end"], cursor)
            cursor = segment["end"]
        self.assertEqual(cursor, len(spec["prompt"]))
        self.assertIn("0–2秒", spec["prompt"])
        self.assertIn(self.zh["beats"][1]["dialogue"], spec["prompt"])
        self.assertIsNone(spec["seed"])
        self.assertEqual(self.cli("--output", output, code=2)["findings"][0]["rule"], "PC06")
        self.assertEqual(self.load(output), spec)

    def test_seedance_roles_mixed_kind_indices_and_version(self):
        roles = ("character", "voice", "motion", "scene", "audio", "style")
        refs = self.refs(*roles)
        for version in ("2.0", "2.5"):
            target = {**self.seedance, "model_version": version, "parameters": {"mode": "m2v", "steps": 12},
                      "negative_prompt": "多余手指", "references": refs}
            spec = self.compile(target)
            self.assertEqual({k: spec[k] for k in target}, target)
            self.assertEqual(spec["compiled"]["profile"], "seedance-" + version)
            tags = ("@图片1", "@音频1", "@视频1", "@图片2", "@音频2", "@图片3")
            for i, tag in enumerate(tags):
                line = spec["prompt"].splitlines()[i]
                self.assertEqual(line, f"{tag} {refs[i]['purpose']}。")
            self.assertNotIn("秘密素材", spec["prompt"])
        self.assertIn("Lin pinches", self.compile(self.seedance, intent="intent.en.json")["prompt"])

    def test_endpoint_modes_preserve_order_and_paths(self):
        first, last = self.refs("first_frame", "last_frame")
        seed = {**self.seedance, "parameters": {"mode": "first_last_frame"}}
        wan = {**self.wan, "parameters": {"task": "flf2v-14B", "size": "1280*720",
                                          "first_frame": first["path"], "last_frame": last["path"]}}
        for target in (seed, wan):
            text = self.compile({**target, "references": [first, last]})["prompt"]
            self.assertLess(text.index(first["purpose"]), text.index("钥匙齿沿桌面"))
            self.assertGreater(text.index(last["purpose"]), text.index("钥匙齿沿桌面"))
            with self.assertRaises(ValueError):
                self.compile({**target, "references": [last, first]})
        self.assertIn(first["purpose"], self.compile({**seed, "references": [first]})["prompt"])
        wan["parameters"]["first_frame"] = last["path"]
        with self.assertRaisesRegex(ValueError, "顺序"):
            self.compile({**wan, "references": [first, last]})

    def test_wan_start_with_motion_for_image_and_camera_for_text(self):
        for task in ("t2v-1.3B", "t2v-14B"):
            params = {**self.wan["parameters"], "task": task}
            self.assertTrue(self.compile({**self.wan, "parameters": params})["prompt"].startswith(self.zh["camera"]))
        ref, = self.refs("image")
        params = {**self.wan["parameters"], "task": "i2v-14B", "image": ref["path"]}
        target = {**self.wan, "parameters": params, "references": [ref]}
        text = self.compile(target)["prompt"]
        self.assertLess(text.index(self.zh["beats"][0]["action"]), text.index(self.zh["subject"]))
        self.assertIn(ref["purpose"], text)
        self.assertNotIn("@图片", text)
        with self.assertRaises(ValueError):
            self.compile({**target, "references": []})
        params["image"] = "nonexistent.bin"
        with self.assertRaises(ValueError):
            self.compile(target)

    def test_t2v_same_source_uses_distinct_model_orders_without_losing_a_phrase(self):
        for lang, doc in (("zh", self.zh), ("en", self.en)):
            intent = f"intent.{lang}.json"
            targets = [self.seedance, self.wan] + ([self.ltx] if lang == "en" else [])
            specs = [self.compile(target, intent=intent) for target in targets]
            self.assertEqual(len({s["compiled"]["intent_sha256"] for s in specs}), 1)
            self.assertEqual(len({s["prompt"] for s in specs}), len(specs))
            orders = [[s["source"] for s in spec["compiled"]["segments"]] for spec in specs]
            self.assertEqual(orders[0][:3], ["intent.subject", "intent.scene", "intent.beats[0].action"])
            self.assertEqual(orders[1][:5], ["intent.camera", "intent.scene", "intent.light",
                                             "intent.subject", "intent.beats[0].action"])
            if lang == "en":
                self.assertEqual(orders[2][:6], ["intent.beats[0].action", "intent.subject", "intent.scene",
                                                 "intent.camera", "intent.light", "intent.beats[1].action"])
            lines = specs[0]["prompt"].splitlines()
            self.assertTrue(any(all(v in line for v in (doc["beats"][1]["action"], doc["beats"][1]["dialogue"],
                                                        doc["beats"][1]["end_state"])) for line in lines))
            phrases = [doc[k] for k in ("camera", "light", "subject", "scene", "sound") if k in doc]
            phrases += [v for beat in doc["beats"] for v in beat.values() if isinstance(v, str)]
            for spec in specs:
                for phrase in phrases:
                    self.assertEqual(spec["prompt"].count(phrase), 1)
            for order in orders[1:]:
                self.assertCountEqual(order, orders[0])

    def test_ltx_modes_are_single_paragraph_and_keep_original_dialogue(self):
        base, cond = self.refs("video", "image", en=True)
        for primary, conditions, mode in ((False, False, "t2v"), (True, False, "input_media"),
                                          (False, True, "conditioning"), (True, True, "input+conditioning")):
            params = self.ltx["parameters"].copy()
            refs = []
            if primary:
                params["input_media_path"] = base["path"]
                refs.append(base)
            if conditions:
                params.update(conditioning_media_paths=[cond["path"]], conditioning_start_frames=[24])
                refs.append(cond)
            target = {**self.ltx, "parameters": params, "references": refs}
            spec = self.compile(target, intent="intent.en.json")
            self.assertEqual(spec["compiled"]["mode"], mode)
            self.assertEqual(spec["parameters"], params)
            text = spec["prompt"]
            self.assertTrue(text.startswith(self.en["beats"][0]["action"]))
            self.assertIn(self.en["beats"][1]["dialogue"], text)
            self.assertNotIn("\n", text)
            if conditions:
                self.assertIn("At frame 24, " + cond["purpose"], text)
            if primary and conditions:
                self.assertLess(text.index(base["purpose"]), text.index(cond["purpose"]))
                with self.assertRaises(ValueError):
                    self.compile({**target, "references": refs[::-1]}, intent="intent.en.json")

    def test_continuity_binding_chinese_and_explicit_english_only(self):
        bound = {"unit": "第1集", "shot": "01"}
        spec = self.compile(self.seedance, **bound)
        sha = spec["compiled"]["continuity_sha256"]
        self.assertIn("林舟右手持铜钥匙", spec["prompt"])
        self.assertNotIn("F19", spec["prompt"])
        self.assertEqual(spec["prompt"].count("再提起铜钥匙"), 1)
        error = self.cli("--unit", "第1集", "--shot", "01", target="ltx.json", intent="intent.en.json", code=1)
        self.assertIn(sha, error["findings"][0]["msg"])
        self.en["continuity"] = {"sha256": sha, "entry": "The key lies on the table.",
                                 "events": "Lin lifts the key.", "exit": "Lin holds it in his right hand."}
        self.save("intent.en.json", self.en)
        result = self.compile(self.ltx, intent="intent.en.json", **bound)
        self.assertIn("Lin holds it in his right hand.", result["prompt"])
        self.assertNotIn("右手", result["prompt"])
        book = self.load("_continuity.json")
        book["shots"][0]["entry"]["prop.铜钥匙.position"] = "桌面角落"
        self.save("_continuity.json", book)
        with self.assertRaisesRegex(ValueError, "sha256"):
            self.compile(self.ltx, intent="intent.en.json", **bound)
        with self.assertRaisesRegex(ValueError, "CT9"):
            self.compile(self.seedance, unit="第1集", shot="1")

    def test_semantic_diagnostics_stop_write_no_implicit_translation_or_truncation(self):
        self.cli("--output", "out.json", target="ltx.json", code=1)
        self.wan["parameters"]["size"] = "1280*720"
        self.save("wan.json", self.wan)
        data = self.cli("--output", "out.json", target="wan.json", code=1)
        self.assertIn("W01", [f["rule"] for f in data["findings"]])
        self.assertFalse((self.root / "out.json").exists())
        for changed in ({"model": "unknown"}, {"model_version": "9"}, {"parameters": {"mode": "x"}}):
            with self.assertRaises(ValueError):
                self.compile({**self.seedance, **changed})
        self.zh["subject"] = "林舟" * 7600
        self.save("intent.zh.json", self.zh)
        data = self.cli("--include-content")
        self.assertIn("S02", [f["rule"] for f in data["findings"]])
        self.assertIn(self.zh["subject"], data["spec"]["prompt"])
        self.en["beats"][0]["action"] = "林舟拿起钥匙。"
        self.save("intent.en.json", self.en)
        with self.assertRaisesRegex(ValueError, "英文"):
            self.compile(self.ltx, intent="intent.en.json")

    def test_continuity_key_order_does_not_change_text_and_dialogue_is_verbatim(self):
        bound = {"unit": "第1集", "shot": "01"}
        self.zh["beats"][1]["dialogue"] = "等    一下"
        self.save("intent.zh.json", self.zh)
        first = self.compile(self.seedance, **bound)
        book = self.load("_continuity.json")
        for key in ("entry", "events", "exit"):
            section = book["shots"][0][key]
            book["shots"][0][key] = dict(reversed(section.items()))
        self.save("_continuity.json", book)
        second = self.compile(self.seedance, **bound)
        self.assertEqual(first["prompt"], second["prompt"])
        self.assertEqual(first["compiled"], second["compiled"])
        dialogue, = [s for s in first["compiled"]["segments"] if s["source"].endswith(".dialogue")]
        self.assertEqual(first["prompt"][dialogue["start"]:dialogue["end"]].strip(), "等    一下")

    def test_bad_beat_times_reject_overlap_gap_reverse_bool_partial_and_overrun(self):
        for patch_values in ({"start": 1}, {"start": 3}, {"start": 4}, {"start": True},
                             {"end": 4.1}, {"end": 2}, {"end": None}):
            with self.subTest(patch_values):
                doc = self.load("intent.zh.json")
                doc["beats"][1].update(patch_values)
                self.save("bad.json", doc)
                with self.assertRaisesRegex(ValueError, r"beats\[1\]"):
                    self.compile(self.seedance, intent="bad.json")
        del self.zh["beats"][1]["start"]
        self.save("bad.json", self.zh)
        with self.assertRaisesRegex(ValueError, r"beats\[1\]"):
            self.compile(self.seedance, intent="bad.json")

    def test_unsafe_input_and_ambiguous_targets_are_rejected(self):
        for key in ("compiled", "prompt", "prompt_file", "storyboard"):
            with self.assertRaises(ValueError):
                self.compile({**self.seedance, key: "秘密"})
        for target in ({"references": self.refs("scene")}, {"parameters": {"mode": "m2v"}},
                       {"parameters": {"mode": "m2v"}, "references": [{"role": "image", "path": "秘密素材0.bin"}]}):
            with self.assertRaises(ValueError):
                self.compile({**self.seedance, **target})
        self.zh["subject"] = "林舟 @图片2"
        self.save("intent.zh.json", self.zh)
        self.cli(code=1)
        self.zh["subject"] = "林舟 password=秘密"
        self.save("intent.zh.json", self.zh)
        self.cli("--output", "_inputs/秘密.json", code=2)
        self.assertFalse((self.root / "_inputs").exists())
        (self.root / "intent.zh.json").write_text('{"version":1,"version":1}', encoding="utf-8")
        self.cli(code=2)

    def test_publish_no_escape_or_overwrite_on_race(self):
        for name in ("../outside.json", "C:/outside.json", ".git/config.json", "spec.txt", "x:alternate.json"):
            self.cli("--output", name, code=2)
        original_link = os.link

        def competitor(src, dest):
            dest.write_bytes(b"other")
            original_link(src, dest)

        with patch.object(os, "link", side_effect=competitor), self.assertRaises(FileExistsError):
            prompt_compiler._publish(self.root, "nested/out.json", self.seedance)
        self.assertEqual((self.root / "nested/out.json").read_bytes(), b"other")
        self.assertEqual(len(list((self.root / "nested").iterdir())), 1)

    def test_reject_linked_input_and_output_directory(self):
        folder = self.root / "folder"
        folder.mkdir()
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(folder), str(self.root / "alias"))
        else:
            (self.root / "alias").symlink_to(folder, target_is_directory=True)
        self.cli("--output", "alias/out.json", code=2)
        self.assertFalse((folder / "out.json").exists())
        self.save("folder/target.json", self.seedance)
        self.cli(target="alias/target.json", code=2)

    def test_missing_cli_command_exits_two(self):
        result = subprocess.run([sys.executable, "-B", "-S", "-X", "utf8", self.script],
                                capture_output=True, encoding="utf-8", timeout=15, check=False)
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("Traceback", result.stderr)
