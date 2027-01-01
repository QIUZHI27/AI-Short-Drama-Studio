"""从用户选择目录到放入素材、正式建档。所有写入只发生在临时作品中。"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import studio


SHORT = {f"01_资产/{name}" for name in ("脚本资料", "角色", "场景", "道具", "实拍视频", "参考", "音频", "已有分镜", "授权凭证")}
DRAMA = ({f"01_原始素材投放区/{name}" for name in ("原著", "已有剧本", "参考资料", "已有分镜", "授权凭证", "实拍视频")}
         | {f"05_资产/{name}" for name in ("角色", "场景", "道具", "音频")})
COMMERCE = {f"01_资产/{name}" for name in
            ("商品原图", "实拍视频", "规格证明", "报价凭证", "授权凭证", "音频", "风格参考", "脚本资料", "品牌素材", "已有分镜")}
CASES = (("做短视频", "short", SHORT), ("做短剧", "drama", DRAMA), ("做带货视频", "short", COMMERCE))


class Intake(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "新作品 A&B's"

    def execute(self, argv, *, reject=False):
        result = subprocess.run(argv, cwd=self.base, capture_output=True, timeout=30, encoding="utf-8",
                                env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1"))
        message = result.stdout + result.stderr
        self.assertNotIn("Traceback", message)
        self.assertEqual(result.returncode != 0, reject, message)
        return result.stdout

    def call(self, operation, *args, reject=False):
        return self.execute([sys.executable, str(studio.HERE / "studio.py"), operation, str(self.root), *args],
                            reject=reject)

    def snapshot(self):
        return {p.relative_to(self.root): p.read_bytes() if p.is_file() else None
                for p in self.root.rglob("*")}

    def test_first_question_requires_a_destination_for_all_three_workflows(self):
        for query, _, _ in CASES:
            with self.subTest(query=query):
                plan = studio.route_request(query)
                self.assertEqual(plan.get("next_step"), "ask_root", plan)
                self.assertTrue(plan["question"].strip())
                self.assertNotIn("prepare", plan)
                self.assertNotIn("init_if_requested", plan)

    def test_routes_give_executable_directory_only_guides_and_count_only_the_received_files(self):
        for query, form, expected in CASES:
            with self.subTest(query=query):
                self.root = self.base / (query + " A&B's")
                if form == "drama":
                    self.root.mkdir()
                existed = self.root.exists()
                plan = studio.route_request(query, self.root)
                self.assertEqual(plan.get("next_step"), "prepare", plan)
                self.assertNotIn("init_if_requested", plan)
                argv = plan["prepare"]
                self.assertIn("--json", argv)
                self.assertIn("prepare", argv)
                self.assertEqual(self.root.exists(), existed)
                self.assertFalse(self.snapshot())
                report = json.loads(self.execute(argv))
                self.assertEqual(Path(report["root"]), self.root)
                self.assertEqual(report["form"], form)
                self.assertEqual(report["next_step"], "await_materials")
                self.assertNotIn("init", report)
                self.assertCountEqual([item["relative"].rstrip("/") for item in report["guide"]], expected)
                for item in report["guide"]:
                    folder = Path(item["path"])
                    self.assertTrue(folder.is_absolute() and folder.is_dir())
                    self.assertEqual(folder, self.root / item["relative"])
                    self.assertTrue(item["label"].strip())
                    self.assertEqual(item["count"], 0)
                self.assertFalse(any(p.is_file() for p in self.root.rglob("*")))
                self.assertCountEqual(report["directories"],
                                      [p.relative_to(self.root).as_posix() for p in self.root.rglob("*")])
                self.assertEqual(studio.route_request(query, self.root)["prepare"], argv)
                status = json.loads(self.call("status", "--brief", "--json"))
                self.assertEqual(status["guide"]["kind"], "intake")
                self.assertIn("prepare", status["guide"]["argv"])
                self.assertFalse(any(p.is_file() for p in self.root.rglob("*")))
                first = report["guide"][0]
                intake = Path(first["path"])
                (intake / "分组").mkdir()
                for name in ("原件 A.txt", "分组/原件 B.txt"):
                    (intake / name).write_text("同内容保留两份", encoding="utf-8")
                (intake / "空文件.txt").touch()
                (intake / "Thumbs.db").write_bytes(b"ignore")
                before = self.snapshot()
                again = json.loads(self.execute(argv))
                self.assertEqual(again["created"], 0)
                counts = {g["relative"]: 0 for g in report["guide"]}
                counts[first["relative"]] = 2
                self.assertEqual({g["relative"]: g["count"] for g in again["guide"]}, counts)
                self.assertEqual(before, self.snapshot())

    def test_three_workflows_block_duplicates_and_wrong_categories_before_writing(self):
        for query, form, _ in CASES:
            with self.subTest(query=query):
                self.root = self.base / query
                flags = ["--form", form, "--json"]
                flags += ["--target", "15"] if form == "short" else ["--episodes", "2"]
                if "带货" in query:
                    flags += ["--profile", "commerce"]
                report = json.loads(self.call("prepare", *flags))
                self.assertEqual(len(report["directories"]),
                                 {"做短视频": 34, "做短剧": 65, "做带货视频": 36}[query])
                for base in (["04_分镜"] if form == "short" else ["07_分镜/第1集", "07_分镜/第2集"]):
                    for path in ("历史版本/片段", "历史版本/整片", "审核/审核记录"):
                        self.assertTrue((self.root / base / path).is_dir())
                inputs = {Path(g["path"]).name: Path(g["path"]) for g in report["guide"]}
                photo = inputs["商品原图" if "带货" in query else "角色"] / "主图.png"
                misplaced = inputs["音频"] / "文件.png"
                for p in (photo, misplaced):
                    p.write_bytes(b"sample")
                before = self.snapshot()
                plan = json.loads(self.call("prepare", *flags, "--materials", "ready"))
                self.assertEqual(plan["next_step"], "resolve_materials")
                self.assertNotIn("init", plan)
                self.assertEqual(len(plan["audit"]["duplicates"]), 1)
                self.assertTrue(plan["audit"]["misplaced"][0]["target"])
                self.call("init", *[v for v in flags if v != "--json"], reject=True)
                self.assertEqual(before, self.snapshot())
                misplaced.unlink()
                plan = json.loads(self.call("prepare", *flags, "--materials", "ready"))
                self.assertIn("init", plan)
                photo.write_bytes(b"changed")
                self.execute(plan["init"], reject=True)
                self.assertEqual(list(p for p in self.root.rglob("*") if p.is_file()), [photo])
                accepted = json.loads(self.call("prepare", *flags, "--materials", "ready"))
                self.execute(accepted["init"])
                brief = next(self.root.rglob("brief.md")).read_text(encoding="utf-8")
                self.assertIn("收件 1 份", brief)
                self.assertIn(photo.relative_to(self.root).as_posix(), brief)
                self.assertIn("总集数：2 集" if form == "drama" else "目标时长：15 秒", brief)
                self.assertEqual([p for p in self.root.rglob("*.png")], [photo])

    def test_prepared_shop_can_be_activated_without_overwriting_product_inputs(self):
        flags = ("--form", "short", "--profile", "commerce", "--json")
        ready = (*flags, "--materials", "ready")
        self.call("prepare", *ready, reject=True)
        self.assertFalse(self.root.exists())
        self.call("prepare", *flags)
        empty = json.loads(self.call("prepare", *ready))
        self.assertEqual(empty["next_step"], "await_materials")
        self.assertNotIn("init", empty)
        source = self.root / "01_资产/商品原图/商品.png"
        source.write_bytes(b"original")
        before = self.snapshot()
        prompt = json.loads(self.call("prepare", *ready))
        self.assertEqual(prompt["next_step"], "confirm_target")
        self.assertNotIn("init", prompt)
        confirmed = json.loads(self.call("prepare", *ready, "--target", "15"))
        self.assertEqual(confirmed["next_step"], "verify_materials")
        self.assertEqual(before, self.snapshot())
        self.execute(confirmed["init"])
        cfg = studio.load_config(self.root)
        self.assertEqual((cfg["form"], cfg["profile"], cfg["target_seconds"]), ("short", "commerce", 15))
        self.assertEqual(source.read_bytes(), b"original")
        brief = (self.root / "02_项目/brief.md").read_text(encoding="utf-8")
        self.assertNotIn(str(self.root), brief)
        for folder in COMMERCE:
            self.assertIn(f"](../{folder}/)", brief)
        for path in ("02_项目/commerce/product.json", "02_项目/commerce/plan.json", "03_脚本/脚本.md"):
            self.assertTrue((self.root / path).is_file(), path)

    def test_prepared_drama_can_grow_before_activation(self):
        self.call("prepare", "--form", "drama", "--json")
        self.assertTrue((self.root / "04_剧本/第1集").is_dir())
        self.assertFalse((self.root / "04_剧本/第2集").exists())
        original = self.root / "01_原始素材投放区/原著/原书.txt"
        original.write_bytes(b"source")
        prompt = json.loads(self.call("prepare", "--form", "drama", "--materials", "ready", "--json"))
        self.assertEqual(prompt["next_step"], "confirm_episodes")
        self.assertNotIn("init", prompt)
        self.call("prepare", "--form", "drama", "--episodes", "3", "--json")
        for stage in ("04_剧本", "07_分镜"):
            self.assertEqual({p.name for p in (self.root / stage).glob("第*集")}, {"第1集", "第2集", "第3集"})
        self.assertEqual([p for p in self.root.rglob("*") if p.is_file()], [original])
        self.assertEqual(original.read_bytes(), b"source")
        before = self.snapshot()
        self.call("prepare", "--form", "drama", "--json")
        self.call("prepare", "--form", "drama", "--episodes", "1", reject=True)
        self.assertEqual(self.snapshot(), before)

    def test_pending_status_does_not_leave_files_that_prevent_confirmation(self):
        args = ("--form", "short", "--target", "15", "--json")
        self.call("prepare", *args)
        before = self.snapshot()
        for operation, opts in (("board", ()), ("check", ("--incremental",)), ("files", ("--apply",))):
            self.call(operation, *opts, reject=True)
            self.assertEqual(self.snapshot(), before)
        plan = json.loads(self.call("prepare", *args, "--materials", "none"))
        self.assertIn("init", plan)

    def test_resume_repairs_missing_input_folder_and_does_not_accept_archives(self):
        query = "做20秒短视频"
        self.execute(studio.route_request(query, self.root)["prepare"])
        (self.root / "01_资产/角色").rmdir()
        old = self.root / "01_资产/参考/备份"
        old.mkdir()
        (old / "旧版.png").write_bytes(b"fixture")
        argv = studio.route_request(query, self.root)["prepare"]
        self.assertEqual(json.loads(self.execute(argv))["created"], 1)
        self.assertTrue((self.root / "01_资产/角色").is_dir())
        self.assertNotIn("init", json.loads(self.execute([*argv, "--materials", "ready"])))

    def test_shop_distinguishes_evidence_from_product_footage(self):
        args = ("--form", "short", "--profile", "commerce", "--target", "15", "--json")
        self.call("prepare", *args)
        for rel in ("授权凭证/许可.png", "报价凭证/价格.png", "音频/配音.wav", "风格参考/示例.mp4"):
            (self.root / "01_资产" / rel).write_bytes(rel.encode())
        plan = json.loads(self.call("prepare", *args, "--materials", "ready"))
        self.execute(plan["init"])
        assets = studio.collect(self.root)["stages"][5]
        self.assertEqual(assets["done"], 0)
        self.assertIn("商品原图或实拍视频", assets["detail"])
        self.assertIn("音频 1 件", assets["detail"])
        (self.root / "01_资产/实拍视频/开箱.mp4").write_bytes(b"fixture")
        assets = studio.collect(self.root)["stages"][5]
        self.assertEqual(assets["done"], 1)
        self.assertIn("素材 1 件", assets["detail"])

    def test_existing_ordinary_short_cannot_be_turned_into_a_shop_or_drama(self):
        self.call("init", "--form", "short", "--target", "20")
        before = self.snapshot()
        for operation in ("prepare", "init"):
            for args in (("--form", "short", "--profile", "commerce"), ("--form", "drama")):
                with self.subTest(operation=operation, args=args):
                    self.call(operation, *args, reject=True)
                    self.assertEqual(before, self.snapshot())

    def test_pending_profile_stays_bound_to_the_chosen_directories(self):
        shop = ("--profile", "commerce")
        for selected, other in ((shop, ()), ((), shop)):
            with self.subTest(selected=selected):
                self.root = self.base / ("带货片" if selected else "普通短片")
                self.call("prepare", "--form", "short", *selected)
                before = self.snapshot()
                for operation in ("prepare", "init"):
                    self.call(operation, "--form", "short", *other, reject=True)
                    self.assertEqual(self.snapshot(), before)

    def test_explicit_use_of_provided_content_does_not_require_a_local_file(self):
        args = ("--form", "short", "--target", "60", "--json")
        self.call("prepare", *args)
        before = self.snapshot()
        plan = json.loads(self.call("prepare", *args, "--materials", "provided"))
        self.assertEqual(plan["next_step"], "verify_materials")
        self.assertIn("init", plan)
        self.assertEqual(self.snapshot(), before)

    def test_nested_project_or_misplaced_file_blocks_activation(self):
        flags = ("--form", "short", "--target", "30", "--json")
        self.call("prepare", *flags)
        nested = self.root / "01_资产/参考/嵌套"
        self.execute([sys.executable, str(studio.HERE / "studio.py"), "prepare", str(nested), *flags],
                     reject=True)
        self.assertFalse(nested.exists())
        (self.root / "原件.txt").write_bytes(b"source")
        before = self.snapshot()
        self.call("prepare", *flags, "--materials", "ready", reject=True)
        self.call("init", "--form", "short", "--target", "30", reject=True)
        self.assertEqual(self.snapshot(), before)

    def test_provided_scope_and_plain_text_receipt_do_not_hide_existing_materials(self):
        flags = ("--form", "short", "--target", "25")
        self.call("prepare", *flags)
        (self.root / "01_资产/脚本资料/自备原稿.txt").write_text("待选稿", encoding="utf-8")
        self.assertIn("自备原稿.txt", self.call("prepare", *flags, "--materials", "provided"))
        none = json.loads(self.call("prepare", *flags, "--materials", "none", "--json"))
        self.assertNotIn("init", none)
        result = json.loads(self.call("prepare", *flags, "--materials", "provided", "--json"))
        self.execute(result["init"])
        self.assertIn("只用用户已给内容", studio.collect(self.root)["guide"]["reason"])
        self.assertIn("01_资产/脚本资料/", (self.root / "03_脚本/脚本.md").read_text(encoding="utf-8"))

    def test_invalid_arguments_and_unrelated_paths_never_create_a_partial_project(self):
        for args in (("--form", "short", "--episodes", "2"), ("--form", "drama", "--episodes", "0"),
                     ("--form", "short", "--target", "0"), ("--form", "short", "--target", "61"),
                     ("--form", "drama", "--profile", "commerce"), ("--form", "replica")):
            with self.subTest(args=args):
                self.call("prepare", *args, reject=True)
                self.assertFalse(self.root.exists())
        self.root.mkdir()
        file = self.root / "私人文件.txt"
        file.write_bytes(b"unrelated")
        self.call("prepare", "--form", "short", "--json", reject=True)
        self.assertEqual(self.snapshot(), {Path(file.name): b"unrelated"})

    def test_activation_rechecks_original_directory_before_writing(self):
        flags = ("--form", "short", "--target", "20", "--json")
        self.call("prepare", *flags)
        argv = json.loads(self.call("prepare", *flags, "--materials", "none"))["init"]
        self.assertIn("--from-prepared", argv)
        before = self.snapshot()
        for link in (self.root, self.root.parent):
            with patch.object(Path, "is_symlink", lambda path: path == link), \
                    patch.object(sys, "argv", argv[1:]), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit) as result:
                studio.main()
            self.assertEqual(result.exception.code, 2)
            self.assertEqual(self.snapshot(), before)
        self.root.rename(self.base / "原工程")
        self.execute(argv, reject=True)
        self.assertFalse(self.root.exists())
        self.root.mkdir()
        self.execute(argv, reject=True)
        self.assertFalse(self.snapshot())

    def test_redirected_asset_directory_is_refused_before_writing(self):
        self.call("prepare", "--form", "short", "--json")
        link = self.root / "01_资产"
        outside = self.base / "其他资料"
        outside.mkdir()
        link.rename(self.base / "原素材")
        probe = contextlib.nullcontext()
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise
            # 普通 Windows 用户可能无符号链接权限，替换探测结果并走完整 CLI。
            link.mkdir()
            probe = patch.object(Path, "is_symlink", lambda p: p == link)
        before = self.snapshot()
        argv = ["studio.py", "prepare", str(self.root), "--form", "short", "--json"]
        with probe, patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exit_code:
            studio.main()
        self.assertNotEqual(exit_code.exception.code, 0)
        self.assertFalse(list(outside.iterdir()))
        self.assertEqual(before, self.snapshot())
