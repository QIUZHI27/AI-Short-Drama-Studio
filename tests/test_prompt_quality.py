"""用可重复的正反例验证实际创作入口、逐镜建议及误报边界。"""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts import lint_prompt as lint
from scripts import short_plan, studio, validate_storyboard

ROOT = Path(__file__).resolve().parents[1]
TABLE = """## 口播
电影感很强，镜头推近。

## 分镜表
| 镜号 | 时间 | 画面 | 口播 | 衔接 | 起始状态 | 结束状态 |
|---|---|---|---|---|---|---|
| A | 0-3s | 中景，手按住碗沿。 | 电影感 | 切入 | 右手垂下 | 右手压碗 |
| B | 3-6s | 特写，水溢出。 | 推近 | 连续 | 左手压碗 | 碗倾斜 |
"""


class PromptQuality(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def run_lint(self, text, mode="--text", line="general", rc=0):
        path = self.root / "分镜 稿.md"
        path.write_text(text, encoding="utf-8-sig")
        cp = subprocess.run([sys.executable, str(ROOT / "scripts/lint_prompt.py"),
                             mode, str(path), "--line", line, "--json"],
                            check=False, capture_output=True, text=True, encoding="utf-8", timeout=15)
        self.assertEqual(cp.returncode, rc, cp.stdout + cp.stderr)
        return json.loads(cp.stdout)

    def test_short_block_next_to_long_block(self):
        result = self.run_lint("## 镜 1\n" + "雨滴沿着碗沿淌下。" * 12 +
                               "\n\n## 镜 2\n电影感，镜头推近。", rc=1)
        self.assertEqual(result["prompts_checked"], 2)
        self.assertEqual({f["rule"] for f in result["findings"]}, {"L01", "L02"})
        for item in result["findings"]:
            self.assertEqual(item["line"], 5)
            self.assertIn("镜 2", item["msg"])
            self.assertTrue(item["fix"])

    def test_general_does_not_force_catwalk(self):
        self.assertEqual(self.run_lint("她迈步上前，手压在信封上。")["findings"], [])
        self.assertIn("L05", {f["rule"] for f in self.run_lint(
            "她迈步上前。", line="walk", rc=1)["findings"]})

    def test_bilingual_boundary(self):
        self.assertEqual(self.run_lint("画质8K，cinematic光线。", rc=1)["summary"]["fail"], 2)
        self.assertEqual(self.run_lint("门牌写着 A48K2。Depict rain.")["findings"], [])

    def test_batch_parser_arguments_do_not_leak_to_next_shot(self):
        parser = lint._parser()
        self.assertIs(parser, lint._parser())
        first = parser.parse_args(["--table", "脚本.md", "--line", "general", "--json"])
        second = parser.parse_args(["--text", "走秀.txt"])
        self.assertTrue(first.json)
        self.assertEqual((second.table, second.line, second.json), (None, None, False))

    def test_camera_and_character_motion(self):
        cases = ["镜头从中近景缓慢推进到大特写。她转身，末态：右肩朝窗。",
                 "她把碗推近桌边，掌心按住碗沿。", "固定机位，禁止摇镜头。",
                 "固定机位，人物后退，茶水升高，雾气升起。",
                 "固定机位，禁止推进，纸条停在桌边。",
                 "机位不动，镜头从中景用2秒变焦推近至特写。"]
        for body in cases:
            with self.subTest(body=body):
                self.assertEqual(lint.check(lint.Prompt("A", body), False), ([], []))
        warnings = self.run_lint("固定机位，镜头从中景向前推进到近景，耗时2秒。")
        self.assertEqual([f["rule"] for f in warnings["findings"]], ["L10"])

    def test_table_scopes_visual_text_and_continuity(self):
        res = self.run_lint(TABLE, "--table")
        self.assertEqual(res["prompts_checked"], 2)
        self.assertEqual([(f["rule"], f["line"]) for f in res["findings"]], [("L11", 8)])
        for text in (TABLE.replace("连续", "跳切"), TABLE.replace("左手", "右手")):
            self.assertEqual(self.run_lint(text, "--table")["findings"], [])
        bad = self.run_lint(TABLE.replace("水溢出", "电影感"), "--table", rc=1)
        self.assertEqual(bad["summary"]["fail"], 1)

    def test_notes_dialogue_and_sample_tables_do_not_leak(self):
        self.assertEqual(self.run_lint("固定机位，碗在画面左侧。{镜头推近也没有电影感。}")["findings"], [])
        source = TABLE.replace("左手", "右手") + "\n## 分镜示例\n| 时间 | 画面 |\n| 0-3s | 8K |\n"
        result = self.run_lint(source, "--table")
        self.assertEqual(result["prompts_checked"], 2)
        self.assertEqual(result["findings"], [])

    def test_table_escaping_and_missing_text(self):
        text = "镜号 | 台词 | 视频提示词\n--- | --- | ---\nA | 电影感\\|推近 | 纸角翘起。\n"
        self.assertEqual(self.run_lint(text, "--table")["findings"], [])
        res = self.run_lint(text.replace("纸角翘起。", "待填"), "--table", rc=1)
        self.assertEqual(res["findings"][0]["rule"], "L00")

    def test_explicit_video_column_must_have_a_prompt(self):
        text = "| 时间 | 画面 | video_prompt |\n|---|---|---|\n| 0-3s | 纸条 | 待填 |"
        self.assertEqual(self.run_lint(text, "--table", rc=1)["findings"][0]["rule"], "L00")
        video = text.replace(" 画面 |", "").replace(" 纸条 |", "").replace("待填", "8K")
        self.assertEqual(self.run_lint(video, "--table", rc=1)["findings"][0]["rule"], "L01")

    def test_grid_uses_only_still_image_rules(self):
        data = {"shots": [{"shot_number": "S09", "prompt_text": "转身，走秀，8K画质，无字幕，无时间码。"}]}
        findings = []
        errors, _, hits = validate_storyboard.check(data, None, findings=findings)
        self.assertEqual(len(errors), 1)
        self.assertEqual(hits.get("C12"), 1)
        self.assertIn("S09", errors[0])
        self.assertTrue(next(f for f in findings if f["rule"] == "C12")["fix"])

    def test_video_prompt_is_optional_and_checked_per_shot(self):
        for value, code in ((None, "L00"), ("", "L00"), ("镜头推近。", "L02"), ("8K", "L01")):
            record = {"shot_number": "K5", "prompt_text": "雨滴，无时间码，无字幕。",
                      "video_prompt": value}
            errors, _, hits = validate_storyboard.check({"shots": [record]}, None)
            self.assertEqual(hits.get(code), 1)
            self.assertIn("K5", errors[0])

    def test_public_examples_are_executable_and_agree(self):
        docs = ROOT / "references"
        board = (docs / "grid-storyboard.md").read_text(encoding="utf-8")
        grid = json.loads(re.search(r"```json\n(.+?)\n```", board, re.DOTALL)[1])
        example = (docs / "prompt-craft.md").read_text(encoding="utf-8")
        prompts = lint.extract_from_table(example)
        self.assertEqual(len(prompts), 4)
        self.assertEqual(short_plan.parse_segments(example), [(0, 2), (2, 4), (4, 6), (6, 8)])
        for row, prompt in zip(grid["shots"], prompts, strict=True):
            self.assertEqual(row["shot_number"], prompt.label)
            self.assertEqual(lint.diagnose(prompt, False), [])
            row["video_prompt"] = prompt.text
        self.assertEqual(grid, validate_storyboard.load(ROOT / "examples/prompt-craft/雨夜茶棚-四镜.json"))
        errors, _, hits = validate_storyboard.check(grid, None, script_scenes=["S1"])
        self.assertEqual(errors, [])
        self.assertEqual(hits, {"C3": 1})
        for file in ("grid-storyboard.md", "agent-prompt.md", "frame-industrial.md"):
            self.assertEqual(list(lint.empty_words((docs / file).read_text(encoding="utf-8"))), [], file)

    def test_real_short_project_only_checks_visual_columns(self):
        for folder in ("03_脚本", "04_分镜"):
            (self.root / folder).mkdir()
        (self.root / "studio.json").write_text('{"schema":3,"form":"short","target_seconds":6}')
        script = self.root / "03_脚本/脚本.md"
        script.write_text(TABLE, encoding="utf-8")
        (self.root / "04_分镜/补镜.md").write_text(TABLE.replace("水溢出", "8K"), encoding="utf-8")
        serial = studio.run_check(self.root, jobs=1)
        self.assertEqual(serial, studio.run_check(self.root, jobs=2))
        rows = [r for r in serial["results"] if r["name"].startswith("lint_prompt ")]
        self.assertEqual(len(rows), 2)
        self.assertEqual(sum(not r["ok"] for r in rows), 1)
        self.assertTrue(any("补镜" in r["name"] and r["exit"] == 1 for r in rows))
        timeline = next(r for r in serial["results"] if r["name"].startswith("short_plan "))
        self.assertEqual(timeline["exit"], 1)
        self.assertTrue(any("钩子" in f["msg"] for f in timeline["findings"]))

    def test_malformed_child_diagnostics_cannot_pass(self):
        for bad in ([None], [{"level": "FAIL", "msg": "内容不合格"}]):
            row = studio._child_result("子检查", ["--json"], 0, json.dumps(
                {"ok": True, "findings": bad}), "")
            self.assertEqual(row["exit"], 4)

    def test_drama_table_does_not_treat_speech_as_camera_commands(self):
        shutil.copytree(ROOT / "examples/demo-v3", self.root, dirs_exist_ok=True)
        prompts = self.root / "08_提示词/第1集"
        prompts.mkdir(parents=True, exist_ok=True)
        (prompts / "两镜.md").write_text(TABLE, encoding="utf-8")
        rows = studio.run_check(self.root)["results"]
        result = next(r for r in rows if "两镜.md" in r["name"])
        self.assertTrue(result["ok"])
        self.assertEqual([f["rule"] for f in result["findings"]], ["L11"])

    def test_drama_txt_and_legacy_script_separation(self):
        shutil.copytree(ROOT / "examples/demo-v3", self.root, dirs_exist_ok=True)
        prompts = self.root / "08_提示词/第1集"
        prompts.mkdir(parents=True, exist_ok=True)
        (prompts / "A.txt").write_text("镜头推近。", encoding="utf-8")
        rows = studio.run_check(self.root)["results"]
        self.assertTrue(any("A.txt" in r["name"] and r["exit"] == 1 for r in rows))
        self.assertTrue(any("A.txt" in p for p in studio.collect(self.root)["episodes_detail"][0]["prompts"]))
        (self.root / "第1集").mkdir()
        (self.root / "第1集/剧本.md").write_text("男：电影感。", encoding="utf-8")
        cfg = {"form": "drama", "schema": 2}
        self.assertFalse(any(r["name"].startswith("lint_prompt ")
                             for r in studio.run_check(self.root, cfg=cfg)["results"]))
