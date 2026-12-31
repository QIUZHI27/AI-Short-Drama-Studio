"""活动和复盘只核文件、数据与账本。模拟发布检查和产物字节，不涉及媒体处理。"""
import csv
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from scripts import commerce_campaign as c
from scripts import commerce_script as script
from scripts import generation_trace as trace
from scripts.commerce import check as real_check

if __package__:
    from .test_commerce_script import NOW, make_fixture
else:
    from test_commerce_script import NOW, make_fixture


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


class CampaignTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.a = make_fixture(self.root / "A")
        self.b = self.root / "B"
        self.cfg = self.root / c.CAMPAIGN
        self.csv = self.root / "performance.csv"
        self.a_release = self.package(self.a)
        checker = patch("scripts.commerce.check", return_value=dict(
            self.a_release, ok=True, state="ready", estimated_credits=0))
        self.check = checker.start()
        self.addCleanup(checker.stop)
        self.plan = c.init_campaign(self.root)["campaign"]
        self.plan.update(campaign_id="C1", budget_credits=0,
                         variants=[{"variant_id": "B", "value": "蓝色款，看这里"}])

    def package(self, project, **overrides):
        data = script.validate(project, NOW)
        artifact = "04_分镜/成片/final.mp4"
        (project / artifact).write_bytes(("test-" + project.name).encode())
        release = {key: data["product"].get(key, "") for key in c.IDENTITY}
        approvals = dict.fromkeys(("product", "segments", "whole", "disclosure"), "d" * 64)
        release.update(schema_version=1, offer_id="", packaged_at="2025-01-01T00:00:00Z",
                       window_start="2025-01-01T00:00:00Z", window_end="2025-02-01T00:00:00Z",
                       artifact=artifact, artifact_sha256=trace.hash_file(project, artifact),
                       script_sha256=trace.hash_file(project, c.SCRIPT),
                       board_sha256=trace.hash_file(project, c.BOARD),
                       product_sha256=trace.hash_file(project, c.META + "product.json"),
                       plan_sha256=trace.hash_file(project, c.META + "plan.json"),
                       control_sha256="b" * 64, offer_sha256="", render_sha256="c" * 64,
                       approvals=approvals, review_sha256=c._digest(approvals), packaging=data["packaging"],
                       hook=data["rows"][0]["spoken"], hook_subtitle=data["rows"][0]["subtitle"])
        release.update(overrides)
        release["release_sha256"] = c._digest(release)
        # 旧版 A 与新版变体的发布目录不同。
        write(project / ("05_发布" if project == self.a else "06_发布") / "release.json", release)
        return release

    def approve(self):
        write(self.cfg, self.plan)
        preview = c.variants(self.root)
        self.assertFalse(preview["ok"])
        self.assertFalse(self.b.exists())
        self.plan["authorized_sha256"] = preview["plan_sha256"]
        write(self.cfg, self.plan)

    def setup_posts(self):
        self.approve()
        c.variants(self.root, apply=True)
        self.b_release = self.package(self.b)
        self.plan["posts"] = [
            {"variant_id": key, "post_id": "post-" + key, "release_sha256": r["release_sha256"],
             "artifact_sha256": r["artifact_sha256"], "published_at": "2025-01-02T00:00:00Z"}
            for key, r in [("A", self.a_release), ("B", self.b_release)]]
        write(self.cfg, self.plan)

    def row(self, key="A", **changes):
        row = dict.fromkeys(c.CSV_FIELDS, "")
        post = self.plan["posts"][0 if key == "A" else 1]
        row.update(campaign_id="C1", variant_id=key, post_id=post["post_id"],
                   artifact_sha256=post["artifact_sha256"], platform="抖音", market="CN", sku_id="BLUE-500",
                   traffic_type="paid", currency="CNY", window_start="2025-01-02T00:00:00Z",
                   window_end="2025-01-03T00:00:00Z", observed_at="2025-01-04T00:00:00Z",
                   views="1000", product_clicks="20", product_impressions="100", paid_orders="5",
                   click_users="10", paid_buyers="4", refund_orders="1", paid_gmv="100.01",
                   refund_amount="20.02", ad_spend="10", attribution="click-24h",
                   retention_definition="3s", early_retention="0.4", completion_rate="0.2")
        return {**row, **changes}

    def report(self, *rows):
        with self.csv.open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.DictWriter(stream, c.CSV_FIELDS)
            writer.writeheader()
            writer.writerows(rows)
        return c.report(self.root, self.csv.name)

    def test_init_no_clobber(self):
        self.assertFalse(self.cfg.exists())
        self.assertTrue(c.init_campaign(self.root, apply=True)["applied"])
        with self.assertRaises(ValueError):
            c.init_campaign(self.root, apply=True)

    def test_no_approval_or_insufficient_group_budget_never_copies(self):
        self.check.return_value["estimated_credits"] = 12
        self.plan["budget_credits"] = 23
        self.approve()
        data = c.variants(self.root, apply=True)
        self.assertFalse(data["ok"])
        self.assertEqual(data["estimated_credits"], 24)
        self.assertEqual(set(data["versions"]), {"A", "B"})
        self.plan["budget_credits"] = 24
        write(self.cfg, self.plan)
        self.assertFalse(c.variants(self.root, apply=True)["ok"])  # 旧授权失效
        self.check.return_value.update(ok=False, state="stale")
        self.assertEqual(c.variants(self.root, apply=True)["state"], "stale")
        self.assertFalse(self.b.exists())

    def test_independent_project_only_changes_hook_and_never_imports_secrets_or_approvals(self):
        for name in ("06_云端AI key/private.txt", "_tasks.jsonl", "_review_ledger.jsonl",
                     "01_资产/unused.txt", c.META + "approvals.jsonl", "05_发布/comments.md"):
            (self.a / name).write_text("unrelated", encoding="utf-8")
        before = (self.a / c.SCRIPT).read_bytes()
        self.approve()
        result = c.variants(self.root, apply=True)
        self.assertEqual(result["created"], ["B"])
        self.assertEqual((self.a / c.SCRIPT).read_bytes(), before)
        self.assertEqual(script.validate(self.b, NOW)["rows"][0]["subtitle"], "蓝色款，看这里")
        self.assertEqual({d.name for d in self.b.iterdir() if d.is_dir()}, set(c.studio.SHORT_TOP_DIRS))
        self.assertEqual({f.relative_to(self.b).as_posix() for f in self.b.rglob("*") if f.is_file()},
                         {"02_项目/studio.json", c.SCRIPT, c.BOARD, c.META + "variant.json",
                          c.META + "product.json", c.META + "plan.json", "01_资产/front.png", "01_资产/spec.txt"})
        (self.b / "01_资产/front.png").write_bytes(b"changed")
        self.assertEqual(c.variants(self.root, apply=True)["reused"], ["B"])
        self.assertEqual((self.b / "01_资产/front.png").read_bytes(), b"changed")
        self.assertNotEqual((self.a / "01_资产/front.png").read_bytes(), b"changed")

    def test_bad_single_axis_bad_paths_and_existing_folder_fail(self):
        item = self.plan["variants"][0]
        for changes in ({"sku_id": "X"}, {"variant_id": "../C"}, {"variant_id": "A"},
                        {"variant_id": "CON"}, {"value": "先看蓝色杯身"}, {"value": "未经确认"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                write(self.cfg, dict(self.plan, variants=[dict(item, **changes)]))
                c.variants(self.root)
        write(self.cfg, dict(self.plan, variants=[item, item]))
        with self.assertRaises(ValueError):
            c.variants(self.root)
        self.approve()
        self.b.mkdir()
        with self.assertRaises(ValueError):
            c.variants(self.root, apply=True)
        self.assertEqual(list(self.b.iterdir()), [])

    def test_linked_input_refused(self):
        source = self.a / "01_资产/front.png"
        try:
            os.link(source, self.root / "outside.png")
        except OSError:
            self.skipTest("文件系统不支持硬链接")
        write(self.cfg, self.plan)
        with self.assertRaises(ValueError):
            c.variants(self.root)

    def test_withdrawn_approval_before_publish_rolls_back_staged_drafts(self):
        self.approve()
        self.check.side_effect = [self.check.return_value, {"ok": False, "state": "stale"}]
        with self.assertRaisesRegex(ValueError, "暂存"):
            c.variants(self.root, apply=True)
        self.assertFalse(self.b.exists())
        self.assertFalse((self.root / c.LOCKED).exists())
        self.assertFalse(any(d.is_dir() and d.name.startswith(".campaign-") for d in self.root.iterdir()))

    def test_resume_interrupted_group_never_replaces_b(self):
        self.plan["variants"].append({"variant_id": "C", "value": "蓝色杯子"})
        self.approve()
        rename = Path.rename

        def interrupted(source, target):
            if target.name == "C":
                raise OSError("中断")
            return rename(source, target)

        with patch.object(Path, "rename", interrupted), self.assertRaises(ValueError):
            c.variants(self.root, apply=True)
        self.assertTrue(self.b.is_dir())
        original = (self.b / c.SCRIPT).stat().st_mtime_ns
        resumed = c.variants(self.root, apply=True)
        self.assertEqual(resumed["created"], ["C"])
        self.assertEqual(resumed["reused"], ["B"])
        self.assertEqual((self.b / c.SCRIPT).stat().st_mtime_ns, original)

    def test_cover_and_comment(self):
        for variable, key in (("cover", "cover"), ("cta", "comment")):
            self.plan["variable"] = variable
            write(self.cfg, self.plan)
            version = c.variants(self.root)["versions"]["B"]
            self.assertEqual(version["packaging"][key], "蓝色款，看这里")
            self.assertFalse(version["recording_required"])
        self.approve()
        c.variants(self.root, apply=True)
        self.assertEqual(script.validate(self.b, NOW)["packaging"]["comment"], "蓝色款，看这里")

    def test_spoken_hook_forces_new_audio_reference(self):
        path = self.a / c.SCRIPT
        path.write_text(path.read_text(encoding="utf-8").replace("| | 先看蓝色杯身 |",
                        "| 先看蓝色杯身 | 先看蓝色杯身 |"), encoding="utf-8")
        product = c._load(self.a, c.META + "product.json")
        (self.a / "01_资产/narration.wav").write_bytes(b"test-audio")
        product["assets"].append(dict(product["assets"][0], asset_id="narration", role="audio",
                                      path="01_资产/narration.wav",
                                      sha256=trace.hash_file(self.a, "01_资产/narration.wav")))
        write(self.a / c.META / "product.json", product)
        write(self.a / c.META / "plan.json", dict(c._load(self.a, c.META + "plan.json"),
                                                  audio_master="narration", audio_script_sha256="2" * 64))
        release = self.package(self.a)
        self.check.return_value.update(release)
        self.plan.update(base_release_sha256=release["release_sha256"])
        self.approve()
        self.assertTrue(c.variants(self.root, apply=True)["versions"]["B"]["recording_required"])
        self.assertIsNone(script.validate(self.b, NOW)["plan"]["audio_master"])
        self.assertNotIn("audio_script_sha256", script.validate(self.b, NOW)["plan"])

    def test_borrows_paid_generated_excerpt_no_duplicate_submission_or_history(self):
        spec = c.META + "task.json"
        write(self.a / spec, {"model": "seedance-2.5", "model_version": "2.5", "provider": "jimeng",
                              "frames": 120, "fps": 24, "width": 720, "height": 1280, "seed": 3, "prompt": "蓝色杯身。"})
        rel = "04_分镜/视频段/generated.mp4"
        (self.a / rel).write_bytes(b"test-generated-only")
        plan = c._load(self.a, c.META + "plan.json")
        plan["bindings"][0].pop("asset_id")
        plan["bindings"][0].update(source="generated", job_id="job1", start_frame=0, end_frame=72)
        plan["generation_jobs"] = [{"job_id": "job1", "shot_number": "01", "input_spec": spec,
                                    "model": "seedance-2.5", "duration": 5, "res": "720p", "external": True}]
        plan["budget_credits"] = 140
        plan["media_reports"] = {"final": "f" * 64}
        write(self.a / c.META / "plan.json", plan)
        data = script.validate(self.a, NOW)
        jobs = c.commerce_jobs.prepare(self.a, data)
        job = dict(jobs[0], action="reuse")
        origin = {"role": "generated", "path": rel, "sha256": trace.hash_file(self.a, rel)}
        release = self.package(self.a)
        self.check.return_value.update(release, estimated_credits=130, cost={"jobs": [job], "spent": 130},
                                       edit={"sources": {"generated-job1": origin}})
        self.plan.update(base_release_sha256=release["release_sha256"], budget_credits=130)
        self.approve()
        created = c.variants(self.root, apply=True)
        self.assertEqual(created["estimated_credits"], 130)
        self.assertEqual(created["additional_credits"], 0)
        self.assertEqual((self.b / rel).read_bytes(), (self.a / rel).read_bytes())
        self.assertFalse((self.b / "_tasks.jsonl").exists())
        self.assertFalse((self.b / "02_项目/_tasks.jsonl").exists())
        data = script.validate(self.b, NOW)
        self.assertNotIn("media_reports", data["plan"])
        tasks = c.commerce_jobs.prepare(self.b, data)
        status = c.commerce_jobs.budget(self.b, tasks, 0)
        self.assertEqual(status["remaining_cost"], 0)
        c.commerce_jobs.bind_outputs(self.b, data, status)
        self.assertEqual(data["assets"]["generated-job1"]["sha256"], origin["sha256"])
        (self.b / rel).write_bytes(b"changed")
        with self.assertRaises(ValueError):
            updated = c.commerce_jobs.budget(self.b, tasks, 0)
            c.commerce_jobs.bind_outputs(self.b, data, updated)

    def test_history_latest_snapshot_metrics_and_read_only(self):
        self.setup_posts()
        archive = self.a / "05_发布/history"
        archive.mkdir()
        (self.a / "05_发布/release.json").rename(archive / (self.a_release["release_sha256"] + ".json"))
        old = self.row(observed_at="2025-01-03T00:00:00Z", views="333")
        result = self.report(self.row(), self.row(), old, self.row("B", product_clicks="30"))
        self.assertEqual(result, c.report(self.root, self.csv))
        if os.name == "nt":
            # Windows CI 的 TEMP 可能包含 RUNNER~1，CLI 传入的活动根则已展开为长名称。
            import ctypes
            buf = ctypes.create_unicode_buffer(32768)
            size = ctypes.windll.kernel32.GetShortPathNameW(str(self.root), buf, len(buf))
            self.assertTrue(0 < size < len(buf))
            self.assertEqual(result, c.report(self.root.resolve(), Path(buf.value) / self.csv.name))
        self.assertEqual(result["snapshots"], 2)
        self.assertEqual(result["superseded"], 2)
        self.assertEqual(result["quality"]["A"]["summary"]["tracked"], 0)
        pair = result["groups"][0]
        metrics = pair["samples"][0]["metrics"]
        self.assertEqual(metrics["ctr"], 0.2)
        self.assertEqual(metrics["buyer_rate"], 0.4)
        self.assertEqual(metrics["refund_rate"], 0.2)
        self.assertEqual(metrics["net_gmv"], "79.99")
        self.assertEqual(metrics["clicks_per_1000_views"], 20)
        self.assertEqual(metrics["orders_per_1000_clicks"], 250)
        self.assertAlmostEqual(metrics["roas"], 10.001)
        self.assertEqual(pair["deltas_vs_A"]["B"]["ctr"], 0.1)
        self.assertIsNone(result["winner"])

    def test_missing_denominators_unfinished_window_and_no_pooling(self):
        self.setup_posts()
        rows = [self.row(product_impressions="0", click_users="", ad_spend=""),
                self.row("B", traffic_type="organic"), self.row("B", currency="USD"),
                self.row("B", window_end="2025-01-05T00:00:00Z")]
        result = self.report(*rows)
        self.assertEqual(len(result["groups"]), 4)
        self.assertTrue(all(g["status"] == "pending" for g in result["groups"]))
        metrics = result["groups"][0]["samples"][0]["metrics"]
        self.assertIsNone(metrics["ctr"])
        self.assertIsNone(metrics["buyer_rate"])
        self.assertIsNone(metrics["roas"])
        partial = next(g for g in result["groups"] if g["dimensions"]["end_offset_s"] == 72 * 3600)
        self.assertTrue(all(v is None for v in partial["samples"][0]["metrics"].values()))

    def test_refuse_conflict_bad_values_or_misattribution(self):
        self.setup_posts()
        with self.assertRaises(ValueError):
            self.report()
        for diff in ({"views": "9"}, {"observed_at": "2025-01-02"}, {"campaign_id": "other"},
                     {"post_id": "absent"}, {"variant_id": "B"}, {"sku_id": "X"}, {"offer_id": "Y"},
                     {"artifact_sha256": "e" * 64}, {"ad_spend": "NaN"}, {"early_retention": "120"},
                     {"paid_orders": "-1"}, {"window_end": "2025-01-01T00:00:00Z"}):
            with self.subTest(diff=diff), self.assertRaises(ValueError):
                self.report(self.row(), self.row(**diff))
        (self.b / self.b_release["artifact"]).write_bytes(b"tampered")
        with self.assertRaises(ValueError):
            self.report(self.row("B"))

    def test_actual_offer_changed_after_variant_approval(self):
        self.setup_posts()
        release = self.package(self.b, offer_id="new-offer", offer_sha256="e" * 64)
        self.plan["posts"][1]["release_sha256"] = release["release_sha256"]
        write(self.cfg, self.plan)
        with self.assertRaisesRegex(ValueError, "单变量"):
            self.report(self.row("B", offer_id="new-offer"))

    def test_same_offer_id_but_changed_quote_content(self):
        self.a_release = self.package(self.a, offer_id="Q", offer_sha256="9" * 64)
        self.check.return_value.update(self.a_release)
        self.plan.update(base_release_sha256=self.a_release["release_sha256"])
        self.setup_posts()
        changed = self.package(self.b, offer_id="Q", offer_sha256="1" * 64)
        self.plan["posts"][1]["release_sha256"] = changed["release_sha256"]
        write(self.cfg, self.plan)
        with self.assertRaisesRegex(ValueError, "单变量"):
            self.report(self.row("B", offer_id="Q"))

    def test_only_aggregates_no_pii_or_out_of_tree_source(self):
        self.setup_posts()
        self.csv.write_text(",".join([*c.CSV_FIELDS, "phone"]) + "\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "聚合"):
            c.report(self.root, self.csv)
        with self.assertRaises(ValueError):
            c.report(self.root, Path("../performance.csv"))
        with tempfile.TemporaryDirectory() as sibling:
            outside = Path(sibling) / self.csv.name
            outside.write_bytes(self.csv.read_bytes())
            with self.assertRaisesRegex(ValueError, "活动目录"):
                c.report(self.root, outside)
        with self.assertRaises(ValueError):
            c.report(self.root, self.root / ".." / self.root.name / self.csv.name)
        with self.assertRaises(ValueError):
            c.report(self.root, Path("A/06_云端AI key/data.csv"))
        data = self.report(self.row(attribution="", currency="", retention_definition=""))
        metrics = data["groups"][0]["samples"][0]["metrics"]
        self.assertIsNone(metrics["buyer_rate"])
        self.assertIsNone(metrics["net_gmv"])
        self.assertIsNone(metrics["early_retention"])
        self.assertEqual(metrics["ctr"], 0.2)

    def test_cli_report_and_altered_control(self):
        self.setup_posts()
        self.report(self.row(), self.row("B"))
        cp = subprocess.run([sys.executable, "-B", "-X", "utf8", Path(c.__file__).with_name("commerce.py"),
                             "report", self.root, "--json"], check=False, capture_output=True, encoding="utf-8", timeout=20)
        self.assertEqual(cp.returncode, 0, cp.stderr + cp.stdout)
        self.assertEqual(json.loads(cp.stdout)["snapshots"], 2)
        changed = self.package(self.b, control_sha256="7" * 64)
        self.plan["posts"][1]["release_sha256"] = changed["release_sha256"]
        write(self.cfg, self.plan)
        with self.assertRaisesRegex(ValueError, "单变量"):
            self.report(self.row("B"))

    def test_package_review_and_creation_contract_only_media_is_stubbed(self):
        from scripts import commerce

        self.check.side_effect = real_check
        plan = c._load(self.a, c.META + "plan.json")
        plan["disclosure"] = {"ad": "mark", "ai": "not_applicable", "basis": "离线合成测试"}
        write(self.a / c.META / "plan.json", plan)
        rel = "04_分镜/成片/review-stub.mp4"

        def fixture_receipt(project, _data, *, quick):
            return {"artifact": rel, "artifact_sha256": trace.hash_file(project, rel),
                    "review": "04_分镜/审核/fixture.html", "receipt_sha256": "3" * 64}

        def package(project):
            (project / rel).write_bytes(("isolated test " + project.name).encode())
            initial = real_check(project, "release")
            self.assertEqual(initial["state"], "review", initial["findings"])
            for scope in ("segments", "whole", "disclosure", "product"):
                token = real_check(project, "release")["scopes"][scope]
                commerce.review(project, scope, "approve", "单测", "仅测试临时目录", token, apply=True)
            result = commerce.package(project, apply=True)
            self.assertTrue(result["ok"], result["findings"])
            return c._release(project)

        with patch("scripts.commerce_media.verify", side_effect=fixture_receipt):
            original = package(self.a)
            self.plan.update(base_release_sha256=original["release_sha256"])
            self.approve()
            self.assertTrue(c.variants(self.root, apply=True)["applied"])
            changed = package(self.b)
        now = datetime.now(UTC)
        self.plan["posts"] = [
            {"variant_id": key, "post_id": "post-" + key, "release_sha256": r["release_sha256"],
             "artifact_sha256": r["artifact_sha256"], "published_at": now.isoformat()}
            for key, r in [("A", original), ("B", changed)]]
        write(self.cfg, self.plan)
        times = {"window_start": now.isoformat(), "window_end": (now + timedelta(days=1)).isoformat(),
                 "observed_at": now.isoformat()}
        self.assertEqual(self.report(self.row(**times), self.row("B", **times))["groups"][0]["status"], "pending")
