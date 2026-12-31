"""带货工程跨模块验收。回执为合成测试数据；真实解码另见 test_commerce_media。"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import commerce as c
from scripts import commerce_media, generation_trace, state_io, studio, task_ledger

if __package__:
    from .test_commerce_script import META, SCRIPT, _asset, _read, _write, make_fixture
else:
    from test_commerce_script import META, SCRIPT, _asset, _read, _write, make_fixture

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


class CommerceIntegrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = make_fixture(Path(temp.name) / "带货 A")
        self.plan = self.root / META / "plan.json"
        self.product = self.root / META / "product.json"
        self.spec = META / "task.json"
        self.submit = (
            "submit",
            self.root,
            "--unit",
            "本片",
            "--shot",
            "01",
            "--input-spec",
            self.spec.as_posix(),
            "--job-id",
            "J1",
        )
        self.result = ("result", self.root, "--unit", "本片", "--shot", "01", "--attempt", "1")

    def cli(self, name, *args, code=0):
        p = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", SCRIPTS / (name + ".py"), *args],
            encoding="utf-8",
            capture_output=True,
            check=False,
            timeout=35,
        )
        self.assertEqual(p.returncode, code, (p.stderr, p.stdout))
        self.assertNotIn("Traceback", p.stderr)
        return json.loads(p.stdout) if "--json" in args else p.stdout

    def plan_change(self, **updates):
        _write(self.plan, dict(_read(self.plan), **updates))

    def job(self):
        _write(
            self.root / self.spec,
            {
                "model": "seedance-2.5",
                "model_version": "2.5",
                "seed": 3,
                "provider": "offline-QA",
                "frames": 120,
                "fps": 24,
                "width": 720,
                "height": 1280,
                "prompt": "蓝色杯身。",
                "references": [{"role": "prop", "path": "01_资产/front.png"}],
            },
        )
        bindings = _read(self.plan)["bindings"]
        bindings[0].pop("asset_id", None)
        bindings[0].update(source="generated", job_id="J1", start_frame=0, end_frame=72)
        self.plan_change(
            generation_jobs=[
                {
                    "job_id": "J1",
                    "shot_number": "01",
                    "input_spec": self.spec.as_posix(),
                    "model": "seedance-2.5",
                    "duration": 5,
                    "res": "720p",
                    "external": True,
                }
            ],
            budget_credits=150,
            bindings=bindings,
        )

    def decide(self, *scopes, decision="approve"):
        for scope in scopes:
            args = (self.root, scope, decision, "测试", "自动化回归")
            token = c.review(*args, None)["sha256"]
            c.review(*args, token, apply=True)

    def test_opt_in_config_and_backup(self):
        cfg = self.root / "studio.json"
        data = _read(cfg)
        data.pop("profile")
        _write(cfg, data)
        with self.assertRaises(studio.ConfigError):
            studio.load_config(self.root)
        original = cfg.read_bytes()
        saved = self.product.read_bytes()
        backup = self.root / c.enable(self.root)["backup"]
        self.assertFalse(backup.exists())
        self.assertEqual(cfg.read_bytes(), original)
        c.enable(self.root, True)
        self.assertEqual(backup.read_bytes(), original)
        self.assertFalse(c.enable(self.root, True)["change"])
        self.assertEqual(saved, self.product.read_bytes())
        self.assertEqual(studio.load_config(self.root)["profile"], "commerce")
        _write(cfg, dict(data, form="drama"))
        with self.assertRaises(ValueError):
            c.enable(self.root, True)
        _write(cfg, dict(data, schema=2, layout="v2"))
        with self.assertRaises(ValueError):
            c.enable(self.root, True)

    def test_new_project_templates_and_blockers(self):
        new = self.root.parent / "新工程"
        self.cli("studio", "init", new, "--form", "short", "--profile", "commerce", "--target", "15")
        self.assertTrue((new / "02_项目/studio.json").is_file())
        self.assertTrue((new / "05_最终成片").is_dir())
        self.assertTrue((new / "06_发布").is_dir())
        self.assertTrue((new / "07_云端AI key").is_dir())
        self.assertFalse(any(p.is_file() for p in new.iterdir()))
        self.assertIn("| 主张 |", (new / SCRIPT).read_text(encoding="utf8"))
        report = self.cli("commerce", "check", new, "--stage", "script", "--json", code=1)
        self.assertTrue(any("sku_id" in key for key in report["missing"]))
        self.assertTrue(any("shots" in key for key in report["missing"]))
        self.assertFalse(report["script_ready"])
        self.cli("studio", "init", self.root.parent / "普通", "--form", "short", "--target", "15")
        self.assertFalse((self.root.parent / "普通" / META).exists())

    def test_classified_project_uses_its_config_lock_and_release_folder(self):
        cfg = self.root / "02_项目/studio.json"
        (self.root / "studio.json").rename(cfg)
        (self.root / "05_发布").rename(self.root / "06_发布")
        (self.root / "06_云端AI key").rename(self.root / "07_云端AI key")
        (self.root / "05_最终成片").mkdir()
        data = _read(cfg)
        data.pop("profile")
        _write(cfg, data)
        self.assertTrue(c.enable(self.root, True)["change"])
        self.assertEqual(_read(cfg)["profile"], "commerce")
        self.mock_output()
        self.decide("product", "segments", "whole", "disclosure")
        first = c.package(self.root, True)
        self.assertTrue(first["ok"], first)
        self.assertTrue((self.root / "02_项目/._tasks.jsonl.lock").is_file())
        self.assertTrue((self.root / "06_发布/release.json").is_file())
        self.assertFalse(any(p.is_file() for p in self.root.iterdir()))
        self.assertFalse(any((self.root / "05_最终成片").iterdir()))
        self.decide("segments")
        self.assertTrue(c.package(self.root, True)["ok"])
        self.assertTrue((self.root / "06_发布/history" / (first["release_sha256"] + ".json")).is_file())
        (self.root / "05_发布").mkdir()
        self.assertFalse(c.check(self.root, "release")["ok"])

    def test_script_and_status_cannot_be_confused_with_delivery(self):
        self.assertTrue(c.check(self.root)["ok"])
        self.assertFalse(c.check(self.root, "release")["ok"])
        self.assertEqual(self.cli("estimate_cost", self.root, "--json")["total"], 0)
        self.assertEqual(c.render(self.root, edit_only=True)["edit"]["frames"], 144)
        self.assertFalse((self.root / c.LOG).exists())
        self.cli("studio", "check", self.root, "--incremental", "--json")
        (self.root / "01_资产/spec.txt").write_bytes(b"altered")
        self.cli("studio", "check", self.root, "--incremental", "--json", code=1)
        self.assertFalse(c.check(self.root)["script_ready"])

    def test_missing_plan_never_falls_back(self):
        self.job()
        self.plan.rename(self.plan.with_suffix(".bak"))
        self.cli("task_ledger", *self.submit, code=3)
        self.cli("estimate_cost", self.root, "--json", code=1)
        self.plan.parent.rename(self.plan.parent.with_name("backup"))
        self.cli("task_ledger", *self.submit[:6], "--model", "demo", "--prompt-sha", "1234", code=3)
        self.assertFalse((self.root / "_tasks.jsonl").exists())
        self.assertFalse((self.root / "02_项目/_tasks.jsonl").exists())

    def test_real_ledger_preflight_duplicate_and_return(self):
        self.job()
        estimate = self.cli("estimate_cost", self.root, "--json")
        self.assertEqual((estimate["total"], estimate["shots"], estimate["shot_count"]), (143, 1, 2))
        self.cli("task_ledger", *self.submit, code=3)
        self.decide("budget")
        self.cli("task_ledger", *self.submit, code=3)
        self.decide("transfer")
        self.cli("task_ledger", *self.submit, "--est-credits", "0", code=3)
        self.cli("task_ledger", *self.submit)
        self.assertTrue((self.root / "02_项目/_tasks.jsonl").is_file())
        self.assertFalse((self.root / "_tasks.jsonl").exists())
        self.cli("task_ledger", *self.submit, "--force", code=3)
        self.assertEqual(c.estimate(self.root)["reserved"], 130)
        plan = _read(self.plan)
        self.plan_change(generation_jobs=[dict(plan["generation_jobs"][0], quoted_credits=0, quote_source="QA")])
        self.assertIn("在途", c.check(self.root, "generate")["message"])
        _write(self.plan, plan)
        output = "04_分镜/视频段/task.mp4"
        (self.root / output).write_bytes(b"receipt fixture only")
        self.cli(
            "task_ledger", *self.result, "--status", "success", "--actual-credits", "130", "--artifact", output
        )
        self.assertEqual(c.estimate(self.root)["remaining_cost"], 0)
        self.cli("task_ledger", *self.submit, code=3)
        result = c.render(self.root, edit_only=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["edit"]["sources"]["generated-J1"]["path"], output)
        self.assertFalse(c.check(self.root, "render")["ok"])
        self.assertFalse(c.check(self.root, "release")["ok"])
        changed = _read(self.plan)
        changed["generation_jobs"][0]["job_id"] = changed["bindings"][0]["job_id"] = "new"
        _write(self.plan, changed)
        self.assertIn("相同输入", c.check(self.root, "generate")["message"])
        _write(self.plan, plan)
        (self.root / output).write_bytes(b"altered")
        self.assertFalse(c.check(self.root, "generate")["ok"])

    def test_request_replay_is_a_receipt_and_never_a_new_budget_approval(self):
        # 老项目已有根账本，任务和审批都须沿用它的锁。
        (self.root / "_tasks.jsonl").touch()
        self.job()
        args = (*self.submit, "--request-id", "job-1-submit", "--json")
        self.assertFalse(self.cli("task_ledger", *args, code=3)["ok"])
        self.decide("budget", "transfer")
        first = self.cli("task_ledger", *args)
        self.assertEqual((first["appended"], first["est_credits"]), (True, 130))
        self.decide("transfer", decision="reject")
        self.assertTrue(self.cli("task_ledger", *args)["replayed"])
        self.cli("task_ledger", *args, "--est-credits", "0", code=3)
        self.cli("task_ledger", *self.result, "--status", "failed", "--actual-credits", "0")
        self.assertTrue(self.cli("task_ledger", *args)["replayed"])
        self.cli("task_ledger", *self.submit, "--request-id", "job-2-submit", "--json", code=3)
        self.assertEqual(len((self.root / "_tasks.jsonl").read_bytes().splitlines()), 2)
        self.assertTrue((self.root / "._tasks.jsonl.lock").is_file())
        self.assertFalse((self.root / "02_项目/._tasks.jsonl.lock").exists())
        self.assertFalse((self.root / "02_项目/_tasks.jsonl").exists())

    def test_generation_and_approval_writes_are_serialized(self):
        with (c._lock(self.root), self.assertRaises(TimeoutError),
              state_io.write_lock(task_ledger.ledger_path(self.root), timeout=0)):
            self.fail("审批写入与任务写入不应同时进入")
        with state_io.write_lock(task_ledger.ledger_path(self.root), timeout=0):
            self.assertFalse(task_ledger.ledger_path(self.root).exists())

    def test_revoked_during_preflight_cannot_authorize_generation(self):
        self.job()
        self.decide("budget", "transfer")
        original = c._preflight
        changed = []

        def revoke(*args, **kwargs):
            result = original(*args, **kwargs)
            if not changed:
                changed.append(True)
                self.decide("transfer", decision="reject")
            return result

        with patch.object(c, "_preflight", side_effect=revoke):
            stale = c.check(self.root, "generate")
        self.assertFalse(stale["ok"])
        self.assertEqual((stale["state"], stale["approvals"], stale["scopes"]), ("stale", {}, {}))
        self.assertIn("变化", stale["message"])
        self.assertFalse(c.check(self.root, "generate")["ok"])

    def test_plan_changes_during_preflight_void_the_quote(self):
        self.job()
        self.decide("budget", "transfer")
        original = c._preflight

        def change_plan(*args, **kwargs):
            money = original(*args, **kwargs)
            self.plan_change(sku_id="another")
            return money

        with patch.object(c, "_preflight", side_effect=change_plan):
            info = c.check(self.root, "generate")
        self.assertFalse(info["ok"])
        self.assertEqual((info["state"], info["approvals"], info["scopes"]), ("stale", {}, {}))
        self.assertNotIn("cost", info)

    def test_edit_uses_one_verified_snapshot_and_one_read_per_generated_video(self):
        self.job()
        self.decide("budget", "transfer")
        self.cli("task_ledger", *self.submit)
        output = "04_分镜/视频段/task.mp4"
        artifact = self.root / output
        artifact.write_bytes(b"offline receipt")
        self.cli("task_ledger", *self.result, "--status", "success", "--actual-credits", "130", "--artifact", output)
        with (patch.object(task_ledger, "read_jsonl", wraps=task_ledger.read_jsonl) as reads,
              patch.object(generation_trace, "sha256_file", wraps=generation_trace.sha256_file) as digest):
            result = c.render(self.root, edit_only=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(reads.call_count, 1)
        self.assertEqual(sum(a.args[0] == artifact.resolve() for a in digest.call_args_list), 1)
        self.assertNotIn("蓝色杯身。", json.dumps(result["cost"], ensure_ascii=False))
        artifact.write_bytes(b"another receipt")
        self.assertFalse(c.render(self.root, edit_only=True)["ok"])

    def test_any_task_change_during_edit_invalidates_cost_and_output_selection(self):
        self.job()
        self.decide("budget", "transfer")
        self.cli("task_ledger", *self.submit)
        output = "04_分镜/视频段/task.mp4"
        (self.root / output).write_bytes(b"offline receipt")
        self.cli("task_ledger", *self.result, "--status", "success", "--actual-credits", "130", "--artifact", output)
        original = c._render_data

        def append_after_binding(*args, **kwargs):
            original(*args, **kwargs)
            path = task_ledger.ledger_path(self.root)
            with state_io.write_lock(path):
                state_io.append_jsonl(path, {"event": "submit", "unit": "本片", "shot": "B", "attempt": 1})

        with patch.object(c, "_render_data", side_effect=append_after_binding):
            stale = c.render(self.root, edit_only=True)
        self.assertFalse(stale["ok"])
        self.assertEqual(stale["state"], "stale")
        self.assertNotIn("edit", stale)
        self.assertNotIn("cost", stale)

    def test_failed_attempt_exhausts_retry_and_stale_approval(self):
        self.job()
        self.decide("budget", "transfer")
        self.cli("task_ledger", *self.submit)
        self.cli("task_ledger", *self.result, "--status", "failed", "--actual-credits", "40")
        money = c.check(self.root, "generate")["cost"]
        self.assertEqual((money["spent"], money["remaining_cost"], money["within_budget"]), (40, 130, False))
        self.cli("task_ledger", *self.submit, code=3)
        self.plan_change(budget_credits=200)
        check = c.check(self.root, "generate")
        self.assertEqual(check["state"], "stale")
        self.assertIn("transfer", check["approvals"])
        self.decide("budget")
        spec = self.root / self.spec
        _write(spec, dict(_read(spec), prompt="换开场。"))
        self.assertEqual(c.check(self.root, "generate")["approvals"], {})
        self.cli("task_ledger", *self.submit, code=3)

    def test_mismatched_inputs_and_unregistered_assets(self):
        self.job()
        spec = self.root / self.spec
        for change in [
            {"frames": 144},
            {"prompt": "价格19元"},
            {"references": [{"role": "prop", "path": "01_资产/spec.txt"}]},
        ]:
            with self.subTest(change=change):
                self.job()
                _write(spec, dict(_read(spec), **change))
                self.assertFalse(c.check(self.root, "generate")["ok"])

    def test_audio_bound_to_exact_text_and_source(self):
        master = _asset(self.root, "master", "master.m4a", "audio", b"audio placeholder")
        p = _read(self.product)
        p["assets"].append(master)
        _write(self.product, p)
        script = self.root / SCRIPT
        text = script.read_text(encoding="utf8").replace(" | | 先看", " | 蓝色杯身 | 先看")
        script.write_text(text, encoding="utf8")
        self.plan_change(audio_master="master")
        before = c.check(self.root, "render")
        self.assertFalse(before["ok"])
        self.plan_change(audio_script_sha256=before["audio_script_sha256"])
        self.assertTrue(c.render(self.root, edit_only=True)["ok"])
        self.assertFalse(c.check(self.root, "render")["ok"])
        script.write_text(text.replace(" | 蓝色杯身 |", " | 蓝色杯子 |"), encoding="utf8")
        self.assertIn("audio_script_sha256", c.check(self.root, "render")["message"])

    def mock_output(self):
        self.plan_change(disclosure={"ad": "mark", "ai": "not_applicable", "basis": "合成测试"})
        mock = patch.object(
            commerce_media,
            "verify",
            return_value={
                "artifact": "04_分镜/成片/demo.mp4",
                "review": "04_分镜/审核/demo/index.html",
                "receipt_sha256": "1" * 64,
                "artifact_sha256": "2" * 64,
            },
        )
        mock.start()
        self.addCleanup(mock.stop)

    def test_publication_requires_exact_current_package(self):
        self.mock_output()
        self.assertFalse(c.package(self.root, True)["ok"])
        self.assertNotIn("publish", c.check(self.root, "release")["scopes"])
        self.decide("product", "segments", "whole", "disclosure")
        self.assertTrue(c.package(self.root)["ok"])
        self.assertFalse((self.root / "05_发布/release.json").exists())
        packaged = c.package(self.root, True)
        self.assertFalse(packaged["publication_authorized"])
        self.decide("publish")
        self.assertTrue(c.check(self.root, "release")["publication_authorized"])
        self.decide("segments", decision="reject")
        self.assertFalse(c.check(self.root, "release")["ok"])
        self.decide("segments")
        self.assertEqual(c.check(self.root, "release")["state"], "stale")
        newer = c.package(self.root, True)
        self.assertNotEqual(newer["release_sha256"], packaged["release_sha256"])
        self.assertFalse(newer["publication_authorized"])
        self.assertTrue((self.root / "05_发布/history" / (packaged["release_sha256"] + ".json")).is_file())

    def test_final_file_error_cannot_leave_an_authorized_release(self):
        self.mock_output()
        self.decide("product", "segments", "whole", "disclosure")
        self.assertTrue(c.package(self.root, True)["ok"])
        self.decide("publish")
        original = c._release

        def fail_after_verification(*args):
            original(*args)
            self.assertTrue(args[2]["publication_authorized"])
            raise OSError("final read failed")

        with patch.object(c, "_release", side_effect=fail_after_verification):
            info = c.check(self.root, "release")
        self.assertFalse(info["ok"])
        self.assertFalse(info.get("publication_authorized"))
        self.assertEqual((info["approvals"], info["scopes"]), ({}, {}))
        self.assertNotIn("package", info)

    def test_wrong_token_corruption_and_report(self):
        self.mock_output()
        with self.assertRaises(ValueError):
            c.review(self.root, "product", "approve", "QA", "合成测试", "0" * 64, True)
        self.decide("product")
        log = self.root / c.LOG
        saved = log.read_text(encoding="utf8")
        log.write_text(saved.replace("approve", "reject"), encoding="utf8")
        self.assertIn("审核记录", c.check(self.root, "release")["message"])
        log.write_text(saved, encoding="utf8")
        self.plan_change(media_reports={"final": "f" * 64})
        self.assertFalse(c.package(self.root)["ok"])
        self.assertFalse(c.check(self.root, "release")["scopes"])

    def test_chosen_cover_and_report_route(self):
        routed = studio.route_request("对比两版带货视频的商品卡点击和成交")
        self.assertEqual(routed["stage"], "report")
        self.assertNotIn("init_if_requested", routed)
        self.plan_change(cover_frame=144)
        self.assertFalse(c.check(self.root)["ok"])
        self.plan_change(cover_frame=143)
        self.assertEqual(c.check(self.root)["cover"]["frame"], 143)
        self.plan_change(cover_asset_id="front")
        self.assertFalse(c.check(self.root)["ok"])
        plan = _read(self.plan)
        plan.pop("cover_frame")
        _write(self.plan, plan)
        self.assertEqual(c.check(self.root)["cover"]["path"], "01_资产/front.png")

    def test_only_packaging_changes_reuse_video_reviews(self):
        self.mock_output()
        self.decide("product", "segments", "whole", "disclosure")
        before = c.package(self.root, True)
        script = self.root / SCRIPT
        script.write_text(script.read_text(encoding="utf8").replace("蓝色杯子", "蓝色杯身"), encoding="utf8")
        after = c.check(self.root, "release")
        self.assertEqual(after["state"], "stale")
        self.assertEqual(after["render_sha256"], before["render_sha256"])
        self.assertEqual(set(after["approvals"]), {"whole", "segments"})
