"""本地盲评仅用普通字节做文件核对。无生成、转码或正式审片。"""
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from scripts import blind_review as blind
from scripts import generation_trace, manifest


class BlindReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.base = self.root / "_eval/blind"
        self.private = self.base / "private"
        self.ledger = self.root / "_tasks.jsonl"
        self.unit = "秘密剧集"
        self.spec = {"model": "model_x", "model_version": "v1", "provider": "studio",
                     "seed": 7, "frames": 96, "fps": 24, "width": 960, "height": 544}
        self.old = self.attempt("开场", 1)
        self.new = self.attempt("开场", 2)

    def attempt(self, shot, number, **changes):
        spec = dict(self.spec, prompt=f"私密正文{shot}第{number}次")
        spec.update(changes)
        path = self.root / "规格.json"
        path.write_text(json.dumps(spec), encoding="utf-8")
        snapshot = generation_trace.capture(self.root, path.name)
        output = self.root / f"原始素材_{shot}_{number}.mp4"
        output.write_bytes(f"{shot}-{number}".encode())
        receipt = {"unit": self.unit, "shot": shot, "attempt": number}
        events = [
            dict(receipt, event="submit", model=spec["model"], trace=snapshot,
                 prompt_sha256=manifest.prompt_hash(spec["prompt"])),
            dict(receipt, event="result", actual_credits=3, input_sha256=snapshot["sha256"],
                 status="success", artifact=output.name,
                 artifact_sha256=generation_trace.hash_file(self.root, output.name)),
        ]
        with self.ledger.open("a", encoding="utf-8") as f:
            for event in events:
                f.write(json.dumps(event) + "\n")
        return output

    def prepare(self, shot="开场", attempts=(1, 2)):
        return blind.prepare(self.root, self.unit, shot, attempts)

    def mapping(self, pair):
        return json.loads((self.private / f"{pair}.json").read_bytes())

    def cli(self, *args, code=0):
        cp = subprocess.run([sys.executable, "-B", "-X", "utf8", blind.__file__, *args],
                            capture_output=True, check=False, encoding="utf-8", timeout=20)
        self.assertEqual(cp.returncode, code, cp.stdout + cp.stderr)
        self.assertNotIn("Traceback", cp.stderr)
        self.assertNotIn(str(self.root), cp.stdout + cp.stderr)
        self.assertNotIn("私密正文", cp.stdout + cp.stderr)
        return json.loads(cp.stdout) if "--json" in args else cp.stdout

    def test_public_subset_anonymous_only_selected_and_idempotent(self):
        self.attempt("开场", 3)
        ledger = self.ledger.read_bytes()
        item = self.cli("prepare", self.root, "--unit", self.unit, "--shot", "开场",
                        "--attempts", "1", "2", "--json")
        page = self.root / item["page"]
        html = page.read_text(encoding="utf-8")
        files = list(page.parent.glob("*.mp4"))
        self.assertEqual(len(list(page.parent.iterdir())), 3)
        self.assertEqual(html.count("<video "), 2)
        self.assertEqual({file.read_bytes() for file in files}, {self.old.read_bytes(), self.new.read_bytes()})
        self.assertEqual(len({p.stat().st_mtime_ns for p in files}), 1)
        for f in files:
            self.assertRegex(f.name, r"^[\da-f]{32}\.mp4$")
            self.assertIn(f.name, html)
        for forbidden in ("秘密剧集", "开场", "私密正文", "原始素材", "model_x", "private", str(self.root)):
            self.assertNotIn(forbidden, html + json.dumps(item, ensure_ascii=False))
        same = self.prepare(attempts=(2, 1))
        self.assertEqual(item["pair"], same["pair"])
        self.assertTrue(same["reused"])
        report = self.cli("report", self.root, "--json")
        self.assertEqual(report["summary"], {"total": 1, "pending": 1, "voted": 0, "invalid": 0})
        self.assertEqual(report["pairs"], [{"pair": item["pair"], "status": "pending"}])
        self.assertEqual(report["by_model"], [])
        self.assertEqual(self.ledger.read_bytes(), ledger)

    def test_balanced_sides_groups_denominators_and_no_formal_vote(self):
        orientations = []
        for shot, choice, variation in (("开场", "newer", {}), ("对望", "tie", {}),
                                        ("转身", "both_bad", {"seed": None}),
                                        ("回头", "older", {"provider": "other"}),
                                        ("离场", "newer", {"model_version": "v2"})):
            if shot != "开场":
                self.attempt(shot, 1)
                self.attempt(shot, 2, **variation)
            item = self.prepare(shot)
            pair = item["pair"]
            page = self.root / item["page"]
            names = re.findall('src="([a-f0-9]+.mp4)"', page.read_text(encoding="utf-8"))
            newer_a = (page.parent / names[0]).read_bytes().decode().endswith("-2")
            self.assertEqual(self.mapping(pair)["newer_a"], newer_a)
            orientations.append(newer_a)
            if choice in ("older", "newer"):
                choice = "A" if newer_a == (choice == "newer") else "B"
            blind.vote(self.root, pair, choice)
        self.assertEqual(sum(orientations[:4]), 2)
        report = blind.report(self.root)
        self.assertTrue(report["ok"])
        self.assertEqual(report["summary"]["voted"], 5)
        self.assertEqual(report["groups"]["prompt_only"],
                         {"newer": 1, "older": 0, "tie": 1, "both_bad": 0, "decisive": 1, "newer_win_rate": 1})
        self.assertEqual(report["groups"]["mixed"],
                         {"newer": 1, "older": 1, "tie": 0, "both_bad": 1, "decisive": 2, "newer_win_rate": 0.5})
        v2 = next(r for r in report["by_model"] if r["model_version"] == "v2")
        self.assertEqual(v2["wins"], 1)
        self.assertEqual(v2["group"], "mixed")
        self.assertEqual(v2["cross_version"]["win_rate"], 1)
        self.assertIsNone(v2["within_version"]["newer_win_rate"])
        same = next(r for r in report["by_model"] if r["group"] == "prompt_only")
        self.assertEqual(same["within_version"], report["groups"]["prompt_only"])
        self.assertIsNone(same["cross_version"]["win_rate"])
        self.assertEqual(sum(m["tie"] for m in report["by_model"]), 2)
        self.assertFalse((self.root / "_review_ledger.jsonl").exists())

    def test_template_updates_do_not_invalidate_past_pages(self):
        item = self.prepare()
        pair = item["pair"]
        mapping = self.mapping(pair)
        page = (self.root / item["page"]).read_bytes()
        self.assertEqual(mapping["template_sha256"], hashlib.sha256(blind.PAGE.encode()).hexdigest())
        self.assertEqual(mapping["page_sha256"], hashlib.sha256(page).hexdigest())
        with patch.object(blind, "PAGE", "updated template"):
            self.assertEqual(self.prepare()["pair"], pair)
            blind.vote(self.root, pair, "A")
            self.assertTrue(blind.report(self.root)["ok"])
        self.assertEqual(blind.report(self.root)["summary"]["voted"], 1)

    def test_short_project_uses_nested_eval_and_reuses_legacy_pairs(self):
        for name in ("02_项目", "03_脚本", "04_分镜", "05_最终成片"):
            (self.root / name).mkdir()
        self.assertEqual(blind.report(self.root)["summary"]["total"], 0)
        self.assertFalse((self.root / "02_项目/_eval").exists())
        item = self.prepare()
        pair = item["pair"]
        self.assertEqual(item["page"], f"02_项目/_eval/blind/public/{pair}/index.html")
        self.assertTrue((self.root / item["page"]).is_file())
        self.assertFalse((self.root / "_eval").exists())
        self.assertEqual(self.prepare(), {**item, "reused": True})
        (self.root / "02_项目/_eval").rename(self.root / "_eval")
        legacy = self.prepare()
        self.assertEqual(legacy["page"], f"_eval/blind/public/{pair}/index.html")
        self.assertTrue(legacy["reused"])
        blind.vote(self.root, pair, "A")
        self.assertEqual(blind.report(self.root)["summary"]["voted"], 1)
        self.assertFalse((self.root / "02_项目/_eval").exists())

    def test_publish_failures_leave_no_public_orphans(self):
        for target in ("save", "rename"):
            fail = (patch.object(blind, "_save", side_effect=OSError("disk full")) if target == "save"
                    else patch.object(Path, "rename", side_effect=OSError("rename failed")))
            with self.subTest(target=target), fail, self.assertRaises(OSError):
                self.prepare()
            self.assertEqual(list((self.base / "public").iterdir()), [])
            self.assertEqual(list(self.private.glob("*.json")), [])
            self.assertTrue(self.old.exists() and self.new.exists())

    def test_vote_is_exclusive_and_alias_optional(self):
        pair = self.prepare()["pair"]

        def cast(choice):
            try:
                blind.vote(self.root, pair, choice, "评委01")
            except blind.Refused:
                return None
            return choice

        with ThreadPoolExecutor(max_workers=2) as pool:
            votes = list(pool.map(cast, ("A", "B")))
        self.assertEqual(votes.count(None), 1)
        ballot = self.private / f"{pair}.vote.json"
        before = ballot.read_bytes()
        self.cli("vote", self.root, "--pair", pair, "--choice", "tie", "--json", code=3)
        self.assertEqual(before, ballot.read_bytes())
        with self.assertRaises(blind.Refused):
            self.prepare()
        self.assertEqual(blind.report(self.root)["pairs"][0]["reviewer"], "评委01")

    def test_stale_original_and_renamed_or_changed_copies(self):
        item = self.prepare()
        pair = item["pair"]
        page = self.root / item["page"]
        for f in (self.new, page, next(page.parent.glob("*.mp4"))):
            with self.subTest(file=f.name):
                before = f.read_bytes()
                f.write_bytes(b"changed")
                with self.assertRaises(blind.Refused):
                    blind.vote(self.root, pair, "B")
                self.assertFalse(blind.report(self.root)["ok"])
                self.assertFalse((self.private / f"{pair}.vote.json").exists())
                f.write_bytes(before)
        self.cli("vote", self.root, "--pair", pair, "--choice", "tie", "--json")
        self.old.unlink()
        report = self.cli("report", self.root, "--json", code=1)
        self.assertEqual(report["summary"]["voted"], 0)
        self.assertEqual(report["by_model"], [])

    def test_changed_receipt_mapping_or_ballot_invalidates_score(self):
        item = self.prepare()
        pair = item["pair"]
        blind.vote(self.root, pair, "both_bad")
        self.assertIsNone(blind.report(self.root)["groups"]["prompt_only"]["newer_win_rate"])
        for path, key, value in ((self.private / f"{pair}.json", "newer_a", not self.mapping(pair)["newer_a"]),
                                 (self.private / f"{pair}.vote.json", "choice", "A")):
            original = path.read_bytes()
            event = json.loads(original)
            event[key] = value
            path.write_text(json.dumps(event), encoding="utf-8")
            report = blind.report(self.root)
            self.assertFalse(report["ok"])
            self.assertEqual(report["summary"]["voted"], 0)
            path.write_bytes(original)
        self.ledger.write_bytes(self.ledger.read_bytes().replace(b'"actual_credits": 3', b'"actual_credits": 4'))
        self.assertFalse(blind.report(self.root)["ok"])

    def test_no_bad_pairs_or_credential_alias(self):
        self.cli(code=2)
        empty = self.cli("report", self.root, "--json")
        self.assertEqual(empty["summary"]["total"], 0)
        self.assertFalse(self.base.exists())
        for attempts in ((1, 1), (1, 7)):
            with self.assertRaises(blind.Refused):
                self.prepare(attempts=attempts)
        with patch.object(Path, "is_symlink", return_value=True), self.assertRaises(blind.Refused):
            self.prepare()
        self.assertFalse(self.base.exists())
        pair = self.prepare()["pair"]
        for code in ("../bad", "0" * 32):
            with self.assertRaises(blind.Refused):
                blind.vote(self.root, code, "A")
        with self.assertRaises(ValueError):
            blind.vote(self.root, pair, "A", "sk-" + "z" * 20)
        self.assertEqual(blind.report(self.root)["summary"]["pending"], 1)


if __name__ == "__main__":
    unittest.main()
