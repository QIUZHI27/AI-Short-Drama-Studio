"""动态提示词的素材与场景依赖应指向同一镜和视频段。"""
import json
import tempfile
import unittest
from pathlib import Path

from scripts import check_refs, impact_graph


class VideoReferenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.board = self.root / "07_分镜" / "第1集" / "sb.json"
        self.board.parent.mkdir(parents=True)
        self.assets = self.root / "05_资产"
        self.assets.mkdir()
        (self.assets / "顾寒.png").touch()
        self.shot = {"shot_number": "A", "prompt_text": "近景，@顾寒 在门内。"}

    def save(self, escaped=False):
        payload = json.dumps({"shots": [self.shot]}, ensure_ascii=escaped, indent=2)
        self.board.write_text(payload, encoding="utf-8")

    def test_optional_video_dependencies_are_deduplicated_and_queryable(self):
        self.shot["video_prompt"] = "@顾寒 转身，@刀疤 在 S-02@night 按住门框。"
        self.save()
        self.board.with_name("_manifest.json").write_text(
            '{"shots":[{"shot":"A","file":"A.mp4"}]}', encoding="utf-8")
        data = impact_graph.build(self.root)
        self.assertEqual(data["orphans"], ["@刀疤"])
        self.assertEqual(data["assets"]["@顾寒"]["shots"], ["第1集/A"])
        self.assertEqual(set(data["assets"]), {"@顾寒", "@刀疤"})
        for name in ("@刀疤", "S-02@night"):
            result = impact_graph.query(data, name)
            self.assertEqual(result["shots"], ["第1集/A"])
            self.assertEqual(result["segments"], ["07_分镜/第1集/视频段/A.mp4"])

    def test_broken_dynamic_reference_works_with_json_escapes(self):
        self.shot["video_prompt"] = "S-02@night，@顾寒 抬手。\n@刀疤 入画。"
        for escaped in (False, True):
            with self.subTest(escaped=escaped):
                self.save(escaped)
                refs, lines, _ = check_refs.collect_refs([self.root], keep_text=False)
                self.assertEqual(set(refs), {"顾寒", "刀疤"})
                self.assertEqual(refs["刀疤"][str(self.board)], [6])
                errors, _ = check_refs.check(check_refs.collect_assets(self.assets), refs, lines)
                self.assertEqual(len(errors), 1)
                self.assertIn("@刀疤", errors[0])

    def test_live_footage_and_audio_without_images(self):
        (self.assets / "顾寒.png").unlink()
        self.assertEqual(check_refs.check({}, {}), ([], []))
        self.assertTrue(check_refs.check({}, {"顾寒": {"稿": [1]}})[0])
        source = self.root / "01_原始素材投放区/实拍视频/河岸.MP4"
        source.parent.mkdir(parents=True)
        source.touch()
        (self.assets / "环境音.wav").touch()
        self.shot.update(shot_number=1, prompt_text="@河岸 转场，保留 @环境音 。")
        self.save()
        self.board.with_name("当前版本清单.json").write_text('{"title":"@仅机器字段"}', encoding="utf-8")
        refs, lines, _ = check_refs.collect_refs([self.root])
        self.assertEqual(set(refs), {"河岸", "环境音"})
        assets = check_refs.collect_assets(self.assets, project=self.root)
        self.assertEqual(check_refs.check(assets, refs, lines), ([], []))
        self.assertFalse(check_refs.ASSET_EXTS.intersection({".mp4", ".wav"}))
        self.board.with_name("当前版本清单.json").unlink()
        self.board.with_name("_manifest.json").write_text(
            '{"shots":[{"shot":"段01_v003","file":"段01_v003.mp4"}]}', encoding="utf-8")
        index = impact_graph.build(self.root)
        self.assertEqual(index["orphans"], [])
        self.assertEqual(index["assets"]["@河岸"]["segments"], ["07_分镜/第1集/视频段/段01_v003.mp4"])
        source.unlink()
        self.assertEqual(impact_graph.build(self.root)["orphans"], ["@河岸"])

    def test_invalid_video_prompt_does_not_replace_previous_index(self):
        self.save()
        baseline = impact_graph.build(self.root)
        self.assertEqual(baseline["shots"]["第1集/A"]["refs"], ["@顾寒"])
        index = self.root / impact_graph.IMPACT_NAME
        original = index.read_bytes()
        for invalid in (None, "  ", {"bad": "@错名"}, ["S-01@night"]):
            with self.subTest(invalid=invalid):
                self.shot["video_prompt"] = invalid
                self.save()
                with self.assertRaisesRegex(ValueError, "video_prompt"):
                    impact_graph.build(self.root)
                self.assertEqual(index.read_bytes(), original)
