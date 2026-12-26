"""验收必须对应同一版任务、审核结论和当前产物。"""
import contextlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts import generation_trace, review_ledger, studio, task_ledger


class ReviewGateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        shutil.copytree(Path(studio.__file__).parents[1] / "examples/demo-v3", self.root, dirs_exist_ok=True)
        spec = {"model": "demo", "model_version": "1", "width": 960, "height": 544, "seed": 42,
                "frames": 48, "fps": 24, "prompt": "测试私有生成文本。"}
        (self.root / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
        self.target = ("--unit", "第1集", "--shot", "A")
        self.clip = "07_分镜/第1集/视频段/A-v1.mp4"
        (self.root / self.clip).parent.mkdir(exist_ok=True)
        (self.root / self.clip).write_bytes(b"first")

    def cli(self, module, command, *args, code=0):
        result = subprocess.run([sys.executable, "-B", "-X", "utf8", module.__file__, command, self.root, *args],
                                check=False, capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(result.returncode, code, result.stderr + result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("测试私有生成文本", result.stdout)
        if "--json" in args:
            self.assertNotIn("审核者私有备注", result.stdout)
            return json.loads(result.stdout)
        return result.stdout

    def submit(self):
        self.cli(task_ledger, "submit", *self.target, "--input-spec", "spec.json")

    def mark(self, verdict):
        self.cli(review_ledger, "mark", "--shot", f"{self.target[1]}/A", "--verdict", verdict,
                 "--attempt", "1", "--note", "审核者私有备注")

    def approved(self):
        self.submit()
        self.cli(task_ledger, "result", *self.target, "--attempt", "1", "--status", "success",
                 "--actual-credits", "6", "--artifact", self.clip)
        self.mark("pass")

    def gate(self, code):
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream):
            actual = review_ledger.cmd_gate(SimpleNamespace(project=self.root, allow_empty=False))
        self.assertEqual(actual, code, stream.getvalue())
        return stream.getvalue()

    def invalidate_during_hash(self, update):
        self.approved()
        read = generation_trace.hash_file
        changed = []

        def change(*args, **kwargs):
            if not changed:
                changed.append(True)
                update()
            return read(*args, **kwargs)

        with patch.object(generation_trace, "hash_file", side_effect=change):
            self.assertIn("变化", self.gate(1))
        self.assertTrue(changed)

    def test_new_attempt_while_checking_does_not_inherit_approval(self):
        self.invalidate_during_hash(self.submit)
        self.gate(1)

    def test_reviewer_changes_verdict_during_verification(self):
        self.invalidate_during_hash(lambda: self.mark("fail"))
        self.gate(1)

    def test_removing_review_during_verification_is_not_approval(self):
        self.invalidate_during_hash(lambda: review_ledger.ledger_path(self.root).unlink())
        self.gate(1)

    def test_changes_after_hash_include_input_spec_and_original_artifact(self):
        self.approved()
        read = generation_trace.hash_file
        for name in ("spec.json", self.clip):
            with self.subTest(name=name):
                path = self.root / name
                old = path.read_bytes()

                def alter(*args, path=path, **kwargs):
                    digest = read(*args, **kwargs)
                    path.write_bytes(b"changed while checking")
                    return digest

                try:
                    with patch.object(generation_trace, "hash_file", side_effect=alter):
                        self.assertIn("G09", self.gate(1))
                finally:
                    path.write_bytes(old)

    def test_revocation_after_child_exit_invalidates_combined_check(self):
        self.approved()
        execute = studio._execute_checks

        def revoke(*args):
            results = execute(*args)
            self.assertTrue(all(row["ok"] for row in results))
            self.mark("fail")
            return results

        with patch.object(studio, "_execute_checks", side_effect=revoke):
            report = studio.run_check(self.root, require_review=True)
        self.assertFalse(report["ok"])
        self.assertEqual(report["summary"]["failed"], 1)
        [failed] = [r for r in report["results"] if not r["ok"]]
        self.assertEqual(failed["findings"][0]["rule"], "R04")
        self.assertNotIn('"ok": true', failed["output"])

    def test_read_only_single_pass_and_no_second_artifact_hash(self):
        self.approved()
        before = {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        with (patch.object(task_ledger, "read_jsonl", wraps=task_ledger.read_jsonl) as read,
              patch.object(generation_trace, "hash_file", wraps=generation_trace.hash_file) as hashed):
            self.gate(0)
        self.assertEqual((read.call_count, hashed.call_count), (1, 1))
        self.assertEqual({p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()},
                         before)

    def test_json_and_studio_review_is_opt_in_and_never_cached(self):
        self.approved()
        first = self.cli(review_ledger, "gate", "--json")
        self.assertEqual((first["ok"], first["expected"], first["reviewed"]), (True, 1, 1))
        opts = ("--require-review", "--incremental", "--json")
        ok = self.cli(studio, "check", *opts)
        self.assertTrue(ok["ok"])
        self.assertEqual(sum(r["name"].startswith("review_ledger") for r in ok["results"]), 1)
        self.mark("fail")
        self.assertTrue(self.cli(studio, "check", "--json")["ok"])
        denied = self.cli(studio, "check", *opts, code=1)
        self.assertGreater(denied["cache"]["hits"], 0)
        self.assertEqual(denied["cache"]["bypassed"], 1)
        [failed] = [r for r in denied["results"] if not r["ok"]]
        self.assertEqual(failed["findings"][0]["rule"], "R02")
        self.mark("pass")
        (self.root / self.clip).write_bytes(b"changed")
        invalid = self.cli(studio, "check", *opts, code=1)
        self.assertIn("G04", [f["rule"] for r in invalid["results"] for f in r["findings"]])

    def test_no_implicit_allow_empty_or_fake_replica_pass(self):
        (self.root / self.clip).unlink()
        empty = self.cli(review_ledger, "gate", "--json", code=1)
        self.assertFalse(empty["ok"])
        self.assertTrue(self.cli(review_ledger, "gate", "--allow-empty", "--json")["ok"])
        review_ledger.ledger_path(self.root).write_text("invalid\n", encoding="utf-8")
        self.assertFalse(self.cli(review_ledger, "gate", "--allow-empty", "--json", code=1)["ok"])
        (self.root / "studio.json").write_text('{"form":"replica"}', encoding="utf-8")
        self.assertTrue(self.cli(studio, "check", "--json")["skipped"])
        self.cli(studio, "check", "--require-review", code=2)

    def test_short_film_manifest_resolves_the_tracked_logical_shot(self):
        (self.root / self.clip).unlink()
        self.target = ("--unit", "本片", "--shot", "A")
        self.clip = "04_分镜/视频段/A.mp4"
        (self.root / self.clip).parent.mkdir(parents=True)
        (self.root / self.clip).write_bytes(b"short")
        (self.root / "studio.json").write_text('{"form":"short"}', encoding="utf-8")
        manifest = (self.root / self.clip).with_name("_manifest.json")
        manifest.write_text(json.dumps({"shots": [{"shot": "A", "status": "定稿", "file": "A.mp4"}]}),
                            encoding="utf-8")
        self.approved()
        self.assertEqual(review_ledger.analyze(self.root)[0], ["本片/A"])
        self.gate(0)
        manifest.write_text(json.dumps({"shots": [{"shot": "A", "status": "定稿", "file": "B.mp4"}]}),
                            encoding="utf-8")
        self.assertIn("G05", self.gate(1))
