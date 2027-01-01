"""分镜提示词与视频清单绑定。临时空文件仅用于检查清单里的文件是否在位。"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import manifest, review_ledger, studio, validate_storyboard

REPO = Path(__file__).resolve().parents[1]


class ManifestBindingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "第1集" / "分镜" / "视频段"
        self.folder.mkdir(parents=True)
        self.sb = self.folder.parent / "sb.json"
        self.mf = self.folder / "_manifest.json"
        self.rows = [{"shot_number": 1, "prompt_text": "甲在门口停步"},
                     {"shot_number": "2", "prompt_text": "乙抬头看向甲"}]
        self.board(self.rows)
        self.inventory(("1", "2"))

    def board(self, rows, encoding="utf-8"):
        text = json.dumps({"shots": rows}, ensure_ascii=False)
        self.sb.write_text("```json\n" + text + "\n```", encoding=encoding)

    def inventory(self, keys, **extra):
        shots = []
        for i, key in enumerate(keys, 1):
            (self.folder / f"{key}.mp4").touch()
            shots.append({"shot": key, "order": i, "file": f"{key}.mp4",
                          "script_version": "v1", "status": "定稿"})
        self.mf.write_text(json.dumps({"shots": shots, **extra}), encoding="utf-8")

    def data(self):
        return manifest.read_manifest(self.folder)[1]

    def cli(self, action, *args, code=0):
        cp = subprocess.run([sys.executable, "-B", "-X", "utf8", str(REPO / "scripts/manifest.py"),
                             action, self.folder, *args], check=False, capture_output=True,
                            encoding="utf-8", timeout=20)
        self.assertEqual(cp.returncode, code, cp.stdout + cp.stderr)
        self.assertNotIn("Traceback", cp.stderr)
        return cp

    def bind(self, *args, code=0):
        before = self.mf.read_bytes()
        self.cli("backfill-hash", "--backfill-hash", self.sb, *args, code=code)
        if code:
            self.assertEqual(self.mf.read_bytes(), before)

    def verify(self, code=0):
        return json.loads(self.cli("verify", "--json", code=code).stdout)

    def test_demo_different_prompts_and_one_changed_shot(self):
        demo = REPO / "examples/demo-v3/07_分镜/第1集/sb.json"
        board = json.loads(demo.read_text(encoding="utf-8"))
        self.inventory(str(row["shot_number"]) for row in board["shots"])
        self.sb.write_bytes(demo.read_bytes())
        self.bind()
        res = self.verify()
        self.assertEqual(res["prompt_mode"], "per_shot")
        self.assertEqual(len(res["hashes"]), 9)
        self.assertEqual({s["prompt_source"] for s in self.data()["shots"]}, {"../sb.json"})
        board["shots"][3]["prompt_text"] += "门外传来一声脆响。"
        self.board(board["shots"])
        changed = self.verify(code=1)["findings"]
        self.assertEqual(len(changed), 1)
        self.assertIn("sb.json#4", changed[0]["msg"])
        projected = [r for r in studio.run_check(self.root)["results"]
                     if r["name"].startswith("manifest verify")]
        self.assertEqual([r["findings"] for r in projected], [changed])
        self.bind(code=2)

    def test_changed_prompt_requires_new_review(self):
        first = self.rows[0]["prompt_text"]
        self.inventory(("1", "2"), prompt_sha256=manifest.prompt_hash(first))
        self.bind(code=2)  # 首次绑定须符合旧清单的整批哈希
        self.rows[1]["prompt_text"] = first
        self.board(self.rows)
        self.bind()
        text = self.rows[1]["prompt_text"] = "乙转身"
        self.board(self.rows)
        before = self.mf.read_bytes()
        for args in [("--status", "定稿"), ("--prompt", "其他版本"),
                     ("--prompt", text, "--status", "定稿"), ("--prompt-source", "elsewhere.json")]:
            self.cli("set", "--shot", "2", *args, code=3)
            self.assertEqual(self.mf.read_bytes(), before)
        self.cli("set", "--shot", "2", "--prompt", text)
        self.assertEqual([r["status"] for r in self.data()["shots"]], ["定稿", "待核"])
        self.verify(code=1)
        self.cli("set", "--shot", "2", "--status", "定稿")
        self.verify()
        self.bind()
        self.assertEqual(self.data()["prompt_sha256"], manifest.prompt_hash(first))

    def test_order_fallback_is_explicit_and_one_to_one(self):
        self.inventory(("开场", "收尾"))
        self.bind(code=2)
        self.bind("--by-order")
        self.assertEqual([s["prompt_shot"] for s in self.data()["shots"]], ["1", "2"])
        self.verify()
        self.inventory(("2", "收尾"))  # 显式镜号和按 order 的回退撞号
        self.bind("--by-order", code=2)

    def test_versioned_filename_is_not_a_separate_shot(self):
        for i in (1, 2):
            (self.folder / f"{i}.mp4").rename(self.folder / f"段{i:02}_v003.mp4")
        self.rows[0]["shot_number"] = "01"
        self.board(self.rows)
        self.cli("init", "--force")
        self.bind("--by-order")
        rows = self.data()["shots"]
        self.assertEqual([(s["shot"], s["version"], s["prompt_shot"]) for s in rows],
                         [("01", 3, "01"), ("02", 3, "2")])
        self.cli("set", "--shot", "段01_v002", "--status", "定稿", code=2)
        self.cli("set", "--shot", "1", "--status", "定稿")
        self.cli("set", "--shot", "段02_v003", "--status", "定稿")
        self.assertTrue(self.verify()["ok"])
        tracked = {("第1集", "01"), ("第1集", "2")}
        receipts = [{"unit": unit, "shot": shot, "attempt": 3,
                     "artifact": (self.folder / f"段{int(shot):02}_v003.mp4").relative_to(self.root).as_posix(),
                     "prompt_sha256": rows[int(shot)-1]["prompt_sha256"]} for unit, shot in tracked]
        self.assertEqual(manifest.trace_issues(self.root, receipts), [])
        self.assertEqual(review_ledger.expected_shots(self.root, tracked=tracked), ["第1集/01", "第1集/2"])
        receipts[0]["artifact"] = receipts[0]["artifact"].replace("v003", "v002")
        self.assertIn("产物路径", manifest.trace_issues(self.root, receipts)[0])
        (self.folder / "段01_v003.mp4").write_bytes(b"changed")
        self.assertIn("摘要不符", self.verify(code=1)["findings"][0]["msg"])
        before = self.mf.read_bytes()
        self.cli("set", "--shot", "01", "--status", "定稿", code=2)
        self.assertEqual(before, self.mf.read_bytes())

    def test_legacy_stem_cannot_disagree_with_filename_version(self):
        self.inventory(("段01_v003", "段02_v003"))
        data = self.data()
        self.assertTrue(manifest.verify(self.folder, data)["ok"])
        data["shots"][0]["shot"] = "段01_v002"
        self.assertIn("版本号不符", manifest.verify(self.folder, data)["findings"][0]["msg"])

    def test_no_version_guess_or_ambiguous_numeric_bindings(self):
        before = self.mf.read_bytes()
        (self.folder / "段01_v003.mp4").touch()
        self.cli("init", "--force", code=2)
        self.assertEqual(before, self.mf.read_bytes())
        board = [*self.rows, {"shot_number": "01", "prompt_text": "重复镜号"}]
        self.board(board)
        self.bind("--by-order", code=2)
        self.assertTrue(any("重复" in e for e in validate_storyboard.check({"shots": board}, None)[0]))
        with self.assertRaisesRegex(ValueError, "多个任务名"):
            manifest.tracked_shot("第1集", "1", [("第1集", "1"), ("第1集", "段01")])

    def test_order_fallback_accepts_padded_keys_and_rejects_wrong_numeric_id(self):
        for i, row in enumerate(self.rows, 1):
            row["shot_number"] = f"{i:02}"
        self.board(self.rows)
        self.inventory(("开场", "收尾"))
        self.bind("--by-order")
        self.assertEqual([s["prompt_shot"] for s in self.data()["shots"]], ["01", "02"])
        self.verify()
        data = self.data()
        data["shots"][0]["shot"] = "03"
        self.assertFalse(manifest.verify(self.folder, data)["ok"])
        self.inventory(("段03_v003", "收尾"))
        self.bind("--by-order", code=2)

    def test_bind_video_text_separately_from_still(self):
        self.rows[0]["video_prompt"] = "甲举起手，定格。"
        self.board(self.rows)
        self.bind("--prompt-field", "video_prompt", code=2)
        self.rows[1]["video_prompt"] = "乙向门口招手。"
        self.board(self.rows)
        self.bind("--prompt-field", "video_prompt")
        self.assertEqual(self.verify()["prompt_field"], "video_prompt")
        self.rows[0]["prompt_text"] = "改动的是首帧，动态稿未改"
        self.board(self.rows)
        self.verify()
        self.rows[1]["video_prompt"] = "乙背过身。"
        self.board(self.rows)
        changed = self.verify(code=1)["findings"]
        self.assertEqual(len(changed), 1)
        self.assertIn("sb.json#2", changed[0]["msg"])
        self.bind("--prompt-field", "prompt_text", code=2)

    def test_cannot_partially_backfill_invalid_source(self):
        for rows in ([], self.rows[:1], self.rows + [{"shot_number": " 1 ", "prompt_text": "重复"}],
                     [self.rows[0], {"shot_number": 2, "prompt_text": []}],
                     [self.rows[0], {"shot_number": True, "prompt_text": "错号"}]):
            with self.subTest(rows=rows):
                self.board(rows)
                self.bind(code=2)

    def test_same_folder_fences_and_stale_binding(self):
        self.sb = self.folder / "近景.json"
        self.board(self.rows, "utf-8-sig")
        self.bind()
        self.board(self.rows[::-1], "gb18030")
        self.verify()
        self.board(self.rows + [self.rows[0]])
        self.assertIn("重复", self.verify(code=1)["findings"][0]["msg"])
        self.board(self.rows[1:])
        self.assertIn("#1", self.verify(code=1)["findings"][0]["msg"])
        self.sb.unlink()
        self.assertIn("缺失", self.verify(code=1)["findings"][0]["msg"])

    def test_missing_fields_cannot_downgrade_bound_manifest_to_legacy(self):
        self.bind()
        for key in ("prompt_source", "prompt_shot", "prompt_sha256", "prompt_mode"):
            with self.subTest(key=key):
                data = self.data()
                if key == "prompt_mode":
                    del data[key]
                else:
                    del data["shots"][0][key]
                self.assertFalse(manifest.verify(self.folder, data)["ok"])

    def test_same_video_cannot_count_twice(self):
        data = self.data()
        data["shots"][1]["file"] = "./1.mp4"
        self.mf.write_text(json.dumps(data), encoding="utf-8")
        self.assertIn("视频重复登记", self.verify(code=1)["findings"][0]["msg"])

    def test_untrusted_sources_do_not_open_external_files(self):
        self.sb = self.root / "other.json"
        self.board(self.rows)
        self.bind(code=2)
        data = self.data()
        data["prompt_mode"] = "per_shot"
        with patch.object(manifest, "load_storyboard") as read:
            for path in ("../../other.json", "../sub/../../other.json", r"..\..\other.json",
                         str(self.sb), r"C:\other.json", "//server/share/other.json",
                         "C:other.json", "info.txt:foo.json", "_manifest.json", None):
                with self.subTest(path=path):
                    for s in data["shots"]:
                        s.update(prompt_source=path, prompt_shot=s["shot"])
                    self.assertFalse(manifest.verify(self.folder, data)["ok"])
            for s in data["shots"]:
                s["prompt_source"] = "../sb.json"
            with patch.object(Path, "is_symlink", return_value=True):
                self.assertFalse(manifest.verify(self.folder, data)["ok"])
            read.assert_not_called()

    def test_legacy_batch_checks_initial_hash_and_ignores_freeform_source(self):
        self.inventory(("1", "2"), prompt_sha256=manifest.prompt_hash("旧稿"))
        data = self.data()
        for s in data["shots"]:
            s.update(prompt_source="历史记录#第1集", prompt_sha256=manifest.prompt_hash("新稿"))
        with patch.object(manifest, "load_storyboard") as read:
            self.assertFalse(manifest.verify(self.folder, data)["ok"])
            self.assertFalse(manifest.verify(self.folder, data, prompt_sha=manifest.prompt_hash("新稿"))["ok"])
            del data["prompt_sha256"]
            self.assertTrue(manifest.verify(self.folder, data)["ok"])
            for s in data["shots"]:
                s["prompt_sha256"] = "?"
            self.assertFalse(manifest.verify(self.folder, data, strict_hash=True)["ok"])
            read.assert_not_called()
