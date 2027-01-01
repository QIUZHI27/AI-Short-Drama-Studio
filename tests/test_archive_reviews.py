"""整项目封存与恢复不破坏双轨审片。临时片段仅作路径、指纹和回执测试。"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import unquote, urlsplit

from scripts import commerce, dual_review, generation_trace, review_ledger, studio, task_ledger

if __package__:
    from .test_commerce_script import make_fixture
    from .test_studio_ui import Page
else:
    from test_commerce_script import make_fixture
    from test_studio_ui import Page


class ArchiveReviews(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "测试 & 审核 #1"

    def cli(self, module, *args):
        result = subprocess.run([sys.executable, "-B", "-X", "utf8", module.__file__, *args],
                                capture_output=True, encoding="utf-8", timeout=25)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout) if "--json" in args else result.stdout

    def archive(self, *scope):
        report = self.cli(studio, "archive", self.root, *scope, "--apply", "--json")
        self.assertTrue(report["ok"] and report["applied"], report)
        self.assertTrue(report["id"])
        return report["id"]

    def make_shots(self, drama=False):
        self.shots = self.root / ("07_分镜/第1集" if drama else "04_分镜")
        self.page = self.shots / "审核" / dual_review.OUT_NAME
        self.clip = self.shots / "视频段/段01_v002.mp4"
        self.movie = self.shots / "成片/候选.mp4"
        self.clip.write_bytes(b"adopted take")
        self.movie.write_bytes(b"assembled")
        self.whole = self.movie if drama else self.root / "05_最终成片/整片 #1 50%.mp4"
        self.whole.write_bytes(self.movie.read_bytes())
        adopted = {"path": self.clip.relative_to(self.root).as_posix(), "version": 2,
                   "sha256": dual_review.ledger_check.sha256_file(self.clip)}
        shot = {"shot_number": "01", "gate": {"decision": "approved"}, "adopted": adopted,
                "versions": [dict(adopted, visual_review="approve")]}
        ledger = {"kind": "episode_ledger", "episodes": [{"episode": 1, "shots": [shot]}]}
        self.ledger = self.shots / "_ledger.json"
        self.ledger.write_text(json.dumps(ledger), encoding="utf-8")
        self.cli(dual_review, self.shots, "--title", "封存前")

    def check_review(self):
        data = dual_review.collect(self.shots)
        self.assertTrue(data["ready"], data["gaps"])
        self.assertEqual(data["whole"], [self.whole])
        self.assertEqual(data["segments"], [self.clip])
        self.assertEqual(dual_review._clip(self.clip, data["ledger_map"])[1], "approved")

        def linked(href):
            url = urlsplit(href)
            self.assertFalse(url.scheme or url.netloc or url.query or url.fragment)
            return (self.page.parent / unquote(url.path)).resolve(strict=True)

        html = Page(self.page.read_text(encoding="utf-8"))
        player, = html.select("video")
        self.assertEqual(linked(player["src"]), self.whole)
        clips = html.select("a", **{"class": "clip"})
        self.assertEqual([linked(a["href"]) for a in clips], [self.whole, self.clip])
        self.assertEqual(clips[1]["data-state"], "approved")

    def round_trip(self, records, verify):
        protected = {p: p.read_bytes() for p in [*records, self.ledger, self.clip, self.whole, self.movie]}

        def intact():
            self.check_review()
            verify()
            for path, original in protected.items():
                self.assertEqual(path.read_bytes(), original, str(path))

        intact()
        batch = self.archive("--project")
        intact()
        self.cli(dual_review, self.shots, "--title", "封存后复核")
        self.assertIn("封存后复核", self.page.read_text(encoding="utf-8"))
        intact()
        self.assertEqual(self.archive("--restore", batch), batch)
        intact()

    def test_ordinary_short_and_drama_preserve_current_attempt(self):
        for form, unit, folder in (("short", "本片", "02_项目"), ("drama", "第1集", "02_项目文档")):
            with self.subTest(form=form):
                self.root = self.root.parent / ("审核 #1 & " + form)
                self.cli(studio, "init", self.root, "--form", form)
                self.make_shots(form == "drama")
                spec = {"model": "demo", "model_version": "1", "width": 960, "height": 544,
                        "seed": 42, "frames": 48, "fps": 24, "prompt": "仅临时目录测试。"}
                (self.root / folder / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
                args = ("--unit", unit, "--shot", "01")
                self.cli(task_ledger, "submit", self.root, *args, "--input-spec", folder + "/spec.json")
                self.cli(task_ledger, "result", self.root, *args, "--attempt", "1", "--status", "success",
                         "--actual-credits", "0", "--artifact", self.clip.relative_to(self.root).as_posix())
                self.cli(review_ledger, "mark", self.root, "--shot", unit + "/01",
                         "--verdict", "pass", "--attempt", "1")

                self.cli(review_ledger, "mark", self.root, "--shot", unit + "/整片",
                         "--verdict", "pass", "--file", self.whole.relative_to(self.root).as_posix())

                def verify():
                    gate = review_ledger.gate(self.root)
                    self.assertTrue(gate["ok"], gate)
                    self.assertEqual((gate["expected"], gate["reviewed"]), (2, 2))

                self.round_trip([task_ledger.ledger_path(self.root), review_ledger.ledger_path(self.root)], verify)

    def test_shop_preserves_approvals_and_release_signature(self):
        make_fixture(self.root)
        for old, new in (("studio.json", "02_项目/studio.json"), ("05_发布", "06_发布"),
                         ("06_云端AI key", "07_云端AI key")):
            (self.root / old).rename(self.root / new)
        (self.root / "05_最终成片").mkdir()
        self.make_shots()
        plan = self.root / "02_项目/commerce/plan.json"
        data = json.loads(plan.read_text(encoding="utf-8"))
        data["disclosure"] = {"ad": "mark", "ai": "not_applicable", "basis": "离线测试样例"}
        plan.write_text(json.dumps(data), encoding="utf-8")
        artifact = self.movie.relative_to(self.root).as_posix()

        def receipt(project, _data, *, quick):
            return {"artifact": artifact, "artifact_sha256": generation_trace.hash_file(project, artifact),
                    "review": self.page.relative_to(project).as_posix(), "receipt_sha256": "3" * 64}

        def verify():
            status = commerce.check(self.root, "release", quick=True)
            self.assertTrue(status["ok"], status)
            self.assertFalse(status["publication_authorized"])
            self.assertEqual(status["release_sha256"], packaged["release_sha256"])

        # 仅替换实片测量。审批、打包、路径指纹及后续校验均执行生产代码。
        with patch("scripts.commerce_media.verify", side_effect=receipt):
            for scope in ("product", "segments", "whole", "disclosure"):
                token = commerce.check(self.root, "release")["scopes"][scope]
                commerce.review(self.root, scope, "approve", "单测", "临时样例", token, apply=True)
            packaged = commerce.package(self.root, apply=True)
            self.assertTrue(packaged["ok"], packaged)
            self.round_trip([self.root / commerce.LOG, self.root / "06_发布/release.json"], verify)
