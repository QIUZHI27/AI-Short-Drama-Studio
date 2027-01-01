"""指纹、逐镜差异和任务回放。用普通字节代替媒体，不调用生成或解码。"""
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import generation_trace as trace
from scripts import task_ledger


class TraceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = {"model": "demo", "model_version": "2.1", "provider": "local",
                       "prompt": "手指离开纸面。", "negative_prompt": "水印", "seed": 123,
                       "fps": 23.976, "frames": 96, "width": 960, "height": 544,
                       "parameters": {"steps": 16, "control": {"enabled": True}}}
        self.path = self.root / "本镜.json"
        self.output = self.root / "成片.mp4"
        self.output.write_bytes(b"output")

    def save(self, **changes):
        source = {**self.config, **changes}
        self.path.write_text(json.dumps(source, ensure_ascii=False), encoding="utf-8-sig")

    def capture(self):
        return trace.capture(self.root, self.path.name)

    def cli(self, module, *args, code=0):
        cp = subprocess.run([sys.executable, "-B", "-X", "utf8", module.__file__, *args],
                            check=False, capture_output=True, encoding="utf-8", timeout=20)
        self.assertEqual(cp.returncode, code, cp.stdout + cp.stderr)
        self.assertNotIn("Traceback", cp.stderr)
        self.assertNotIn("手指离开纸面", cp.stdout + cp.stderr)
        return cp.stdout

    def submit(self, unit="第1集", shot="01"):
        self.cli(task_ledger, "submit", self.root, "--unit", unit, "--shot", shot,
                 "--input-spec", self.path.name)

    def result(self, attempt=1):
        self.cli(task_ledger, "result", self.root, "--unit", "第1集", "--shot", "01",
                 "--status", "success", "--attempt", str(attempt), "--actual-credits", "3",
                 "--artifact", self.output.name)

    def report(self, code=0):
        return json.loads(self.cli(trace, "verify", self.root, "--json", code=code))

    def test_missing_short_trace_reports_nested_ledger(self):
        for folder in ("02_项目", "03_脚本", "04_分镜"):
            (self.root / folder).mkdir()
        report = trace.verify(self.root, require_trace=True)
        self.assertEqual(report["findings"][0]["rule"], "G07")
        self.assertEqual(report["findings"][0]["file"], "02_项目/_tasks.jsonl")
        self.assertFalse((self.root / "_tasks.jsonl").exists())

    def test_exact_text_and_semantic_json(self):
        self.save()
        first = self.capture()
        trace.validate(first)
        self.assertEqual(len(first["sha256"]), 64)
        self.path.write_text(json.dumps(self.config, sort_keys=True, indent=2), encoding="utf-8")
        self.assertEqual(first, self.capture())
        del self.config["prompt"]
        source = self.root / "稿.txt"
        source.write_bytes("手指离开纸面。".encode("utf-8-sig"))
        self.save(prompt_file=source.name)
        other = self.capture()
        self.assertNotEqual(first["sha256"], other["sha256"])
        self.assertEqual(trace.diff_fields(first, other), [])
        source.write_bytes(b"  First line.\r\nSecond line.  ")
        changed = self.capture()
        self.assertEqual(changed["prompt"], "  First line.\r\nSecond line.  ")
        self.assertEqual(trace.diff_fields(other, changed), ["prompt"])

    def test_selected_shot_only_and_duplicate_rejection(self):
        del self.config["prompt"]
        board = self.root / "分镜.json"
        shots = [{"shot_number": 3, "video_prompt": "向后退。", "prompt_text": "右脚离地。"},
                 {"shot_number": "2", "video_prompt": "推门。"}]

        def write():
            text = json.dumps({"shots": shots}, ensure_ascii=False)
            board.write_bytes(("\x60\x60\x60json\n" + text + "\n\x60\x60\x60").encode("gb18030"))

        write()
        source = {"path": board.name, "shot": "3"}
        self.save(storyboard=source)
        original = self.capture()
        self.assertEqual(original["prompt"], "向后退。")
        shots[0]["shot_number"] = "03"
        shots[1]["video_prompt"] = "抬手。"
        shots.reverse()
        write()
        self.assertEqual(original, self.capture())
        self.save(storyboard={**source, "field": "prompt_text"})
        self.assertEqual(self.capture()["prompt"], "右脚离地。")
        shots.append({"shot_number": " 3 ", "prompt_text": "重复。"})
        write()
        with self.assertRaises(ValueError):
            self.capture()
        board.write_text('{"shots":[{"shot_number":3,"prompt_text":"a","prompt_text":"b"}]}')
        with self.assertRaises(ValueError):
            self.capture()

    def test_ordered_references_workflow_and_specific_drift(self):
        refs = []
        for i, role in enumerate(("first_frame", "last_frame", "audio", "video", "character")):
            filename = f"ref{i}.dat"
            (self.root / filename).write_bytes(bytes([i]))
            refs.append({"role": role, "path": filename, "purpose": f"用途{i}"})
        workflow = self.root / "workflow.json"
        workflow.write_bytes(b"{}")
        self.save(references=refs, workflow_file=workflow.name)
        original = self.capture()
        self.assertEqual([r["role"] for r in original["references"]], [r["role"] for r in refs])
        self.submit()
        refs[:2] = reversed(refs[:2])
        self.save(references=refs, workflow_file=workflow.name)
        workflow.write_bytes(b'{"changed":true}')
        (self.root / refs[3]["path"]).write_bytes(b"changed")
        changed = trace.diff_fields(original, self.capture())
        report = self.report(1)
        msg = report["findings"][0]["msg"]
        for field in ("references[0].role", "references[1].sha256", "references[3].sha256",
                      "workflow_sha256"):
            self.assertIn(field, changed)
            self.assertIn(field, msg)
        self.assertIn("第1集/01", msg)
        self.assertNotIn("references[2]", msg)
        self.assertNotIn("用途", msg)

    def test_snapshot_validation_is_independent_of_files(self):
        self.save()
        old = self.capture()
        self.save(seed=1, parameters={"steps": 21, "control": {"enabled": 1}})
        self.assertEqual(trace.diff_fields(old, self.capture()),
                         ["parameters.control.enabled", "parameters.steps", "seed"])
        self.path.unlink()
        trace.validate(old)
        for delta in ({"sha256": "0" * 64}, {"width": 1280}, {"prompt": "改稿。"},
                      {"spec_path": "../spec.json"}, {"parameters": {"key": float("nan")}}):
            with self.subTest(delta=delta), self.assertRaises(ValueError):
                trace.validate({**old, **delta})

    def test_shared_asset_reused_only_within_one_verification(self):
        asset = self.root / "ref.dat"
        asset.write_bytes(b"before")
        self.save(references=[{"role": "character", "path": asset.name}])
        self.submit(shot="01")
        self.submit(shot="02")
        with patch.object(trace, "sha256_file", wraps=trace.sha256_file) as digest:
            self.assertTrue(trace.verify(self.root)["ok"])
            self.assertEqual(digest.call_count, 1)
            asset.write_bytes(b"after!")
            report = trace.verify(self.root)
            self.assertEqual(report["summary"]["fail"], 2)
            self.assertEqual(digest.call_count, 2)
        with patch.object(trace, "_stamp", side_effect=[(1,), (2,)]), self.assertRaises(ValueError):
            trace.hash_file(self.root, asset.name)

    def test_unknown_keys_credentials_invalid_values_and_json(self):
        for changes in ({"other": True}, {"version": 2}, {"seed": False}, {"model_version": ""},
                        {"fps": 0}, {"frames": 1.5}, {"height": True}, {"width": -1},
                        {"provider": " "}, {"prompt_file": "x"}, {"prompt": "Bearer sample"},
                        {"parameters": {"cfg": [{"api_key": "demo"}]}},
                        {"parameters": {"v": float("inf")}}, {"references": "ref"},
                        {"references": [{"role": "mistake", "path": "x"}]},
                        {"references": [{"role": "scene", "path": "x", "sha256": "untrusted"}]}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.save(**changes)
                self.capture()
        for item in ('"fps":25', '"parameters":{"a":1,"a":2}', '"parameters":{"a":1e999}'):
            self.path.write_text(json.dumps(self.config)[:-1] + "," + item + "}", encoding="utf-8")
            with self.assertRaises(ValueError):
                self.capture()

    def test_streaming_digest_and_confined_paths(self):
        payload = b"sample" * 400000
        self.output.write_bytes(payload)
        with patch.object(Path, "read_bytes", side_effect=AssertionError("不得整文件加载")):
            self.assertEqual(trace.hash_file(self.root, self.output.name), hashlib.sha256(payload).hexdigest())
        for path in ("../x", r"sub\..\x", "/x", "//share/file", "https://example.com/path",
                     "C:foo", r"D:\absolute.txt", "口播.txt:secret", "06_云端AI key/测试.txt",
                     ".env", ".env.local", "api_key_demo.txt", "nul.txt", "sub//name.txt",
                     ".ssh/id_rsa", "token.txt", "files/client.p12"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                trace.relative_path(path)
        with patch.object(Path, "is_symlink", return_value=True), self.assertRaises(ValueError):
            trace.hash_file(self.root, self.output.name)

    def test_common_signed_urls_and_ordinary_job_ids(self):
        trace.check_text("task-0123456789abcdef")
        trace.check_text("mask-0123456789abcdef")
        for name in ("X-Amz-Signature", "x-goog-signature", "sig", "OSSAccessKeyId",
                     "X-Amz-Credential", "auth_key", "token", "access_token", "apiKey"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                trace.check_text(f"素材 https://example.invalid/image?size=1&{name}=sample")

    def test_latest_per_unit_skips_old_attempt_and_counts_legacy(self):
        self.save()
        self.submit()
        self.result()
        self.path = self.root / "新稿.json"
        self.save(seed=None)
        self.submit()
        self.cli(task_ledger, "submit", self.root, "--unit", "旧项目", "--shot", "01")
        (self.root / "本镜.json").unlink()
        self.output.unlink()
        report = self.report()
        self.assertEqual((report["checked"], report["skipped"]), (1, 1))
        self.assertEqual([f["rule"] for f in report["findings"]], ["G06"])
        self.submit(unit="第2集")
        self.path.unlink()
        report = self.report(1)
        self.assertEqual(report["checked"], 2)
        self.assertEqual(report["summary"]["fail"], 2)

    def test_bad_history_failed_manifest_and_changed_artifact(self):
        self.save()
        self.submit()
        self.result()
        self.assertTrue(self.report()["ok"])
        (self.root / "_manifest.json").write_text(json.dumps({"shots": [{
            "shot": "01", "file": self.output.name, "status": "定稿", "prompt_sha256": "0" * 12
        }]}), encoding="utf-8")
        self.output.write_bytes(b"replacement")
        self.save(prompt="改用另一条私密文案。")
        report = self.report(1)
        self.assertEqual({f["rule"] for f in report["findings"]}, {"G03", "G04", "G05"})
        self.assertNotIn("私密文案", json.dumps(report, ensure_ascii=False))
        ledger = self.root / "_tasks.jsonl"
        ledger.write_text(ledger.read_text(encoding="utf-8").replace("纸面", "水面"), encoding="utf-8")
        self.assertEqual(self.report(1)["findings"][0]["rule"], "G01")

    def test_usage_and_empty_ledger(self):
        self.cli(trace, code=2)
        self.cli(trace, "verify", self.root / "missing", "--json", code=2)
        self.assertEqual(self.report()["checked"], 0)
        self.assertEqual(list(self.root.iterdir()), [self.output])

    def test_strict_mode_requires_each_latest_submission(self):
        args = ("verify", self.root, "--require-trace", "--json")
        empty = json.loads(self.cli(trace, *args, code=1))
        self.assertEqual(empty["findings"][0]["rule"], "G07")
        self.save()
        self.submit()
        self.assertTrue(json.loads(self.cli(trace, *args))["ok"])
        self.cli(task_ledger, "submit", self.root, "--unit", "第2集", "--shot", "缺记录")
        report = json.loads(self.cli(trace, *args, code=1))
        self.assertEqual((report["checked"], report["skipped"]), (1, 1))
        self.assertIn("第2集/缺记录", report["findings"][0]["msg"])
