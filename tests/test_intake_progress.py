"""投放原稿与工作稿分开计数，空模板不推进制作进度。"""
import argparse
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from scripts import studio


class IntakeProgress(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "作品"

    def start(self, form="short", *, profile=None, episodes=1):
        args = argparse.Namespace(root=str(self.root), title="", episodes=episodes,
                                  aspect="9:16", model="seedance-2.5", form=form,
                                  target=15, profile=profile)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(studio.cmd_init(args), 0)

    def put(self, relative, content="用户资料"):
        path = self.root / relative
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(content, encoding="utf-8")
        return path

    def test_empty_store_template_is_not_a_script_or_board(self):
        self.start(profile="commerce")
        info = studio.collect(self.root)
        ep, = info["episodes_detail"]
        self.assertFalse(ep["script"])
        self.assertEqual(ep["state"], "empty")
        self.assertEqual(ep["storyboard"], [])
        self.assertEqual(ep["prompts"], [])
        self.assertEqual(info["stages"][7]["done"], 0)
        self.assertEqual(info["guide"]["target"], "02_项目/commerce/product.json")
        self.assertIn("01_资产/商品原图", info["guide"]["reason"])
        self.assertIn("01_资产/实拍视频", info["guide"]["reason"])
        self.assertIn("sb.json", " ".join(row["name"] for row in studio.run_check(self.root)["results"]))

    def test_empty_json_and_blank_script_do_not_advance_but_real_content_does(self):
        self.start("drama")
        self.put("04_剧本/第1集/剧本.md", "# 剧本\n## 钩子\n（待填）\n## 收尾\n...\n")
        for body in ("", "bad", "[]", "{}", '{"shots":[]}', '{"shots":[{}]}',
                     '{"shots":[{"shot_number":"1","prompt_text":"待填"}]}'):
            with self.subTest(body=body):
                self.put("07_分镜/第1集/sb.json", body)
                info = studio.collect(self.root)
                ep, = info["episodes_detail"]
                self.assertFalse(ep["script"])
                self.assertFalse(ep["storyboard"])
                self.assertEqual(info["stages"][7]["done"], 0)
                self.assertNotEqual(info["guide"]["stage"], "video")
        self.put("04_剧本/第1集/剧本.md", "# 第1集\n## 钩子\n风把门吹开了。\n")
        data = {"shots": [{"shot_number": "1", "prompt_text": "风吹开门，露出一双靴子。"}]}
        self.put("07_分镜/第1集/sb.json", json.dumps(data))
        ep, = studio.collect(self.root)["episodes_detail"]
        self.assertTrue(ep["script"])
        self.assertEqual(len(ep["storyboard"]), 1)

    def test_short_received_inputs_are_distinct_from_the_working_script(self):
        self.start()
        self.put("01_资产/脚本资料/配音.srt")
        self.put("01_资产/已有分镜/草图.png")
        self.put("01_资产/授权凭证/许可.png")
        self.put("01_资产/脚本资料/旧稿.png")
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        info = studio.collect(self.root)
        self.assertEqual(info["guide"]["target"], "03_脚本/脚本.md")
        self.assertIn("01_资产/脚本资料", info["guide"]["reason"])
        self.assertIn("01_资产/已有分镜", info["guide"]["reason"])
        self.assertEqual([info["stages"][i]["done"] for i in (4, 5, 7, 8)], [0] * 4)
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})
        self.put("03_脚本/脚本.md", "# 片名\n## 口播\n今天见到了你。\n")
        self.assertIn("01_资产/已有分镜", studio.collect(self.root)["guide"]["reason"])

    def test_spoken_words_do_not_complete_an_empty_visual_column(self):
        self.start()
        self.put("03_脚本/脚本.md", "## 分镜\n|时间|镜号|画面|口播|\n|---|---|---|---|\n"
                 "|0-3s|1|待填|这枚硬币是哪来的？|")
        ep, = studio.collect(self.root)["episodes_detail"]
        self.assertTrue(ep["script"])
        self.assertFalse(ep["storyboard"])
        self.assertFalse(ep["prompts"])

    def test_already_supplied_episode_is_a_source_not_a_completed_script(self):
        self.start("drama", episodes=3)
        self.put("01_原始素材投放区/已有剧本/第2集.docx")
        self.put("01_原始素材投放区/已有剧本/第1集.md", "")
        self.put("01_原始素材投放区/已有剧本/history/第1集.md")
        info = studio.collect(self.root)
        self.assertIn("01_原始素材投放区/已有剧本", info["guide"]["reason"])
        self.assertEqual(info["guide"]["target"], "04_剧本/第2集/剧本.md")
        self.assertEqual(info["stages"][4]["done"], 0)
        self.assertNotIn("已有剧本/", info["episodes_detail"][0]["step"]["reason"])

    def test_novel_and_board_target_their_own_working_files(self):
        self.start("drama")
        self.put("01_原始素材投放区/原著/故事.txt")
        info = studio.collect(self.root)
        self.assertIn("01_原始素材投放区/原著", info["guide"]["reason"])
        self.assertEqual(info["guide"]["target"], "03_故事/synopsis.md")
        self.put("01_原始素材投放区/已有分镜/第一版.png")
        info = studio.collect(self.root)
        self.assertIn("01_原始素材投放区/已有分镜", info["guide"]["reason"])
        self.assertEqual(info["guide"]["target"], "07_分镜/第1集/sb.json")
        self.assertEqual([info["stages"][i]["done"] for i in (5, 7)], [0, 0])
        self.put("01_原始素材投放区/实拍视频/原片.mov")
        self.assertEqual(studio.collect(self.root)["stages"][5]["done"], 1)

    def test_shop_support_images_and_script_are_not_product_shots(self):
        self.start(profile="commerce")
        self.put("01_资产/已有分镜/构图.png")
        self.put("01_资产/品牌素材/标识.png")
        self.put("01_资产/脚本资料/口播.txt")
        info = studio.collect(self.root)
        self.assertEqual(info["stages"][5]["done"], 0)
        self.assertIn("01_资产/脚本资料", info["guide"]["reason"])
        self.assertIn("03_脚本/脚本.md", info["guide"]["reason"])
        self.assertIn("04_分镜/sb.json", info["guide"]["reason"])

    def test_missing_visuals_point_to_categories_and_legacy_keeps_existing_folder(self):
        self.start("drama")
        self.put("04_剧本/第1集/剧本.md", "# 第1集\n## 钩子\n打开了门。\n")
        guide = studio.collect(self.root)["guide"]
        self.assertEqual(guide["target"], "05_资产")
        self.assertIn("05_资产/角色", guide["reason"])
        self.assertIn("01_原始素材投放区/实拍视频", guide["reason"])
        self.root = self.root.parent / "旧作"
        self.put("第1集/剧本.md", "# 第1集\n## 钩子\n打开了门。\n")
        self.assertEqual(studio.collect(self.root)["guide"]["target"], "素材")
