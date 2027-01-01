"""短视频时间轴、口播预算与独立 CLI 的回归。"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts import short_plan


class TimelineTests(unittest.TestCase):
    def test_spoken_column_is_fallback_only(self):
        script = "## 钩子\n谁动了碗？\n## 分镜\n| 时间 | 画面 | 口播 |\n|---|---|---|\n"
        script += "| 0-3s | 门开了 | " + "一" * 50 + " |"
        result = short_plan.analyze(script, 3)
        self.assertEqual(result["chars"], 50)
        self.assertTrue(any("超出" in issue for issue in result["issues"]))
        self.assertEqual(short_plan.analyze("## 口播\n门开了。\n" + script, 3)["chars"], 3)

    def test_only_time_column_counts(self):
        text = r"""## 钩子
她怎么一直没按快门？
## 口播
0-1s：录音小样
## 分镜表
| 镜号 | 画面 | 时间（秒） | 口播 |
|---|---|---|---|
| 1 | 在 0-2s 内横移 \| 停稳 | 0-3 | 倒数 2-3秒 |
| 2 | 相机落在桌上 | 3s–6s | 这里安静 |
## 音乐节拍
| 0-0.8s | 鼓点 |
"""
        self.assertEqual(short_plan.parse_segments(text), [(0, 3), (3, 6)])
        self.assertEqual(short_plan.analyze(text, 6)["issues"], [])

    def test_legacy_table_and_plain_ranges(self):
        text = "| 0-2s | 1-2s 内转身 |\n2至4秒：停住\n- 4~6S: 定格"
        self.assertEqual(short_plan.parse_segments(text), [(0, 2), (2, 4), (4, 6)])

    def test_headers_are_not_reinterpreted_from_dialogue(self):
        text = """镜号 | 时长 | 时间 | 画面 | 口播
---|---|---|---|---
01 | 2秒 | 0-2秒 | 手指按表 | 时间
02 | 2秒 | 2-4秒 | 表针停下 | 到了
"""
        self.assertEqual(short_plan.parse_segments(text), [(0, 2), (2, 4)])

    def test_marker_and_heading_boundaries(self):
        text = """## 钩子
0-3秒内她说完这句话。
## 分镜
### 场景一
镜头1：0-2s：盯着表针
### 节拍示例
0-1s：鼓点
### 场景二
| **2-4s** | 表针停下 |
"""
        self.assertEqual(short_plan.parse_segments(text), [(0, 2), (2, 4)])
        self.assertEqual(short_plan.parse_segments("0-3秒内她说完这句话。"), [])

    def test_notes_and_examples_are_not_shots(self):
        text = """## 钩子
灯为什么灭了？
## 说明
提示词里写 1-2秒 完成抬手。
## 节拍示例
| 时间 | 动作 |
|---|---|
| 0-0.5s | 亮灯 |
"""
        self.assertEqual(short_plan.parse_segments(text), [])
        self.assertIn("未识别到有效分镜", short_plan.analyze(text)["issues"][0])

    def test_title_containing_beats_does_not_hide_real_storyboard(self):
        text = """# 色彩节拍
