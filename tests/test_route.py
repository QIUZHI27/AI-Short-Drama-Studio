import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts.studio import route_request


class RoutingTests(unittest.TestCase):
    def test_intent(self):
        for expected, requests in {
            "drama": ["小说改成24集", "每集30秒，做多集短剧", "回到第3集第8场改台词", "做一部漫剧"],
            "short": ["60秒短视频", "不要复刻，只写30秒口播", "单条竖屏短片", "参考片只学节奏，原创一条短视频"],
            "replica": ["30秒短视频换人，运镜保留", "照这条片复刻一版", "视频一采", "只拆镜"],
            "clarify": ["继续二采", "只做分镜", "做一条90秒短视频", "多集短剧和复刻都要", "写一条0秒口播"],
            "skip": ["安装短剧工作室", "帮我写一条短信", "优化视频复刻触发规则", "今天星期几", "复刻这个网页"],
        }.items():
            for query in requests:
                with self.subTest(query=query):
                    plan = route_request(query)
                    self.assertEqual(plan.get("form", plan["action"]), expected)

    def test_scope(self):
        for query, skill in [("复刻只切镜", "shot-cut-calibrator"),
                             ("照原片复刻，只写提示词", "viggle-remake-prompt"),
                             ("视频换人", "viggle-first-pass-automation")]:
            self.assertEqual(route_request(query)["skill"], skill)
        self.assertEqual(route_request("回到第3集第8场改台词")["mode"], "revise")
        self.assertEqual(route_request("短剧以剧本为准，只做分镜")["stage"], "storyboard")
        self.assertEqual(route_request("用短视频分镜，只写发布文案")["stage"], "post")

    def test_create_and_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            for form, query, key, value in [("short", "一条30秒口播", "target_seconds", 30),
                                            ("drama", "小说改成3集", "episodes", 3)]:
                root = Path(tmp) / ("作品 " + form)
                plan = route_request(query, root)
                argv = plan["prepare"]
                self.assertNotIn("init_if_requested", plan)
                self.assertFalse(root.exists())
                prepared = json.loads(subprocess.check_output(argv))
                self.assertNotIn("init", prepared)
                self.assertFalse(any(p.is_file() for p in root.rglob("*")))
                self.assertEqual(route_request(query, root)["prepare"], argv)
                checked = json.loads(subprocess.check_output([*argv, "--materials", "none"]))
                argv = checked["init"]
                subprocess.run(argv, check=True, capture_output=True)
                cfg = root / ("02_项目/studio.json" if form == "short" else "02_项目文档/studio.json")
                self.assertEqual(json.loads(cfg.read_text(encoding="utf8"))[key], value)
                if form == "short":
                    cfg.unlink()
                    self.assertEqual(route_request("扩成系列", root)["action"], "clarify")
                    wrong = argv[:3] + [str(root), "--form", "drama"]
                    self.assertEqual(subprocess.run(wrong, capture_output=True).returncode, 2)
                    self.assertFalse((root / "03_故事").exists())
                result = route_request("继续做分镜", root)
                self.assertNotIn("init_if_requested", result)
                status = json.loads(subprocess.check_output(result["status"]))
                self.assertEqual(status["form"], form)
                self.assertEqual(len(status["stages"]), 10)
                cfg.write_text("{", encoding="utf8")
                self.assertEqual(route_request(query, root)["action"], "clarify")

    def test_replica_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "00_输入").mkdir()
            (root / "project.json").write_text("{}", encoding="utf8")
            plan = route_request("继续", root)
            self.assertEqual(plan["entry"], "swap_project.py status")
            self.assertEqual(json.loads(subprocess.check_output(plan["status"]))["total"], 7)
