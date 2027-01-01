"""带货意图分流、工程隔离与看板按业务核验结果展示。"""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import studio

if __package__:
    from .test_commerce_script import make_fixture
else:
    from test_commerce_script import make_fixture


class CommerceRouteTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "作品 A"

    def test_non_production_requests_are_read_only(self):
        for query in (
            "深度全面调研github上与电商带货视频相关的项目，然后给我融合进本项目的落地方案",
            "给我一份电商带货视频GitHub开源项目分析和接入提案",
            "调研一下抖音带货短视频营销打法和运营方案",
            "请调研带货短视频",
            "帮我分析一下这条电商带货视频做得怎么样",
            "复刻商品主图", "复刻商品主图，不做视频", "仅分析商品详情页，不生成视频",
            "只做选品，不要带货视频", "带货短视频只做选品",
        ):
            with self.subTest(query=query):
                plan = studio.route_request(query, self.root)
                self.assertEqual(plan["action"], "skip")
                self.assertNotIn("init_if_requested", plan)
                self.assertFalse(self.root.exists())

    def test_delivery_requested_after_research_or_from_product_image(self):
        for query in ("请调研抖音带货短视频营销打法，然后写15秒带货口播稿",
                      "用商品主图作参考，写15秒电商带货视频脚本"):
            with self.subTest(query=query):
                plan = studio.route_request(query, self.root)
                self.assertEqual(plan["profile"], "commerce")
                self.assertEqual(plan["stage"], "script")
                self.assertEqual(plan["prepare"][-6:],
                                 ["--form", "short", "--target", "15.0", "--profile", "commerce"])
                self.assertFalse(self.root.exists())

    def test_one_clip_can_have_several_versions(self):
        for query, count in (
            ("给水杯做5条15秒的带货视频", 5),
            ("拍一条带货视频，做 A/B 两个版本", 2),
            ("拍一条带货视频，A/B测试", 2),
            ("给我两版15秒卖货视频，不挂车只做演示", 2),
            ("给商品页做3个不同风格的带货视频，15秒", 3),
            ("给我十一条15秒带货视频", 11),
            ("修改带货视频第十三版", 1),
        ):
            with self.subTest(query=query):
                plan = studio.route_request(query)
                self.assertEqual((plan["form"], plan["profile"]), ("short", "commerce"))
                self.assertEqual(plan["variant_count"], count)
                self.assertEqual("campaign" in plan, count > 1)
        for query in ("做零条15秒带货视频", "做0条15秒带货视频", "做一条65秒带货视频"):
            self.assertEqual(studio.route_request(query)["action"], "clarify")
        plan = studio.route_request("做带货视频", self.root)
        self.assertIn("before_init", plan)
        self.assertNotIn("init_if_requested", plan)

    def test_campaign_uses_only_the_explicit_base_directory(self):
        query = "给水杯做两版15秒带货视频"
        for root in (None, self.root / "基准片"):
            plan = studio.route_request(query, root)
            self.assertEqual(plan["next_step"], "ask_root")
            self.assertIn("活动名/A", plan["question"])
            self.assertNotIn("prepare", plan)
        plan = studio.route_request(query, self.root / "A")
        self.assertEqual(Path(plan["prepare"][3]), self.root / "A")
        self.assertFalse((self.root / "A").exists())

    def test_distinguish_standard_short_drama_and_remake(self):
        for query, form in (
            ("不要带货，只做一条15秒开箱视频", "short"),
            ("不需要带货，做15秒电商行业短视频", "short"),
            ("做一条短视频，不挂车", "short"),
            ("照着这个原片复刻带货视频，保留运镜", "replica"),
            ("做5集连续带货短剧", "drama"),
        ):
            with self.subTest(query=query):
                plan = studio.route_request(query)
                self.assertEqual(plan["form"], form)
                self.assertNotIn("profile", plan)

    def test_existing_work_not_silently_converted(self):
        self.root.mkdir()
        config = self.root / "studio.json"
        for current in ("short", "drama", "replica"):
            with self.subTest(form=current):
                body = json.dumps({"form": current})
                config.write_text(body, encoding="utf-8")
                self.assertEqual(studio.route_request("做15秒带货视频", self.root)["action"], "clarify")
                self.assertEqual(config.read_text(encoding="utf-8"), body)
        make_fixture(self.root)
        self.assertEqual(studio.route_request("继续做分镜", self.root)["profile"], "commerce")
        self.assertEqual(studio.route_request("不要带货，做普通短片", self.root)["action"], "clarify")

    def test_board_ignores_arbitrary_publish_files_and_uses_current_checks(self):
        root = make_fixture(self.root)
        (root / "05_发布/README.md").write_text("占位", encoding="utf-8")
        (root / "04_分镜/成片/old.mp4").touch()
        status = studio.collect(root)
        self.assertEqual(status["publish_files"], 1)
        self.assertTrue(status["commerce"]["script_ready"])
        self.assertFalse(status["commerce"]["ok"])
        self.assertEqual([s["done"] for s in status["stages"][8:]], [0, 0])
        html = studio.render_board(status)
        self.assertIn("发布授权", html)
        self.assertIn("commerce.py check", html)
        self.assertIn("--stage release", html)
        self.assertNotIn("02_script/", html)
        self.assertEqual(html.count('<td class="y">已核对</td>'), 1)
        (root / "01_资产/front.png").write_bytes(b"changed")
        status = studio.collect(root)
        self.assertEqual(status["next"]["key"], "script")
        html = studio.render_board(status)
        self.assertIn("--stage script", html)
        self.assertNotIn('<td class="y">已核对</td>', html)

    def test_packaged_movie_must_match_classified_delivery(self):
        root = make_fixture(self.root)
        folder = root / "05_最终成片"
        folder.mkdir()
        master = folder / "交付.mp4"
        signed = dict(ok=True, script_ready=True, message="发布包已核对",
                      artifact="05_最终成片/交付.mp4", shot_count=2, artifact_sha256=hashlib.sha256(b"approved").hexdigest())
        with patch("scripts.commerce.check", side_effect=lambda *args, **kwargs: signed.copy()):
            for content in (None, b"incorrect"):
                if content:
                    master.write_bytes(content)
                info = studio.collect(root)
                self.assertEqual(info["stages"][-1]["done"], 0)
                self.assertEqual(info["guide"]["target"], folder.name)
            master.write_bytes(b"approved")
            info = studio.collect(root)
            self.assertEqual(info["stages"][-1]["done"], 1)
            self.assertEqual(info["guide"]["target"], "05_发布")

    def test_board_keeps_internal_delivery_and_external_permission_separate(self):
        info = studio.collect(make_fixture(self.root))
        info["commerce"].update(ok=True, artifact_sha256="a" * 64, release_sha256="b" * 64,
                                message="<test>", publication_authorized=False)
        info["next"] = None
        html = studio.render_board(info)
        self.assertEqual(html.count('<td class="y">已核对</td>'), 3)
        self.assertIn("&lt;test&gt;", html)
        self.assertNotIn("qa_batch.py", html)
        info["commerce"]["publication_authorized"] = True
        self.assertEqual(studio.render_board(info).count('<td class="y">已核对</td>'), 4)
