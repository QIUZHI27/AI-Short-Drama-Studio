"""按实际目录核对原件和制作文件。所有测试只在独立临时作品内操作。"""
import tempfile
import unittest
from pathlib import Path

from scripts import project_files, studio, studio_intake


CASES = ("short", "drama", "commerce")


class MaterialRules(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()

    def project(self, kind, prepare=True):
        self.kind = kind
        self.form = "drama" if kind == "drama" else "short"
        self.names = studio.LAYOUT_V3 if kind == "drama" else studio.LAYOUT_SHORT
        self.root = self.base / kind
        self.dirs = [*studio.project_directories(self.form),
                     *studio_intake.extra_directories(kind, self.names, 1)]
        if prepare:
            for rel in self.dirs:
                (self.root / rel).mkdir(parents=True, exist_ok=True)

    def put(self, rel, data=None):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if data is not None else rel.encode())
        return path

    def snapshot(self):
        return {p.relative_to(self.root): p.read_bytes() if p.is_file() else None
                for p in self.root.rglob("*")}

    def preview(self):
        before = self.snapshot()
        report = project_files.inspect(self.root, self.form, self.names)
        self.assertEqual(report["moves"], [])
        project_files.organize(self.root, self.names, report)
        self.assertFalse(report["applied"])
        self.assertEqual(self.snapshot(), before)
        return report

    def test_all_sixteen_misfiled_items_have_reasons_and_targets(self):
        for kind in CASES:
            with self.subTest(kind=kind):
                self.project(kind)
                names = self.names
                art, inbox = names["assets"], names["inbox"]
                shots = names["shots"] + ("/第1集" if kind == "drama" else "")
                reference = {"short": "参考", "drama": "参考资料", "commerce": "风格参考"}[kind]
                wrong_image = f"{art}/音频/错类图片.png"
                expected = {
                    f"{names['script']}/错放视频.mp4": f"{inbox}/实拍视频",
                    "根目录临时说明.txt": names["project"],
                    f"{art}/未分类照片.png": f"{inbox}/{reference}",
                    wrong_image: f"{inbox}/{reference}",
                    f"{shots}/散放录音.m4a": f"{shots}/音频",
                }
                if kind == "drama":
                    expected[f"{inbox}/原著.txt"] = f"{inbox}/原著"
                for rel in expected:
                    self.put(rel)
                report = self.preview()
                self.assertTrue(report["ok"], report)
                self.assertCountEqual([item["path"] for item in report["review"]], expected)
                self.assertEqual([item["path"] for item in report["misplaced"]], [wrong_image])
                for row in report["review"]:
                    self.assertTrue(row["reason"])
                    self.assertEqual(row["target"], f"{expected[row['path']]}/{Path(row['path']).name}")

    def test_wrong_audio_even_inside_picture_subfolder_is_an_intake_error(self):
        for kind in CASES:
            with self.subTest(kind=kind):
                self.project(kind)
                art = self.names["assets"]
                folder = "商品原图" if kind == "commerce" else "角色"
                rel = f"{art}/{folder}/第一批/录音.M4A"
                self.put(rel)
                report = self.preview()
                self.assertEqual(report["misplaced"], report["review"])
                self.assertEqual(len(report["misplaced"]), 1)
                row = report["misplaced"][0]
                self.assertEqual(row["path"], rel)
                self.assertIn("音频", row["reason"])
                self.assertEqual(row["target"], f"{art}/音频/录音.M4A")

    def test_accepted_categories_and_production_files_are_not_flagged(self):
        files = {
            "short": ("脚本资料/脚本.md", "角色/顾寒.png", "场景/破败茶棚.png", "道具/油纸伞说明.txt",
                      "实拍视频/镜头样本.mp4", "参考/节奏参考.mp4", "音频/测试音轨.m4a",
                      "已有分镜/镜头表.xlsx", "脚本资料/字幕.ass", "授权凭证/许可.pdf"),
            "drama": ("原著/原著.txt", "已有剧本/第1集/剧本.md", "参考资料/年代设定.md",
                      "已有剧本/第1集/对白.srt", "实拍视频/实拍原片.mov", "已有分镜/宫格.jpg", "授权凭证/许可.pdf"),
            "commerce": ("商品原图/水杯正面.png", "实拍视频/开箱样本.mp4", "规格证明/水杯参数.txt",
                         "报价凭证/报价示例.txt", "授权凭证/使用范围.txt", "风格参考/示例样片.mp4", "脚本资料/脚本.md",
                         "规格证明/参数截图.png", "品牌素材/logo.svg", "已有分镜/宫格稿.webp", "脚本资料/字幕.vtt"),
        }
        for kind, originals in files.items():
            with self.subTest(kind=kind):
                self.project(kind)
                expected = [self.names["inbox"] + "/" + f for f in originals]
                if kind == "drama":
                    expected.extend(("05_资产/角色/刀疤.png", "05_资产/场景/旧站设定.txt", "05_资产/道具/信封.txt"))
                for rel in expected:
                    self.put(rel)
                for name in ("空音频.wav", "Thumbs.db", ".临时.m4a", "拷贝.m4a.bak", "归档/旧.m4a"):
                    self.put(f"{self.names['inbox']}/已有分镜/{name}", b"" if name == "空音频.wav" else b"old")
                guide, missing = studio_intake.inspect(self.root, kind, self.names, self.dirs)
                self.assertFalse(missing)
                self.assertCountEqual([p for row in guide for p in row["files"]], expected)
                for row in guide:
                    self.assertEqual(row["files"], sorted(row["files"]))
                    self.assertEqual(len(row["files"]), row["count"])
                shots = self.names["shots"] + ("/第1集" if kind == "drama" else "")
                for f in ("sb.json", "_ledger.json", "_inputs.json", "分镜表.md", "分镜图.png", "首帧/S01.png",
                          "音频/BGM/背景.wav", "视频段/镜头.mp4", "成片/全片.mp4", "审核/音频/证据.png"):
                    self.put(f"{shots}/{f}")
                if kind != "drama":
                    self.put("05_最终成片/交付.mp4")
                else:
                    self.put("09_场景板/场景.png")
                report = self.preview()
                for field in ("review", "misplaced", "duplicates", "conflicts"):
                    self.assertFalse(report[field], report)
        self.assertTrue({"品牌素材", "已有分镜", "授权凭证"} <= studio_intake.SUPPORT_FOLDERS)

    def test_outside_intake_explains_where_the_original_belongs(self):
        for kind in CASES:
            with self.subTest(kind=kind):
                self.project(kind)
                art, inbox = self.names["assets"], self.names["inbox"]
                scripts = "已有剧本" if kind == "drama" else "脚本资料"
                for rel, folder in (("配音.wav", f"{art}/音频"),
                                    (f"{art}/分镜表.xlsx", f"{inbox}/已有分镜"),
                                    (self.names["shots"] + "/字幕.vtt", f"{inbox}/{scripts}")):
                    file = self.put(rel)
                    before = self.snapshot()
                    with self.assertRaises(ValueError) as exc:
                        studio_intake.inspect(self.root, kind, self.names, self.dirs)
                    self.assertIn(f"{folder}/{file.name}", str(exc.exception))
                    self.assertEqual(self.snapshot(), before)
                    file.unlink()

    def test_legacy_flat_files_are_advisory_without_prepared_directories(self):
        self.project("drama", prepare=False)
        for rel in ("05_资产/人物.png", "01_原始素材投放区/原著.txt"):
            self.put(rel)
        report = self.preview()
        self.assertEqual(len(report["review"]), 2)
        self.assertTrue(all("旧工程" in item["reason"] for item in report["review"]))
        self.assertFalse(report["misplaced"])

    def test_episode_files_are_suggested_for_their_own_unit_only(self):
        self.project("drama")
        paths = {
            "02_项目文档/_ledger.json": "07_分镜",
            "04_剧本/第3集/_inputs.json": "07_分镜/第3集/_inputs.json",
            "04_剧本/第3集/场景图.png": "05_资产/场景/场景图.png",
            "07_分镜/第3集/首帧预览.png": "07_分镜/第3集/首帧/首帧预览.png",
            "07_分镜/第3集/成片/导出/片.mov": "07_分镜/第3集/成片/片.mov",
        }
        for path in paths:
            self.put(path)
        self.put("07_分镜/第3集/_manifest.json")
        self.put("07_分镜/第3集/审核/审核版.mp4")
        self.put("07_分镜/第3集/废弃/旧版.mp4")
        self.put("07_分镜/第3集/视频段/当前.mp4")
        report = self.preview()
        self.assertEqual({row["path"]: row["target"] for row in report["review"]}, paths)
        self.assertFalse(report["misplaced"])

    def test_duplicate_and_name_conflict_survive_type_checks(self):
        self.project("short")
        self.put("01_资产/角色/甲.png", b"one")
        self.put("01_资产/场景/甲.jpg", b"two")
        self.put("01_资产/音频/副本.png", b"one")
        report = self.preview()
        self.assertFalse(report["ok"])
        self.assertEqual(len(report["conflicts"]), 1)
        self.assertEqual(len(report["duplicates"]), 1)
        self.assertCountEqual(report["duplicates"][0]["paths"], ("01_资产/角色/甲.png", "01_资产/音频/副本.png"))
        self.assertEqual(len(report["misplaced"]), 1)

    def test_header_detects_disguised_media_without_guessing_unknown_containers(self):
        self.project("commerce")
        self.put("01_资产/商品原图/录音.jpg", b"RIFF\x00\x00\x00\x00WAVEfmt ")
        self.put("01_资产/音频/图片.mp3", b"\x89PNG\r\n\x1a\n")
        self.put("01_资产/实拍视频/开箱.mp4", b"\x00\x00\x00\x20ftypisom")
        self.put("01_资产/音频/音乐.m4a", b"\x00\x00\x00\x18ftypisom")
        self.put("01_资产/商品原图/照片.jpeg", b"unknown")
        report = self.preview()
        self.assertCountEqual([i["path"] for i in report["misplaced"]],
                              ("01_资产/商品原图/录音.jpg", "01_资产/音频/图片.mp3"))
        self.assertTrue(all("文件头" in item["reason"] for item in report["review"]))
