"""通过真实 CLI 和临时作品覆盖状态、账本、门禁与路径回归。"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from scripts import check_refs, check_script, estimate_cost, impact_graph, state_io, studio, task_ledger

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def cli(tool, *args):
    return subprocess.run([sys.executable, str(SCRIPTS / f"{tool}.py"), *args],
                          capture_output=True, text=True, encoding="utf-8", timeout=30)


class Project(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, rel, data):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path


class InputTests(Project):
    def test_shared_formats(self):
        for i, encoding in enumerate(("utf-8-sig", "gb18030")):
            sb = self.root / "04_分镜" / f"sb{i}.json"
            sb.parent.mkdir(exist_ok=True)
            data = {"shots": [{"shot_number": str(i + 1), "prompt_text": "@甲 无字幕，无时间码"}]}
            sb.write_text("```json\n" + json.dumps(data, ensure_ascii=False) + "\n```", encoding=encoding)
            result = cli("validate_storyboard", sb, "--no-log", "--json")
            self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(estimate_cost.count_shots(self.root)[0], 2)
        self.assertEqual(len(impact_graph.build(self.root)["assets"]["@甲"]["shots"]), 2)

    def test_malformed_fields_report_findings(self):
        for data, rule in (([], "C1"), ({"shots": 1}, "C2"),
                           ({"shots": [{"prompt_text": None}]}, "C5"),
                           ({"shots": [{"shot_number": [], "prompt_text": "无时间码，无字幕"}]}, "C7")):
            with self.subTest(data=data):
                sb = self.write("sb.json", data)
                result = cli("validate_storyboard", sb, "--json")
                self.assertNotIn("Traceback", result.stderr)
                self.assertEqual(result.returncode, 1)
                self.assertIn(rule, [f["rule"] for f in json.loads(result.stdout)["findings"]])

    def test_concurrent_gate_log_rotation(self):
        log = self.root / ".gate-log.jsonl"
        log.write_text('{"file":"old"}\n' * 2000, encoding="utf-8")
        boards = [self.write(f"sb{i}.json", {"shots": []}) for i in range(6)]
        with ThreadPoolExecutor(max_workers=6) as pool:
            codes = list(pool.map(lambda p: cli("validate_storyboard", p, "--json").returncode, boards))
        self.assertEqual(codes, [1] * 6)
        rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(rows), 1006)
        self.assertEqual({r["file"] for r in rows[-6:]}, {p.name for p in boards})

    def test_busy_gate_log_retries_only_replace_and_commits_once(self):
        from scripts import validate_storyboard

        log = self.root / ".gate-log.jsonl"
        original = '{"file":"old"}\n' * 2000
        log.write_text(original, encoding="utf-8")
        replace = state_io.os.replace
        busy = PermissionError("file busy")
        busy.winerror = 5
        attempts = []

        def temporarily_busy(source, target):
            attempts.append(source)
            if len(attempts) < 3:
                raise busy
            replace(source, target)

        with patch.object(state_io.os, "replace", temporarily_busy), patch.object(state_io.time, "sleep"):
            validate_storyboard.append_gate_log(log, "new.json", {}, [], [], {})
        self.assertEqual(len(attempts), 3)
        self.assertEqual(len(set(attempts)), 1)
        rows = log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(rows), 1001)
        self.assertEqual(json.loads(rows[-1])["file"], "new.json")
        with (patch.object(state_io.os, "replace", side_effect=busy) as blocked,
              patch.object(state_io.time, "sleep"), patch("sys.stderr") as stderr):
            log.write_text(original, encoding="utf-8")
            validate_storyboard.append_gate_log(log, "blocked.json", {}, [], [], {})
            self.assertIn("门日志未写入", str(stderr.write.call_args_list))
            self.assertEqual(blocked.call_count, 6)
        self.assertEqual(log.read_text(encoding="utf-8"), original)

    def test_estimate_limits(self):
        self.write("sb.json", {"shots": [{}]})
        for flag, value in (("--duration", "0"), ("--duration", "-1"), ("--retry", "nan"),
                            ("--retry", "inf"), ("--retry", "-0.01")):
            with self.subTest(value=value):
                result = cli("estimate_cost", self.root, flag, value, "--json")
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertNotIn("Traceback", result.stderr)

    def test_archives_excluded_and_unreadable_board_blocks_estimate(self):
        for folder in ("07_分镜/第1集", "02_项目文档/history/第1集-json", "07_分镜/第1集/废弃",
                       "11_云端AI key", "_novel"):
            self.write(folder + "/sb.json", {"shots": [{"prompt_text": "正文"}]})
        history = self.root / "02_项目文档/history/过期.md"
        history.write_text("@过期", encoding="utf-8")
        self.assertEqual(estimate_cost.count_shots(self.root)[0], 1)
        self.assertNotIn("过期", check_refs.collect_refs([self.root])[0])
        broken = self.root / "07_分镜/第1集/broken.json"
        broken.write_text("{", encoding="utf-8")
        result = cli("estimate_cost", self.root, "--json")
        self.assertEqual(result.returncode, 1)
        self.assertFalse(json.loads(result.stdout)["ok"])
        self.assertIn("broken.json", result.stdout)

    def test_orphan_episode_is_checked(self):
        shutil.copytree(SCRIPTS.parent / "examples/demo-v3", self.root, dirs_exist_ok=True)
        self.write("07_分镜/第2集/sb.json", {"shots": []})
        res = studio.run_check(self.root)
        self.assertFalse(res["ok"])
        failed = [r["name"] for r in res["results"] if not r["ok"]]
        self.assertEqual(sum("第2集" in name for name in failed), 2)


class TaskLedgerTests(Project):
    def task(self, action, *args):
        return cli("task_ledger", action, self.root, "--unit", "第1集", "--shot", "组01", *args)

    def test_history_replay_skips_orphan_duplicate_and_stale_receipts(self):
        path = task_ledger.ledger_path(self.root)
        submit = dict(unit="第1集", shot="组01", event="submit")
        receipt = dict(submit, event="result", status="success", actual_credits=15, attempt=1)
        rows = [receipt, submit, receipt, receipt, dict(submit, attempt=2), receipt,
                dict(submit, attempt=2), dict(submit, attempt=True)]
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        before = path.read_bytes()
        summary = studio.cost_summary(self.root)
        self.assertEqual((summary["spent"], summary["pending"], summary["bad_lines"]), (15, 1, 5))
        self.assertEqual(summary, json.loads(cli("task_ledger", "report", self.root, "--json").stdout))
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.task("cancel", "--attempt", "2").returncode, 0)

    def test_pending_retry_has_no_previous_artifact(self):
        self.assertEqual(self.task("submit", "--prompt-sha", "first").returncode, 0)
        self.assertEqual(self.task("result", "--status", "success", "--actual-credits", "10",
                                   "--artifact", "old.mp4").returncode, 0)
        self.assertEqual(self.task("submit").returncode, 0)
        pending = json.loads(cli("task_ledger", "recover", self.root, "--json").stdout)["tasks"][0]
        self.assertEqual((pending["artifact"], pending["prompt_sha256"]), ("", ""))

    def test_cost_share_and_per_episode_retry_budget(self):
        events = []
        for i in range(11):
            submit = dict(event="submit", unit="第1集" if i < 10 else "第2集", shot=str(i))
            events.extend((submit, dict(submit, event="result", status="failed", actual_credits=10)))
            if i in (0, 10):
                events.append(submit)
        summary = task_ledger.summarize(task_ledger.fold_state(events))
        self.assertEqual(summary["total_credits"], 110)
        self.assertEqual(summary["waste_share"], 1)
        self.assertEqual(summary["by_unit"]["第1集"]["retry_ratio"], 0.1)
        self.assertEqual(summary["over_budget_units"], ["第2集"])

    def test_missing_root_is_not_an_empty_ledger(self):
        for op in ("report", "recover"):
            result = cli("task_ledger", op, self.root / "missing", "--json")
            self.assertEqual(result.returncode, 2)

    def test_terminal_event_only_once(self):
        self.assertEqual(self.task("submit").returncode, 0)
        result = ("result", "--status", "success", "--actual-credits", "15")
        self.assertEqual(self.task(*result).returncode, 0)
        self.assertEqual(self.task(*result).returncode, 3)
        self.assertEqual(self.task("cancel").returncode, 3)
        self.assertEqual(studio.cost_summary(self.root)["spent"], 15)

    def test_stale_attempt_cannot_close_a_retry(self):
        self.assertEqual(self.task("submit").returncode, 0)
        self.assertEqual(self.task("cancel", "--attempt", "1").returncode, 0)
        self.assertEqual(self.task("submit").returncode, 0)
        result = ("result", "--status", "success", "--actual-credits", "5", "--attempt")
        self.assertEqual(self.task(*result, "1").returncode, 3)
        self.assertEqual(studio.cost_summary(self.root)["pending"], 1)
        self.assertEqual(self.task(*result, "2").returncode, 0)
        self.assertEqual(studio.cost_summary(self.root)["spent"], 5)

    def test_concurrent_transitions(self):
        with ThreadPoolExecutor(max_workers=6) as pool:
            for action in ("submit", "cancel"):
                codes = list(pool.map(lambda _: self.task(action).returncode, range(6)))
                self.assertEqual(sorted(codes), [0, 3, 3, 3, 3, 3])
        events, bad = task_ledger.load_events(self.root)
        self.assertEqual(([e["event"] for e in events], bad), (["submit", "cancel"], 0))

    def test_nonfinite_and_negative_cost(self):
        for value in ("nan", "inf", "-1"):
            with self.subTest(value=value):
                self.assertEqual(self.task("submit", "--est-credits", value).returncode, 2)
        self.assertEqual(self.task("submit").returncode, 0)
        self.assertEqual(self.task("result", "--status", "failed", "--actual-credits", "nan").returncode, 2)
        self.assertEqual(studio.cost_summary(self.root)["pending"], 1)

    def test_corrupted_rows_and_unterminated_tail(self):
        path = task_ledger.ledger_path(self.root)
        path.write_bytes(b'\xff\nnull\n{"event":"submit","unit":[]}\n{"partial":')
        self.assertEqual(self.task("submit", "--note", "甲\u2028乙").returncode, 0)
        data = json.loads(cli("task_ledger", "report", self.root, "--json").stdout)
        self.assertEqual((data["bad_lines"], data["pending"]), (4, 1))
        self.assertTrue(path.read_bytes().startswith(b"\xff\nnull\n"))

    def test_recover_json_readonly(self):
        before = list(self.root.iterdir())
        data = json.loads(cli("task_ledger", "recover", self.root, "--json").stdout)
        self.assertEqual(data["pending"], 0)
        self.assertEqual(list(self.root.iterdir()), before)
        self.assertEqual(self.task("submit").returncode, 0)
        data = json.loads(cli("task_ledger", "recover", self.root, "--json").stdout)
        self.assertEqual(data["pending_shots"], ["第1集/组01"])


class ManifestTests(Project):
    def verify(self, versions):
        rows = []
        for i, version in enumerate(versions):
            name = f"{i}.mp4"
            (self.root / name).write_bytes(b"stub")
            rows.append(dict(shot=str(i), file=name, status="定稿", script_version=version))
        self.write("_manifest.json", {"shots": rows})
        return cli("manifest", "verify", self.root)

    def test_empty_and_mixed_versions(self):
        self.assertEqual(self.verify([]).returncode, 1)
        self.assertEqual(self.verify(["v1", "v2"]).returncode, 1)
        self.assertEqual(self.verify(["v1", "v1"]).returncode, 0)

    def test_nested_manifest_checks_and_json(self):
        folder = self.root / "第1集/分镜/视频段"
        folder.mkdir(parents=True)
        self.write("第1集/分镜/视频段/_manifest.json", {"shots": []})
        direct = cli("manifest", "verify", folder, "--json")
        self.assertEqual(direct.returncode, 1)
        self.assertEqual(json.loads(direct.stdout)["summary"]["fail"], 1)
        result = studio.run_check(self.root)
        nested = [r for r in result["results"] if r["name"].startswith("manifest verify")]
        self.assertEqual(len(nested), 1)
        self.assertEqual(nested[0]["findings"][0]["level"], "FAIL")

    def test_v2_review_separates_episodes(self):
        for i in (1, 2):
            self.write(f"第{i}集/分镜/_manifest.json", {"shots": [{"shot": "A"}]})
        outcome = cli("review_ledger", "gate", self.root)
        self.assertIn("第1集/A", outcome.stdout)
        self.assertIn("第2集/A", outcome.stdout)

    def test_ambiguous_prefix_does_not_update(self):
        for name in ("LOOK 10", "LOOK 11"):
            (self.root / f"{name}.mp4").write_bytes(b"stub")
        self.assertEqual(cli("manifest", "init", self.root).returncode, 0)
        target = self.root / "_manifest.json"
        before = target.read_bytes()
        result = cli("manifest", "set", self.root, "--shot", "LOOK 1", "--status", "定稿")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(target.read_bytes(), before)

    def test_concurrent_manifest_edits(self):
        for i in range(6):
            (self.root / f"{i}.mp4").touch()
        self.assertEqual(cli("manifest", "init", self.root).returncode, 0)

        def update(i):
            return cli("manifest", "set", self.root, "--shot", str(i), "--status", "定稿").returncode

        with ThreadPoolExecutor(max_workers=6) as pool:
            self.assertEqual(list(pool.map(update, range(6))), [0] * 6)
        self.assertEqual(cli("manifest", "verify", self.root).returncode, 0)

    def test_review_with_mixed_inventory(self):
        self.write("07_分镜/第1集/_manifest.json", {"shots": [{"shot": "S01"}]})
        folder = self.root / "07_分镜/第2集/视频段"
        folder.mkdir(parents=True)
        (folder / "B.mp4").touch()
        self.assertEqual(cli("review_ledger", "mark", self.root, "--shot", "第1集/S01",
                             "--verdict", "pass").returncode, 0)
        result = cli("review_ledger", "gate", self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("第2集/B", result.stdout)

    def test_bad_review_cannot_pass(self):
        folder = self.root / "第1集" / "视频段"
        folder.mkdir(parents=True)
        (folder / "A.mp4").touch()
        self.write("_review_ledger.jsonl", {"shot": "第1集/A", "verdict": "unknown"})
        result = cli("review_ledger", "gate", self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("未审阅", result.stdout)


class StudioTests(Project):
    def test_replica_executor_ignores_retired_copy(self):
        shared = self.root / ".agents" / "skills"
        legacy = self.root / ".codex" / "skills"
        paths = (
            ("只拆镜", "shot-cut-calibrator/scripts/shot_cut.py"),
            ("视频复刻换人", "viggle-first-pass-automation/scripts/swap_project.py"),
            ("视频复刻只写提示词", "viggle-remake-prompt/SKILL.md"),
        )
        with patch.object(Path, "home", return_value=self.root), \
                patch.dict("os.environ", {"CODEX_HOME": str(self.root / ".codex")}), \
                patch.object(studio, "HERE", legacy / "ai-short-drama-studio/scripts"):
            for request, relative in paths:
                with self.subTest(request=request):
                    old = legacy / relative
                    old.parent.mkdir(parents=True)
                    old.touch()
                    self.assertIn("dependency", studio.route_request(request))
                    current = shared / relative
                    current.parent.mkdir(parents=True)
                    current.touch()
                    self.assertEqual(studio.route_request(request)["executor"], str(current))

    def test_replica_executor_keeps_sibling_and_profile_isolation(self):
        other = self.root / "team/skills"
        relative = "shot-cut-calibrator/scripts/shot_cut.py"
        shared = self.root / ".agents/skills" / relative
        shared.parent.mkdir(parents=True)
        shared.touch()
        with patch.object(Path, "home", return_value=self.root), \
                patch.dict("os.environ", {"CODEX_HOME": ""}), \
                patch.object(studio, "HERE", other / "ai-short-drama-studio/scripts"):
            self.assertEqual(studio.route_request("只拆镜")["executor"], str(shared))
            sibling = other / relative
            sibling.parent.mkdir(parents=True)
            sibling.touch()
            self.assertEqual(studio.route_request("只拆镜")["executor"], str(sibling))
            profile = self.root / "isolated"
            with patch.dict("os.environ", {"CODEX_HOME": str(profile)}):
                self.assertIn("dependency", studio.route_request("只拆镜"))
                custom = profile / "skills" / relative
                custom.parent.mkdir(parents=True)
                custom.touch()
                self.assertEqual(studio.route_request("只拆镜")["executor"], str(custom))

    def short(self):
        self.write("studio.json", {"form": "short", "schema": 3})
        self.write("04_分镜/sb.json", {"shots": [{"shot": "A", "prompt": "@甲 走来"}]})
        self.write("04_分镜/_ledger.json", {"shots": [{"shot": "B", "prompt": "@乙"}]})
        for name in ("03_脚本/脚本.md", "01_资产/人物/甲.png", "05_发布/乙.png"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()

    def test_short_layout(self):
        self.short()
        self.assertEqual(check_script.find_scripts(self.root), [self.root / "03_脚本/脚本.md"])
        data = impact_graph.build(self.root)
        self.assertEqual(list(data["shots"]), ["single/A"])
        self.assertEqual(data["assets"]["@甲"]["source"], "01_资产/人物/甲.png")
        self.assertEqual(data["orphans"], [])
        checked = json.loads(cli("check_refs", self.root, "--json").stdout)
        self.assertEqual(checked["assets"], 1)

    def test_impacted_finals_and_partial_segments(self):
        for i, name in enumerate(("甲", "乙"), 1):
            base = f"07_分镜/第{i}集"
            self.write(f"{base}/sb.json", {"shots": [
                {"shot": s, "prompt": f"@{name} 走来"} for s in ("A", "B")]})
            self.write(f"{base}/_manifest.json", {"shots": [{"shot": "B", "file": "B.mp4"}]})
            folder = self.root / base / "成片"
            folder.mkdir()
            (folder / f"{i}.mp4").touch()
        result = impact_graph.query(impact_graph.build(self.root), "甲")
        self.assertEqual(result["final_needs_recut"], ["07_分镜/第1集/成片/1.mp4"])
        report = impact_graph.format_query(result)
        self.assertIn("第1集/A → （尚无视频段）", report)
        self.assertIn("第1集/B → 07_分镜/第1集/视频段/B.mp4", report)

    def test_invalid_source_preserves_last_good_index(self):
        self.short()
        impact_graph.build(self.root)
        index = self.root / "_impact.json"
        before = index.read_bytes()
        (self.root / "04_分镜/sb.json").write_text("{", encoding="utf-8")
        result = cli("impact_graph", "build", self.root, "--json")
        self.assertEqual(result.returncode, 1)
        self.assertIn("sb.json", json.loads(result.stdout)["error"])
        self.assertEqual(index.read_bytes(), before)

    def test_duplicate_ids_across_boards_keep_both_references(self):
        self.short()
        self.write("04_分镜/next.json", {"shots": [{"shot": "A", "prompt": "@乙 走来"}]})
        data = impact_graph.build(self.root)
        self.assertEqual(len(data["shots"]), 2)
        self.assertNotEqual(data["assets"]["@甲"]["shots"], data["assets"]["@乙"]["shots"])
        self.assertTrue(data["warnings"])

    def test_invalid_cached_index_is_not_usable(self):
        for data in ([], {"assets": [], "scenes": {}}, {"assets": {"@甲": {}}, "scenes": {}}):
            self.write("_impact.json", data)
            result = cli("impact_graph", "query", self.root, "--asset", "甲", "--json")
            self.assertEqual(result.returncode, 2)
            self.assertNotIn("Traceback", result.stderr)

    def test_archived_manifest_does_not_add_a_review_gap(self):
        self.write("07_分镜/第1集/_manifest.json", {"shots": [{"shot": "A"}]})
        self.write("07_分镜/第1集/废弃/_manifest.json", {"shots": [{"shot": "old"}]})
        report = cli("review_ledger", "status", self.root)
        self.assertIn("第1集/A", report.stdout)
        self.assertNotIn("old", report.stdout)

    def test_missing_impact_json(self):
        impact_graph.build(self.root)
        for cmd in (("studio", "status", self.root, "--impact", "甲", "--json"),
                    ("impact_graph", "query", self.root, "--asset", "甲", "--json")):
            result = cli(*cmd)
            self.assertEqual(result.returncode, 1)
            self.assertFalse(json.loads(result.stdout)["ok"])

    def test_batch_timeout_keeps_finished_and_recovers_remaining_checks(self):
        checks = [(name, [sys.executable, "check_script.py", name, "--json"])
                  for name in ("complete", "timeout", "remaining")]
        payload = json.dumps({"ok": True, "findings": []})
        partial = json.dumps([0, payload, ""]).encode() + b"\n"
        error = subprocess.TimeoutExpired([], 180, output=partial)
        with patch.object(studio.subprocess, "run", side_effect=[
                error, subprocess.CompletedProcess([], 0, payload, "")]) as launches:
            rows = studio._run_batch(self.root, checks)
        self.assertEqual([r["exit"] for r in rows], [0, 124, 0])
        self.assertEqual(launches.call_count, 2)
        self.assertIn("remaining", launches.call_args.args[0])

    def test_corrupt_worker_reply_falls_back_to_standalone_check(self):
        checks = [("a", [sys.executable, "check_script.py", "a", "--json"])]
        payload = json.dumps({"ok": False, "findings": [{"rule": "S1"}]})
        with patch.object(studio.subprocess, "run", side_effect=[
                subprocess.CompletedProcess([], 1, b"truncated", b""),
                subprocess.CompletedProcess([], 1, payload, "")]):
            res = studio._run_batch(self.root, checks)
        self.assertEqual(res[0]["findings"], [{"rule": "S1"}])

    def test_many_boards_match_isolated_results(self):
        shutil.copytree(SCRIPTS.parent / "examples/demo-v3", self.root, dirs_exist_ok=True)
        folder = self.root / "07_分镜/第1集"
        for i in range(12):
            shutil.copyfile(folder / "sb.json", folder / f"有 空格{i}.json")
        (folder / "bad.json").write_text("{", encoding="utf-8")
        prompts = self.root / "08_提示词/第1集"
        prompts.mkdir(parents=True, exist_ok=True)
        (prompts / "镜头.md").write_text("中景，@顾寒 走入。", encoding="utf-8")
        expected = studio.run_check(self.root, jobs=1)
        self.assertEqual(expected["summary"]["failed"], 1)
        with patch.object(studio.subprocess, "run", wraps=subprocess.run) as launch:
            result = studio.run_check(self.root, jobs=4)
        self.assertEqual(result, expected)
        self.assertLessEqual(launch.call_count, 4)
        self.assertFalse(list(folder.glob("*.jsonl")))

    def test_parallel_and_serial_are_identical(self):
        demo = SCRIPTS.parent / "examples/demo-v3"
        serial = cli("studio", "check", demo, "--jobs", "1", "--json")
        parallel = cli("studio", "check", demo, "--jobs", "4", "--json")
        self.assertEqual((serial.returncode, parallel.returncode), (0, 0))
        self.assertEqual(json.loads(serial.stdout), json.loads(parallel.stdout))
        self.assertEqual(cli("studio", "check", demo, "--jobs", "0").returncode, 2)

    def test_child_failure_diagnostics(self):
        for output in ("broken", '{"ok":false,"findings":[]}', '{"ok":true}'):
            with patch.object(studio.subprocess, "run",
                              return_value=subprocess.CompletedProcess([], 0, output, "")):
                result = studio._run_child(self.root, ("test", ["demo", "--json"]))
                self.assertFalse(result["ok"])
                self.assertEqual(result["exit"], 4)
        with patch.object(studio.subprocess, "run", side_effect=subprocess.TimeoutExpired([], 180)):
            self.assertEqual(studio._run_child(self.root, ("test", ["demo"]))["exit"], 124)

    def test_lock_timeout_and_release(self):
        target = self.root / "sample.json"
        with state_io.write_lock(target):
            with self.assertRaises(TimeoutError):
                with state_io.write_lock(target, timeout=0):
                    self.fail("不应获得第二把写锁")
        with state_io.write_lock(target, timeout=0):
            state_io.write_json(target, {"ok": True})
        with self.assertRaises(ValueError):
            state_io.write_json(target, {"bad": float("nan")})
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"ok": True})
        self.assertFalse(list(self.root.glob("*.tmp")))

    def test_no_duplicate_checks(self):
        self.short()
        results = studio.run_check(self.root)["results"]
        self.assertEqual(sum(r["name"].startswith("validate_storyboard ") for r in results), 1)

    def test_invalid_config_and_empty_project(self):
        self.assertNotEqual(cli("studio", "check", self.root, "--json").returncode, 0)
        for data in ([], {"form": "unknown"}, {"schema": "bad"}):
            self.write("studio.json", data)
            for command in ("status", "check"):
                result = cli("studio", command, self.root, "--json")
                self.assertEqual(result.returncode, 2)
                self.assertNotIn("Traceback", result.stderr)

    def test_replica_json_marks_external_checks(self):
        self.write("studio.json", {"form": "replica"})
        result = cli("studio", "check", self.root, "--json")
        self.assertEqual(result.returncode, 0)
        self.assertTrue(json.loads(result.stdout)["skipped"])

    def test_failed_replace_preserves_config(self):
        cfg = self.write("studio.json", {"title": "旧配置"})
        with patch("os.replace", side_effect=PermissionError("busy")):
            with self.assertRaises(PermissionError):
                studio.save_config(self.root, {"title": "新配置"})
        self.assertEqual(json.loads(cfg.read_text(encoding="utf-8")), {"title": "旧配置"})
        self.assertEqual(list(self.root.iterdir()), [cfg])

    def test_cli_usage(self):
        for tool in ("manifest", "task_ledger", "impact_graph", "novel_index", "measure_ref"):
            with self.subTest(tool=tool):
                self.assertEqual(cli(tool).returncode, 2)
