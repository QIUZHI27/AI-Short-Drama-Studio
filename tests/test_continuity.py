"""连续性台账用手工状态验证，不读取实际媒体。"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import continuity as c

COAT = "character.林.outfit"
INJURY = "character.林.injury"
HOLDER = "prop.钥匙.holder"
HAND = "prop.钥匙.hand"
AXIS = "camera.axis"


def shot(number, state, **options):
    return {"unit": "第1集", "shot": str(number), "scene": "门厅", "entry": state,
            "exit": dict(state), **options}


class ContinuityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.file = self.root / c.NAME

    def save(self, *shots):
        self.file.write_text(json.dumps({"version": 1, "shots": shots}, ensure_ascii=False), encoding="utf-8-sig")

    def rules(self, *shots):
        self.save(*shots)
        return [f["rule"] for f in c.check(self.root)["findings"]]

    def cli(self, *args, code=0):
        result = subprocess.run([sys.executable, "-B", "-S", "-X", "utf8", c.__file__, *args],
                                capture_output=True, encoding="utf-8", timeout=20, check=False)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertFalse(result.stderr)
        return result.stdout

    def test_cli_contract_with_no_args_selftest_and_missing_file(self):
        self.assertIn("check", self.cli(code=2))
        self.assertIn("PASS", self.cli("--selftest"))
        report = json.loads(self.cli("check", self.root, "--json", code=1))
        self.assertFalse(report["ok"])
        self.assertEqual(report["summary"]["fail"], 1)
        self.assertEqual(set(report["findings"][0]), {"level", "rule", "file", "line", "msg", "fix"})
        self.assertNotIn(str(self.root), str(report))
        self.assertFalse(self.file.exists())

    def test_cross_episode_change_points_to_last_visible_field_not_last_row(self):
        first = shot(8, {COAT: "白色", INJURY: "擦伤"}, exit={COAT: "黑色", INJURY: "擦伤"},
                     events={COAT: "穿上黑斗篷"})
        hidden = shot(4, {"scene.light": "暗灯"})
        partial = shot(5, {INJURY: "擦伤"})
        last = shot(1, {COAT: "白色", INJURY: "已包扎"}, scene="山顶", unit="第2集")
        self.save(first, hidden, partial, last)
        results = c.check(self.root)
        self.assertEqual(results["summary"]["fail"], 2)
        issues = {f["field"]: f for f in results["findings"]}
        self.assertEqual(issues[INJURY]["previous"], "第1集/5")
        issue = issues[COAT]
        self.assertEqual((issue["rule"], issue["previous"], issue["shot"]), ("CT3", "第1集/8", "第2集/1"))
        self.assertEqual((issue["before"], issue["after"]), ("黑色", "白色"))
        for text in ("第1集/8", "第2集/1", COAT, "黑色", "白色"):
            self.assertIn(text, issue["msg"])
        self.assertIn("jumps", issue["fix"])
        last["jumps"] = {COAT: "次日换回白色"}
        self.assertEqual(self.rules(first, hidden, partial, last), ["CT3"])
        last["jumps"][INJURY] = "省略了急救过程"
        self.save(first, hidden, partial, last)
        report = c.check(self.root)
        self.assertTrue(report["ok"])
        self.assertEqual(report["summary"]["jumps"], 2)
        self.assertEqual({k["field"]: k["reason"] for k in report["intentional"]}, last["jumps"])

    def test_track_scene_scope_and_return_to_same_space(self):
        position = "character.林.screen"
        start = shot(1, {COAT: "白", position: "left", AXIS: "北", "scene.weather": "雨"})
        cut = shot(2, {COAT: "白", position: "right", AXIS: "南", "scene.weather": "晴"}, scene="山上")
        memory = shot(3, {COAT: "青", position: "right", AXIS: "南"}, track="童年")
        back = shot(4, start["exit"])
        self.assertEqual(self.rules(start, cut, memory, back), [])
        self.save(start, cut, memory, shot(4, cut["entry"]))
        findings = c.check(self.root)["findings"]
        self.assertEqual({f["field"] for f in findings}, {position, AXIS, "scene.weather"})
        self.assertEqual({f["previous"] for f in findings}, {"第1集/1"})
        self.assertEqual(self.rules(start, memory, shot(5, {COAT: "白"}, track="童年")), ["CT3"])

    def test_entry_event_exit_have_distinct_justifications(self):
        a = shot(1, {COAT: "白"})
        b = shot(2, {COAT: "青"}, exit={COAT: "黑"})
        self.assertEqual(self.rules(a, b), ["CT3", "CT4"])
        b["jumps"] = {COAT: "数日后换装"}
        self.assertEqual(self.rules(a, b), ["CT4"])
        b["events"] = {COAT: "穿上斗篷"}
        self.assertEqual(self.rules(a, b), [])
        b["events"][INJURY] = "误填了另一个镜头的动作"
        self.assertEqual(self.rules(a, b), ["CT5"])
        self.assertEqual(self.rules(shot(1, {AXIS: "北"}, jumps={AXIS: "没有上镜"})), ["CT5"])

    def test_template_unpaired_and_blanket_allowance_are_blocked(self):
        self.assertEqual(self.rules(shot(1, {}, scene="待填")), ["CT1"])
        self.assertIn("CT2", self.rules(shot(1, {AXIS: "北"}, exit={"scene.light": "亮"})))
        self.assertIn("CT2", self.rules(shot(1, {HOLDER: "林"})))
        self.assertIn("CT2", self.rules(shot(1, {HAND: "right"})))
        for jumps in (True, ["全局"], {"*": "故意"}, {COAT: "待填"}, {COAT: "同上"}, {COAT: "  "}):
            with self.subTest(jumps=jumps):
                self.assertEqual(self.rules(shot(1, {COAT: "白"}, jumps=jumps)), ["CT0"])

    def test_hands_contradictions_and_valid_two_hand_transfer(self):
        left = "character.林.left_hand"
        right = "character.林.right_hand"
        held = {HOLDER: "林", HAND: "left"}
        for conflict in ({HOLDER: "none", HAND: "left"}, {HOLDER: "林", HAND: "none"},
                         {**held, left: "none"}, {**held, right: "钥匙"}, {**held, left: "木匣"},
                         {**held, "character.夏.left_hand": "钥匙"},
                         {left: "钥匙", "character.夏.left_hand": "钥匙"},
                         {HOLDER: "林", HAND: "both", "prop.锁.holder": "林", "prop.锁.hand": "right"}):
            with self.subTest(state=conflict):
                self.assertEqual(self.rules(shot(1, conflict)), ["CT6"])
        start = {**held, left: "钥匙", right: "none"}
        end = {**held, HAND: "both", left: "钥匙", right: "钥匙"}
        change = shot(2, start, exit=end, events={HAND: "右手扶住钥匙", right: "右手扶住钥匙"})
        self.assertEqual(self.rules(shot(1, start), change, shot(3, end)), [])

    def test_hidden_prop_keeps_occupied_hand_until_release(self):
        held = {HOLDER: "林", HAND: "right"}
        start = shot(1, held)
        cut = shot(2, {"audio.dialogue": "进来"})
        conflict = shot(3, {"prop.纸.holder": "林", "prop.纸.hand": "right"}, scene="楼上")
        self.save(start, cut, conflict)
        issue, = c.check(self.root)["findings"]
        self.assertEqual(issue["rule"], "CT6")
        for key in ("第1集/1", "第1集/3", HAND, "prop.纸.hand", "right"):
            self.assertIn(key, issue["msg"])
        self.assertIn({"shot": "第1集/1", "field": HAND, "value": "right"}, issue["evidence"])
        released = shot(2, held, exit={HOLDER: "none", HAND: "none"},
                        events={HOLDER: "林松手放下钥匙", HAND: "林松手放下钥匙"})
        self.assertEqual(self.rules(start, released, conflict), [])

    def test_zero_stock_cannot_be_held_and_cannot_be_waived(self):
        count = "prop.钥匙.count"
        a = shot(1, {HOLDER: "林", HAND: "both", count: "1"})
        b = shot(2, {count: "0"}, jumps={count: "间隔一天后钥匙丢失"})
        self.assertEqual(self.rules(a, b), ["CT6"])
        self.assertEqual(self.rules(shot(1, {count: "0", "character.甲.left_hand": "钥匙"})), ["CT6"])
        self.assertEqual(self.rules(shot(1, {count: "0", HOLDER: "none", HAND: "none"})), [])

    def test_gaze_contradiction_only_with_position_evidence_on_same_track_and_scene(self):
        gaze = "character.甲.gaze_direction"
        turn = shot(2, {"character.甲.gaze": "乙", gaze: "left"})
        layout = {"character.甲.screen": "left", "character.乙.screen": "right"}
        self.assertEqual(self.rules(turn), [])
        self.assertEqual(self.rules(shot(1, layout, scene="支路"), turn), [])
        self.assertEqual(self.rules(shot(1, layout, track="梦境"), turn), [])
        self.assertEqual(self.rules(shot(1, layout), turn), ["CT7"])
        self.assertEqual(self.rules(shot(1, layout), shot(2, {**turn["entry"], gaze: "right"})), [])

    def test_bad_values_duplicate_keys_and_links_never_pass(self):
        first = shot(1, {COAT: "白"})
        for row in (dict(first, unknown=1), dict(first, track=None), dict(first, unit="a/b"),
                    dict(first, shot="1\u200b"), dict(first, entry={COAT: "白\u2028衣"}),
                    dict(first, source="source.json"), dict(first, source_sha256="a" * 64),
                    dict(first, events=[]), dict(first, entry={"prop.匙.count": "-1"}),
                    dict(first, entry={"character.林.screen": "上"}), dict(first, entry={"unknown": "青"}),
                    dict(first, entry={COAT: False}), dict(first, entry={COAT: ["a"]}),
                    dict(first, entry={"character.林.no_such_field": "青"}),
                    dict(first, entry={COAT: "sk-123456789012345678901234567890"})):
            with self.subTest(row=row):
                self.assertEqual(self.rules(row), ["CT0"])
        self.assertEqual(self.rules(first, dict(first, track="回忆")), ["CT0"])
        valid = json.dumps({"version": 1, "shots": [first]})
        for raw in ("{", "[]", '{"shots": [], "version": 1}', valid.replace('"shot": "1"', '"shot":"2","shot":"1"'),
                    '{"version": 1, "version": 1, "shots":[]}', '{"version":NaN}', '{"version":true}',
                    json.dumps({"version": True, "shots": [first]}),
                    json.dumps({"version": 1, "shots": [first], "extra": True})):
            self.file.write_text(raw, encoding="utf-8")
            self.assertEqual(c.check(self.root)["findings"][0]["rule"], "CT0")
        self.save(first)
        os.link(self.file, self.root / "other")
        self.assertFalse(c.check(self.root)["ok"])

    def test_history_filters_entities_and_tracks_but_still_validates_everything(self):
        a = shot(1, {COAT: "白", "scene.door": "开"})
        b = shot(2, {COAT: "青"}, track="梦")
        self.save(a, b, shot(3, {"scene.door": "关"}))
        report = json.loads(self.cli("history", self.root, "--entity", "character.林", "--track", "main",
                                     "--json", code=1))
        self.assertEqual(report["findings"][0]["field"], "scene.door")
        row, = report["history"]
        self.assertEqual(row["entry"], {COAT: "白"})
        self.assertEqual(row["track"], "main")
        self.save(a, b)
        self.assertEqual(c.check(self.root, entity="character.夏")["findings"][0]["rule"], "CT8")
        self.assertIn("第1集/2", self.cli("history", self.root, "--entity", "character.林"))

    def test_brief_single_load_no_writes_or_invented_failures(self):
        before = {HOLDER: "林", HAND: "right", AXIS: "南"}
        after = {**before, HAND: "none", HOLDER: "none"}
        release = "林松开钥匙"
        self.save(shot(1, {**before, AXIS: "北"}),
                  shot(2, before, jumps={AXIS: "全景交代越轴"}, exit=after, events={HAND: release, HOLDER: release}))
        content = self.file.read_bytes()
        with patch.object(c, "load", wraps=c.load) as loader:
            report = c.check(self.root, unit="第1集", shot="2")
        loader.assert_called_once()
        self.assertTrue(report["ok"])
        self.assertEqual(report["findings"], [])
        brief = report["brief"]
        self.assertEqual(brief["entry"], before)
        self.assertEqual(brief["exit"], after)
        for word in ("首帧", "动作", "尾帧", "允许跳变", "全景交代越轴", "林右手持钥匙", "钥匙无人持握"):
            self.assertIn(word, brief["text"])
        self.assertEqual(brief["text"].count(release), 1)
        checks = {item["symptom"]: item["fields"] for item in brief["suggested_checks"]}
        self.assertEqual(checks["F19"], [HAND])
        self.assertEqual(checks["F20"], [AXIS])
        self.assertIn(HAND, checks["F11"])
        args = ("brief", self.root, "--unit", "第1集", "--shot", "2")
        self.assertEqual(json.loads(self.cli(*args, "--json")), report)
        self.assertIn("建议复核 F19", self.cli(*args))
        self.assertEqual(content, self.file.read_bytes())
        self.assertEqual(list(self.root.iterdir()), [self.file])

    def test_brief_dual_hand_does_not_repeat_mirrored_state(self):
        self.save(shot(1, {HOLDER: "林", HAND: "both", "character.林.left_hand": "钥匙",
                           "character.林.right_hand": "钥匙", "character.林.screen": "center"}))
        text = c.check(self.root, unit="第1集", shot="1")["brief"]["text"]
        self.assertEqual(text.count("林双手持钥匙"), 2)
        self.assertIn("中间", text)
        self.assertNotIn("右手持", text)
        self.assertNotIn("both", text)
        self.assertNotIn("center", text)

    def test_brief_blocks_other_shot_conflict_stale_source_and_missing_shot(self):
        first = shot("01", {"scene.weather": "雨"})
        self.save(first, shot("02", {"scene.weather": "晴"}))
        args = ("brief", self.root, "--unit", "第1集", "--json", "--shot")
        report = json.loads(self.cli(*args, "01", code=1))
        self.assertNotIn("brief", report)
        self.assertEqual(report["findings"][0]["rule"], "CT3")
        self.save(first)
        report = json.loads(self.cli(*args, "1", code=1))
        self.assertNotIn("brief", report)
        self.assertEqual(report["findings"][0]["rule"], "CT9")
        self.assertFalse(c.check(self.root, unit="第1集", shot="01")["brief"]["suggested_checks"])
        self.save(dict(first, source="orphan.json", source_sha256="a" * 64))
        report = c.check(self.root, unit="第1集", shot="01")
        self.assertFalse(report["ok"])
        self.assertNotIn("brief", report)
        self.assertEqual(report["findings"][0]["rule"], "CS2")
