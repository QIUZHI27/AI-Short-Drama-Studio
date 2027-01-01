"""从 route 到用户真正打开的目录，用隔离作品验证接力，不提交生成任务。"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts import dual_review, review_ledger, studio, task_ledger


class FlowCase(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.base = Path(work.name).resolve()
        self.root = self.base / "新片 A&B's 测试"
        self.other = self.base / "另一个目录"
        self.other.mkdir()

    def call(self, *args, code=0):
        proc = subprocess.run([sys.executable, "-B", str(studio.HERE / "studio.py"), *args],
                              cwd=self.other, capture_output=True, encoding="utf-8", timeout=45, check=False)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(proc.returncode, code, proc.stderr + proc.stdout)
        return proc.stdout

    def plan(self, text):
        return studio.route_request(text, self.root)

    def snapshot(self):
        return {p.relative_to(self.root): p.read_bytes() if p.is_file() else None
                for p in self.root.rglob("*")}

    def put(self, relative, body=""):
        target = self.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
        return target


class FirstRun(FlowCase):
    def test_intent_boundaries_for_inspection_and_creation(self):
        for q in ("做一条一分半的开箱视频", "一分二十秒的短片",
                  "请给我看一下短视频的检查结果", "帮我查账，不要生成"):
            self.assertEqual(self.plan(q)["action"], "clarify", q)
        for q in ("拍一条讲装修进度的30秒短视频", "拍30秒短片，0-3秒是开头", "做一条半分钟口播"):
            self.assertEqual(self.plan(q)["prepare"][-2:], ["--target", "30.0"])
        self.assertEqual(self.plan("剪一条三十秒半的短视频")["prepare"][-1], "30.5")
        self.call("init", self.root, "--form", "short", "--target", "18", "--profile", "commerce")
        for q in ("可以发了吗", "帮我查发布授权"):
            plan = self.plan(q)
            self.assertEqual(plan["command"][-3:], ["--stage", "release", "--json"])
            self.assertEqual(plan["entry"], "commerce.py check")
            self.assertTrue(plan["read_only"])
        self.assertFalse(self.plan("查看看板")["board"]["exists"])
        self.call("board", self.root)
        self.assertTrue(self.plan("查看看板")["board"]["exists"])

    def test_duration_and_episode_count_follow_natural_language(self):
        for text, flag, value in (
            ("做一部十二集短剧，每集三十秒", "--episodes", "12"),
            ("做两集漫剧", "--episodes", "2"),
            ("一条三十五秒的口播", "--target", "35.0"),
            ("拍一条半分钟短视频", "--target", "30.0"),
            ("做一分钟的商品展示短片", "--target", "60.0"),
            ("30.5秒的口播", "--target", "30.5"),
        ):
            with self.subTest(text=text):
                argv = self.plan(text)["prepare"]
                self.assertEqual(argv[argv.index(flag) + 1], value)
        for text, flag in (("做一条15到30秒短视频", "--target"), ("十五到三十秒短视频", "--target"),
                           ("做三到五集短剧", "--episodes"), ("做15至30秒带货视频", "--target")):
            with self.subTest(text=text):
                self.assertEqual(studio.route_request(text)["next_step"], "ask_root")
                self.assertNotIn(flag, self.plan(text)["prepare"])
                self.assertIn("before_init", self.plan(text))
        for text in ("一条九十秒短视频", "做一条零秒口播", "拍一条一分二十秒短片", "做零集短剧"):
            with self.subTest(text=text):
                self.assertEqual(self.plan(text)["action"], "clarify")
        self.assertNotIn("init_if_requested", self.plan("改第十二集的剧本"))
        self.assertFalse(self.root.exists())

    def test_inspect_intents_are_executable_and_do_not_write_or_create(self):
        self.assertEqual(self.plan("只看短剧进度")["action"], "clarify")
        self.assertFalse(self.root.exists())
        self.call("init", self.root, "--episodes", "2")
        before = self.snapshot()
        for text, expected in (
            ("只看进度", ("studio.py", "status")),
            ("第2集做到哪了", ("studio.py", "status")),
            ("已有成片，先检查，不要生成", ("studio.py", "check")),
            ("还有哪些镜头没审", ("review_ledger.py", "gate")),
            ("哪些任务还没回执", ("task_ledger.py", "recover")),
            ("定稿前联合验收", ("studio.py", "check")),
        ):
            with self.subTest(text=text):
                plan = self.plan(text)
                self.assertTrue(plan["read_only"])
                self.assertNotIn("init_if_requested", plan)
                argv = plan["command"]
                self.assertEqual((Path(argv[1]).name, argv[2]), expected)
                self.assertEqual("--require-review" in argv, "联合验收" in text)
                proc = subprocess.run(argv, cwd=self.other, capture_output=True, timeout=45, check=False)
                self.assertIn(proc.returncode, (0, 1), proc.stderr)
                data = json.loads(proc.stdout)
                if "第2集" in text:
                    self.assertEqual(data["guide"]["episode"], 2)
        self.assertEqual(before, self.snapshot())
        self.assertEqual(self.plan("只做第2集的分镜")["stage"], "storyboard")
        self.assertEqual(self.plan("不要检查，继续写剧本")["stage"], "script")
        self.assertEqual(self.plan("不要只看进度，重写第2集剧本")["mode"], "revise")

    def test_reopen_preserves_duration_and_does_not_mix_layouts(self):
        self.call("init", self.root, "--form", "short", "--target", "30")
        self.put("03_脚本/脚本.md", "# 主题\n## 钩子\n来看看。\n")
        before = self.snapshot()
        msg = self.call("init", self.root, "--form", "short")
        self.assertIn("30 秒", msg)
        self.assertNotIn("60s", msg)
        self.assertNotIn("python studio.py status .", msg)
        self.assertIn("01_资产", msg)
        self.assertEqual(before, self.snapshot())
        old = self.base / "旧作"
        (old / "第2集/分镜").mkdir(parents=True)
        self.assertIn("旧", self.call("init", old))
        self.assertEqual(list(old.iterdir()), [old / "第2集"])


class Handoff(FlowCase):
    def test_broken_episode_record_does_not_hide_other_episodes(self):
        self.call("init", self.root, "--episodes", "2")
        self.put("07_分镜/第1集/_ledger.json", json.dumps({
            "kind": "episode_ledger", "episodes": [{"shots": [{"gate": {"decision": "pending"}}]}]}))
        malformed = [[], [None], [{"shots": [None]}], [{"shots": [{"gate": {"decision": []}}]}]]
        for records in malformed:
            file = self.put("07_分镜/第2集/_ledger.json", json.dumps({"kind": "episode_ledger", "episodes": records}))
            before = self.snapshot()
            info = studio.collect(self.root)
            self.assertIn("待审 1", info["stages"][8]["detail"])
            self.assertIn("第2集/_ledger.json", info["warnings"][0])
            self.assertIn("第2集/_ledger.json", studio.render_board(info))
            proc = subprocess.run([sys.executable, "-B", studio.HERE / "ledger_check.py", file, "--json"],
                                  cwd=self.other, check=False, capture_output=True, timeout=10)
            self.assertEqual(proc.returncode, 1)
            self.assertFalse(json.loads(proc.stdout)["ok"])
            self.assertEqual(before, self.snapshot())

    def test_time_warnings_only_compare_related_files_from_the_same_episode(self):
        self.call("init", self.root, "--episodes", "2")
        def stamp(path, offset):
            ts = 1700000000 + offset
            os.utime(path, (ts, ts))

        board = self.put("07_分镜/第1集/sb.json", "{}")
        stamp(board, 10)
        stamp(self.put("07_分镜/第1集/视频段/1.mp4"), 20)
        stamp(self.put("07_分镜/第2集/sb.json", "{}"), 30)
        stamp(self.put("07_分镜/第1集/_manifest.json", "{}"), 40)
        self.assertEqual(studio.collect(self.root)["warnings"], [])
        stamp(board, 21)
        warning, = studio.collect(self.root)["warnings"]
        self.assertIn("第1集", warning)
        self.assertNotIn("第2集", warning)
        stamp(self.put("04_剧本/第1集/剧本.md", "# 第1集\n## 钩子\n来信。"), 42)
        self.assertIn("稿件最新改动", studio.collect(self.root)["warnings"][0])

    def test_in_progress_episode_before_unstarted_or_finished(self):
        self.call("init", self.root, "--episodes", "4")
        self.put("07_分镜/第1集/成片/01.mp4")
        self.put("04_剧本/第3集/剧本.md", "# 第3集\n## 钩子\n回来了。")
        info = studio.collect(self.root)
        self.assertEqual(info["guide"]["episode"], 3)
        self.assertEqual(info["guide"]["target"], "05_资产")
        self.put("05_资产/甲.png")
        self.assertEqual(studio.collect(self.root)["guide"]["target"], "07_分镜/第3集/sb.json")
        self.put("07_分镜/第3集/定稿.json", "{}")
        before = self.snapshot()
        focus = studio.collect(self.root)["guide"]
        self.assertEqual((focus["target"], focus["kind"]), ("07_分镜/第3集/定稿.json", "check"))
        self.assertIn(focus["target"], self.call("status", self.root, "--brief"))
        for ep, kind, target in [(1, "review", "07_分镜/第1集/成片"), (2, "work", "04_剧本/第2集/剧本.md")]:
            data = json.loads(self.call("status", self.root, "--episode", str(ep), "--json"))
            self.assertEqual(data["focus_episode"], ep)
            self.assertEqual((data["guide"]["kind"], data["guide"]["target"]), (kind, target))
            if ep == 1:
                self.assertIn("--require-review", data["guide"]["argv"])
        invalid = json.loads(self.call("status", self.root, "--episode", "5", "--json", code=2))
        self.assertIn("1、2、3、4", invalid["error"])
        self.assertEqual(before, self.snapshot())

    def test_legacy_projects_and_final_only(self):
        self.put("第8集/成片/已有.mp4")
        info = studio.collect(self.root)
        self.assertIsNone(info["next"])
        self.assertEqual(info["guide"]["kind"], "review")
        self.assertEqual(info["guide"]["target"], "第8集/成片")
        self.assertNotIn("十段产物齐备", self.call("status", self.root))
        other = self.base / "legacy"
        (other / "02_script/第2集").mkdir(parents=True)
        (other / "05_shots/第2集").mkdir(parents=True)
        (other / "05_shots/第2集/shot.json").write_text("{}", encoding="utf-8")
        step = studio.collect(other)["guide"]
        self.assertEqual(step["target"], "05_shots/第2集/shot.json")
        self.assertIn("旧布局", self.call("init", other))
        self.assertFalse((other / "04_剧本").exists())

    def test_short_publish_and_commerce_never_authorize(self):
        self.call("init", self.root, "--form", "short", "--target", "18")
        self.put("04_分镜/成片/已有.mp4")
        self.assertEqual(studio.collect(self.root)["guide"]["target"], "04_分镜/成片")
        self.put("05_最终成片/本片.mp4", "master")
        self.assertEqual(studio.collect(self.root)["guide"]["target"], "04_分镜")
        (self.root / "04_分镜/成片/已有.mp4").unlink()
        self.assertEqual(studio.collect(self.root)["guide"]["target"], "06_发布")
        self.put("06_发布/封面.png")
        self.assertEqual(studio.collect(self.root)["guide"]["kind"], "review")
        self.call("status", self.root, "--episode", "1", code=2)
        shop = self.base / "电商"
        self.call("init", shop, "--form", "short", "--profile", "commerce", "--target", "18")
        step = studio.collect(shop)["guide"]
        self.assertEqual(step["target"], "02_项目/commerce/product.json")
        self.assertEqual(step["argv"][-2:], ["--stage", "script"])
        self.assertNotIn("approve", step["argv"])

    def test_short_project_keeps_the_root_clear(self):
        self.call("init", self.root, "--form", "short", "--target", "25")
        self.call("board", self.root)
        project = self.root / "02_项目"
        self.assertTrue((project / "studio.json").is_file())
        self.assertTrue((project / ".studio/board.html").is_file())
        self.assertTrue((self.root / "03_脚本/提示词").is_dir())
        self.assertEqual(review_ledger.ledger_path(self.root), project / "_review_ledger.jsonl")
        ledger = str(studio.HERE / "task_ledger.py")
        submit = [sys.executable, "-B", ledger, "submit", str(self.root), "--unit", "本片", "--shot", "S1"]
        subprocess.run(submit, capture_output=True, check=True)
        self.assertTrue((project / "._tasks.jsonl.lock").is_file())
        self.assertEqual(studio.collect(self.root)["guide"]["target"], "02_项目/_tasks.jsonl")
        self.assertEqual({p.name for p in self.root.iterdir()}, set(studio.SHORT_TOP_DIRS))
        self.assertTrue(all(p.is_dir() for p in self.root.iterdir()))
        # 根部与分类目录有两本账时，不能向任一边追加。
        self.put("_tasks.jsonl", "{}\n")
        before = self.snapshot()
        self.assertNotEqual(subprocess.run(submit, capture_output=True).returncode, 0)
        self.assertEqual(self.snapshot(), before)

    def test_missing_short_directories_do_not_split_records_or_promote_a_preview(self):
        self.call("init", self.root, "--form", "short")
        self.put("04_分镜/成片/试看.mp4", "excerpt")
        self.put("06_发布/文案.md", "copy")
        (self.root / "05_最终成片").rmdir()
        info = studio.collect(self.root)
        self.assertEqual(info["stages"][-1]["done"], 0)
        self.assertEqual(info["guide"]["target"], "04_分镜/成片")
        path = self.put("02_项目/_tasks.jsonl")
        (self.root / "02_项目/studio.json").unlink()
        (self.root / "03_脚本").rename(self.root / "待恢复")
        self.assertEqual(task_ledger.ledger_path(self.root), path)

    def test_short_delivery_is_unique_and_separate_from_review_cuts(self):
        self.call("init", self.root, "--form", "short")
        shots = self.root / "04_分镜"
        preview = self.put("04_分镜/成片/复看.mp4", "excerpt")
        self.put("06_发布/文案.md", "copy")
        self.assertEqual(dual_review.collect(shots)["whole"], [preview])
        self.assertEqual(studio.collect(self.root)["stages"][-1]["done"], 0)
        master = self.put("05_最终成片/全片.mp4", "approved")
        # 旧交付与新候选同时在场且内容不同时，须明确选择送审版。
        self.assertEqual(dual_review.collect(shots)["whole"], [])
        self.assertFalse(dual_review.collect(shots)["ready"])
        preview.unlink()
        self.assertEqual(dual_review.collect(shots)["whole"], [master])
        info = studio.collect(self.root)
        self.assertEqual(info["episodes_detail"][0]["delivery"], "05_最终成片/全片.mp4")
        self.assertEqual(info["guide"]["target"], "05_最终成片")
        self.assertEqual(info["stages"][-1]["done"], 1)
        for invalid in ("旧版.mp4", "复看.html", "字幕.srt"):
            extra = self.put("05_最终成片/" + invalid, "extra")
            with self.assertRaisesRegex(ValueError, "只放一份"):
                studio.collect(self.root)
            with self.assertRaisesRegex(ValueError, "只放一份"):
                studio.run_check(self.root)
            extra.unlink()
        master.write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "只放一份"):
            dual_review.collect(shots)

    def test_old_short_keeps_config_ledgers_and_paths(self):
        for folder in ("01_资产", "02_项目", "03_脚本", "04_分镜", "05_发布", "06_云端AI key"):
            (self.root / folder).mkdir(parents=True)
        self.put("studio.json", '{"schema":3,"form":"short","target_seconds":12}')
        self.put("最终成片/原片.mp4", "approved")
        self.put("_tasks.jsonl")
        self.put("_review_ledger.jsonl")
        before = self.snapshot()
        self.call("init", self.root, "--form", "short")
        self.assertEqual(studio.collect(self.root)["guide"]["target"], "05_发布")
        self.assertEqual(dual_review.collect(self.root / "04_分镜")["whole"], [self.root / "最终成片/原片.mp4"])
        self.assertEqual(review_ledger.ledger_path(self.root), self.root / "_review_ledger.jsonl")
        self.assertEqual(task_ledger.ledger_path(self.root), self.root / "_tasks.jsonl")
        self.assertEqual(self.snapshot(), before)
        (self.root / "05_最终成片").mkdir()
        with self.assertRaisesRegex(ValueError, "同时存在"):
            studio.collect(self.root)

    def test_recover_does_not_trigger_resubmission(self):
        self.call("init", self.root)
        ledger = str(studio.HERE / "task_ledger.py")
        submit = [sys.executable, "-B", ledger, "submit", str(self.root), "--unit", "第1集", "--shot", "S1"]
        subprocess.run(submit, capture_output=True, check=True)
        before = self.snapshot()
        step = studio.collect(self.root)["guide"]
        self.assertEqual(step["kind"], "recover")
        output = subprocess.check_output(step["argv"], cwd=self.other).decode("utf-8")
        self.assertIn("S1", output)
        self.assertEqual(before, self.snapshot())
        with (self.root / "02_项目文档/_tasks.jsonl").open("a", encoding="utf-8") as f:
            f.write("{\n")
        self.assertIn("记录异常", self.call("status", self.root, "--brief"))


class ReplicaFlow(FlowCase):
    def fixture(self):
        self.put("00_输入/原片.mp4")
        self.put("project.json", json.dumps({"cuts_reviewed": True, "status": "stage1_approved"}))
        self.put("01_切片/片段预览.html")
        self.put("01_切片/source24.mp4")
        self.put("04_审核/一采成片.mp4")
        self.put("04_审核/双轨审核.html")
        rows = []
        for n in ("1", "2"):
            self.put(f"01_切片/{n}.mp4")
            self.put(f"02_提示词/{n}.txt")
            self.put(f"03_一采/{n}.mp4")
            rows.append({"path": f"01_切片/{n}.mp4", "label": n})
        self.put("分析/剪切/cuts.json", json.dumps({"segments": rows}))

    def test_cuts_safety_and_old_preview(self):
        self.fixture()
        self.put("project.json", "{}")
        data = json.loads(self.call("status", self.root, "--json"))
        self.assertEqual((data["segments"], data["guide"]["target"]), (2, "01_切片/片段预览.html"))
        self.put("project.json", '{"cuts_reviewed":true}')
        data = studio.collect(self.root)
        self.assertEqual(data["guide"]["stage"], "dualtrack")
        self.assertNotIn("approve", data["guide"]["argv"])
        self.put("project.json", "[]")
        self.assertEqual(studio.collect(self.root)["guide"]["target"], "project.json")
        self.put("project.json", '{"cuts_reviewed":true}')
        for body in ('{"segments":[null]}', '{"segments":[{"path":"旧片.mp4"}]}', "{"):
            self.put("分析/剪切/cuts.json", body)
            data = studio.collect(self.root)
            self.assertFalse(data["steps"][0]["done"])
            self.assertEqual(data["guide"]["target"], "分析/剪切/cuts.json")

    def test_count_only_current_batch_and_unique_attempts(self):
        self.fixture()
        self.put("06_二采/片段/1.mp4")
        self.put("06_二采/1.mp4")
        self.put("06_二采/二采成片.part.mp4")
        self.assertEqual(studio.collect(self.root)["next"]["key"], "pass2")
        self.put("06_二采/片段/2.mp4")
        self.assertEqual(studio.collect(self.root)["next"]["key"], "assemble2")
        self.put("06_二采/二采成片.mp4")
        self.assertIsNone(studio.collect(self.root)["next"])
        batch = "a" * 64
        self.put("06_二采/当前批次.json", json.dumps({"batch_id": batch}))
        folder = "06_二采/批次/" + batch[:20]
        self.assertEqual(studio.collect(self.root)["guide"]["kind"], "repair")
        jobs = {"1": {"status": "complete", "output": "1.v002.mp4"}, "2": {"status": "running"}}
        for p in ("1.v001", "1.v002", "2.v001"):
            self.put(f"{folder}/片段/{p}.mp4")
        self.put(f"{folder}/batch.json", json.dumps({"jobs": jobs}))
        info = studio.collect(self.root)
        self.assertEqual(info["steps"][5]["detail"], "1/2 段")
        self.assertFalse(info["steps"][6]["done"])
        jobs["2"] = {"status": "complete", "output": "2.v001.mp4"}
        self.put(f"{folder}/二采成片.mp4")
        self.put(f"{folder}/batch.json", json.dumps({"jobs": jobs, "final": {"path": "二采成片.mp4"}}))
        self.assertEqual(studio.collect(self.root)["guide"]["target"], f"{folder}/二采成片.mp4")


class Repair(FlowCase):
    def test_episode_check_does_not_claim_project_acceptance(self):
        shutil.copytree(studio.HERE.parent / "examples/demo-v3", self.root, ignore=shutil.ignore_patterns(".studio"))
        self.call("init", self.root, "--episodes", "2")
        route = self.plan("只检查第1集的剧本和分镜")
        self.assertIn("--episode", route["command"])
        result = json.loads(subprocess.check_output(route["command"], cwd=self.other))
        self.assertTrue(result["ok"])
        self.assertEqual((result["scope"], result["episode"]), ("episode_with_project_checks", 1))
        self.assertEqual(result["repair"]["argv"][-2:], ["--episode", "1"])
        self.assertFalse(studio.run_check(self.root)["ok"])
        self.put("04_剧本/第2集/剧本.md", "# 第2集\n## 钩子\n@黑猫 停下脚步。")
        bad = studio.run_check(self.root, episode=1, incremental=True)
        self.assertEqual(bad["repair"]["items"][0]["target"], "04_剧本/第2集/剧本.md")
        self.assertFalse(bad["ok"])
        for opts in (("--episode", "0"), ("--episode", "2", "--require-review")):
            self.assertFalse(json.loads(self.call("check", self.root, *opts, "--json", code=2))["ok"])

    def test_summary_preserves_findings_and_identifies_source_line(self):
        shutil.copytree(studio.HERE.parent / "examples/demo-v3", self.root, ignore=shutil.ignore_patterns(".studio"))
        script = self.root / "04_剧本/第1集/剧本.md"
        original = script.read_text(encoding="utf-8")
        broken = original + "\n@待采花瓶 出现在门口。\n"
        script.write_text(broken, encoding="utf-8")
        before = self.snapshot()
        report = json.loads(self.call("check", self.root, "--json", code=1))
        plan = report["repair"]
        first = plan["items"][0]
        self.assertEqual((first["level"], first["tool"], first["target"], first["line"]),
                         ("FAIL", "check_refs", "04_剧本/第1集/剧本.md", len(broken.splitlines())))
        self.assertIn("待采花瓶", report["results"][first["index"]]["findings"][0]["msg"])
        self.assertIn("先修", self.call("check", self.root, "--brief", code=1))
        self.assertEqual(before, self.snapshot())
        script.write_text(original, encoding="utf-8")
        retried = subprocess.run(plan["argv"], capture_output=True, cwd=self.other, check=False)
        self.assertEqual(retried.returncode, 0, retried.stdout)
        self.assertIn("3/3 项通过", retried.stdout.decode("utf-8"))
        self.assertEqual(studio.run_check(self.root)["repair"]["warning_count"], 2)

    def test_joint_check_and_media_reports_survive_retry(self):
        self.call("init", self.root, "--episodes", "2")
        media_id = "1" * 64
        report = studio.run_check(self.root, require_review=True, media_reports=[media_id, media_id])
        self.assertFalse(report["ok"])
        plan = report["repair"]
        self.assertEqual(plan["argv"][-3:], ["--require-review", "--media-report", media_id])
        self.assertEqual(plan["items"][0]["tool"], "check_script")
        self.assertEqual(plan["items"][0]["rule"], "S3")
        self.assertEqual(len([i for i in plan["items"] if i["level"] == "FAIL"]), report["summary"]["failed"])
        self.assertIn("review_ledger", [i["tool"] for i in plan["items"]])
        self.assertIn("media_qc", [i["tool"] for i in plan["items"]])
        self.put("04_剧本/第1集/剧本.md", "# 第1集\n## 钩子\n门铃突然响起。\n## 收尾\n门外的包裹消失了。")
        retried = studio.run_check(self.root)
        self.assertEqual([r["target"] for r in retried["repair"]["items"] if r["tool"] == "check_script"
                          and r["level"] == "FAIL"], ["04_剧本/第2集/剧本.md"])

    def test_damaged_or_missing_project_returns_json_without_reinitialization(self):
        for op in ("status", "check"):
            self.assertFalse(json.loads(self.call(op, self.root, "--json", code=2))["ok"])
        self.put("studio.json", "{")
        for op in ("status", "check"):
            self.assertIn("studio.json", json.loads(self.call(op, self.root, "--json", code=2))["error"])
        self.assertEqual(self.snapshot(), {Path("studio.json"): b"{"})


class Board(FlowCase):
    def test_repeated_problems_are_grouped_and_filterable(self):
        self.call("init", self.root, "--episodes", "3")
        self.put("04_剧本/第1集/剧本.md", "# 第1集\n## 钩子\n来信。\n## 收尾\n门开了。")
        self.call("board", self.root, "--check", code=1)
        page = (self.root / "02_项目文档/.studio/board.html").read_text(encoding="utf-8")
        self.assertIn('for="show-repair">待修 2', page)
        self.assertIn('class="ep empty repair" id="ep-2"', page)
        self.assertEqual(page.count("待修 · 剧本结构 S3"), 1)
        self.assertIn("04_剧本/第2集/剧本.md<br>04_剧本/第3集/剧本.md", page)
        anchor, = re.findall(r'<li id="(issue-\d+)" tabindex="-1"><b class="attention">待修 · 剧本结构 S3', page)
        self.assertEqual(page.count(f'href="#{anchor}"'), 3)  # 首项建议和两集回链
        self.assertTrue(all(f'href="#ep-{n}"' in page for n in (2, 3)))
        self.assertIn('href="#episodes">取消定位', page)
        self.assertIn('<textarea readonly', page)

    def test_long_board_jumps_and_collapses_repeated_locations_without_js(self):
        self.call("init", self.root, "--episodes", "12")
        self.call("board", self.root, "--check", code=1)
        page = (self.root / "02_项目文档/.studio/board.html").read_text(encoding="utf-8")
        self.assertNotIn("<script", page)
        self.assertIn("跳至指定集", page)
        self.assertIn("查看 12 个位置", page)
        ids = re.findall(r'\bid="([^"]+)"', page)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(set(re.findall(r'href="#([^"]+)"', page)) <= set(ids))
        self.assertEqual(page.count('id="ep-12"'), 1)

    def test_board_failure_is_visible_and_atomic_recheck_uses_current_files(self):
        shutil.copytree(studio.HERE.parent / "examples/demo-v3", self.root, ignore=shutil.ignore_patterns(".studio"))
        src = self.root / "04_剧本/第1集/剧本.md"
        original = src.read_text(encoding="utf-8")
        src.write_text(original + "\n@断链道具 私有台词不可见\n", encoding="utf-8")
        out = self.other / "分享 看板.html"
        before = self.snapshot()
        self.call("board", self.root, "--out", out, "--check", code=1)
        page = out.read_text(encoding="utf-8")
        for expected in ("先修", "素材引用", "04_剧本/第1集/剧本.md", "第 " + str(len(original.splitlines()) + 2) + " 行"):
            self.assertIn(expected, page)
        for forbidden in (str(self.base), str(studio.HERE), "私有台词不可见", "断链道具", "file://", "<script"):
            self.assertNotIn(forbidden, page)
        self.assertEqual(before, self.snapshot())
        src.write_text(original, encoding="utf-8")
        self.call("board", self.root, "--out", out, "--check")
        page = out.read_text(encoding="utf-8")
        self.assertIn("3/3 项通过", page)
        self.assertNotIn("先修", page)
        self.assertIn("2 条提醒", page)
        self.assertEqual(list(self.other.iterdir()), [out])
        self.call("board", self.root, "--out", out, "--require-review", code=1)
        self.assertIn("逐镜验收", out.read_text(encoding="utf-8"))

    def test_replica_never_confuses_file_progress_with_acceptance(self):
        self.put("00_输入/原片.mp4")
        self.put("01_切片/1.mp4")
        self.put("project.json", json.dumps({"source": "D:/private/client.mp4", "id": "<title>"}))
        self.call("board", self.root, "--check")
        page = self.root / ".studio/board.html"
        html = page.read_text(encoding="utf-8")
        self.assertEqual(html.count('class="st '), 7)
        for text in ("切镜", "一采接缝", "双轨审核", "二采接缝", "外部审核", "审核切片", "&lt;title&gt;"):
            self.assertIn(text, html)
        for text in ("client.mp4", "全部通过", " --require-review", "accept-cuts", "approve", "剧本融合"):
            self.assertNotIn(text, html)
        self.call("board", self.root, "--require-review", code=2)
        self.assertEqual(page.read_text(encoding="utf-8"), html)

    def test_default_snapshot_and_safe_output(self):
        self.call("init", self.root, "--episodes", "3", "--title", '剧名</title><script>1</script>')
        self.call("board", self.root)
        out = self.root / "02_项目文档/.studio/board.html"
        html = out.read_text(encoding="utf-8")
        for key in ("本次未机检", "写一句话梗概", "第3集", "&lt;script&gt;", 'id="episodes"'):
            self.assertIn(key, html)
        self.assertNotIn("<script>", html)
        self.assertNotIn(str(self.root), html)
        self.call("board", self.root)
        before = self.snapshot()
        self.call("board", self.root, "--out", self.root / "studio.json", code=2)
        self.assertEqual(before, self.snapshot())
        foreign = self.put("04_审核/双轨审核.html", "保留已有页面")
        self.call("board", self.root, "--out", foreign, code=2)
        self.assertEqual(foreign.read_text(encoding="utf-8"), "保留已有页面")