## 钩子
看到了吗？
## 分镜
| 时间 | 画面 |
|---|---|
| 0-3s | 全景 |
| 3-6s | 特写 |
### 音乐节拍
0-0.5s：鼓点
"""
        result = short_plan.analyze(text, 6)
        self.assertEqual(result["segments"], 2)
        self.assertEqual(result["issues"], [])
        self.assertEqual(len(list(short_plan.storyboard_rows(text))), 2)

    def test_zero_shots_fails_even_with_valid_hook(self):
        for body in ("", "## 分镜\n待补", "## 分镜\n| 时间 | 画面 |\n|---|---|\n| 零到三 | 门 |"):
            result = short_plan.analyze("## 钩子\n看到了吗？\n" + body)
            self.assertEqual(result["segments"], 0)
            self.assertTrue(any("有效分镜" in s for s in result["issues"]))

    def test_invalid_duration_is_not_silently_removed(self):
        for invalid in ("3-2s", "3-3s"):
            with self.subTest(invalid=invalid):
                text = f"## 钩子\n她来了。\n## 分镜\n| 0-3s | 进门 |\n| {invalid} | 反打 |\n| 3-6s | 静止 |"
                result = short_plan.analyze(text, 6)
                self.assertEqual(result["segments"], 2)
                self.assertEqual(len(result["issues"]), 1)
                self.assertIn("第5行", result["issues"][0])
                self.assertIn(invalid, result["issues"][0])

    def test_separate_overlap_and_gap_with_source_lines(self):
        result = short_plan.analyze("## 钩子\n她来了。\n## 分镜\n0-4s：抬手\n2-5s：停住\n6-8s：收回")
        self.assertEqual(len(result["issues"]), 2)
        for word, line, span in (("重叠", "第5行", "2-4s"), ("断档", "第6行", "5-6s")):
            self.assertTrue(any(all(item in issue for item in (word, line, span))
                                for issue in result["issues"]), result)

    def test_rounding_at_tolerance_and_duration_boundaries(self):
        result = short_plan.analyze("## 钩子\n她来了。\n## 分镜\n0-4.1s：抬手\n4.15-5.65s：停住")
        self.assertEqual(result["issues"], [])


class BudgetTests(unittest.TestCase):
    def test_shot_counts_obey_generation_floor(self):
        for target in (1, 1.5, 2.4, 15, 30, 45, 60, 90):
            for lo, hi in short_plan.budget(target)["shots"].values():
                self.assertLessEqual(lo, hi)
                self.assertLessEqual(hi * short_plan.SHOT_MIN, target)
        shots = short_plan.budget(60)["shots"]
        self.assertEqual(shots, {"hook": (30, 40), "tutorial": (12, 30), "documentary": (8, 20)})
        self.assertEqual(short_plan.budget(45)["chars"], (180, 207))

    def cli(self, *args):
        return subprocess.run([sys.executable, short_plan.__file__, *args], capture_output=True, check=False,
                              text=True, encoding="utf-8", timeout=10)

    def test_project_config_and_cli_override(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            script = root / "03_脚本" / "脚本.md"
            script.parent.mkdir()
            script.write_text("## 钩子\n她来了。\n## 口播\n" + "字" * 20 + "\n## 分镜\n0-3s：推门", encoding="utf-8")
            (root / "studio.json").write_text('{"target_seconds": 3}', encoding="utf-8")
            actual = self.cli("--script", script, "--json")
            self.assertEqual(actual.returncode, 1, actual.stdout)
            self.assertIn("超出", json.loads(actual.stdout)["issues"][0])
            override = self.cli("--script", script, "--target", "5", "--json")
            self.assertEqual(override.returncode, 0, override.stdout)
            self.assertEqual(json.loads(override.stdout)["target"], 5)

    def test_budget_only_json_is_machine_readable(self):
        result = self.cli("--target", "60", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["shots"]["hook"], [30, 40])

    def test_short_config_under_project_and_ambiguous_duplicate(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            script = root / "03_脚本/脚本.md"
            script.parent.mkdir()
            script.write_text("## 钩子\n她来了。\n## 口播\n风停了。\n## 分镜\n0-3s：推门", encoding="utf-8")
            (root / "02_项目").mkdir()
            (root / "02_项目/studio.json").write_text('{"target_seconds": 9}', encoding="utf-8")
            result = self.cli("--script", script, "--json")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["target"], 9)
            (root / "studio.json").write_text('{"target_seconds": 3}', encoding="utf-8")
            result = self.cli("--script", script, "--json")
            self.assertEqual(result.returncode, 2)
            self.assertNotIn("Traceback", result.stderr)

    def test_invalid_target_is_usage_error(self):
        for value in ("0", "-2", "nan", "inf"):
            with self.subTest(value=value):
                result = self.cli("--target", value)
                self.assertEqual(result.returncode, 2)
                self.assertNotIn("Traceback", result.stderr)
