"""商品脚本的确定性校验。示例仅是离线测试记录，不是销售材料。"""
import base64
import hashlib
import json
import re
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

from scripts import commerce_script

NOW = datetime(2026, 12, 21, tzinfo=UTC)
META = Path("02_项目/commerce")
SCRIPT = Path("03_脚本/脚本.md")
BOARD = Path("04_分镜/sb.json")


def _write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _asset(root, name, filename, role, content):
    path = "01_资产/" + filename
    (root / path).write_bytes(content)
    return {"asset_id": name, "path": path, "role": role, "sku_id": "BLUE-500",
            "rights": "离线测试授权记录", "rights_until": "2099-01-01T00:00:00Z",
            "sha256": hashlib.sha256(content).hexdigest()}


def make_fixture(root):
    """生成仅供测试的 6 秒双镜无声工程。两种开场均已登记在 C1。"""
    root = Path(root)
    for folder in ("01_资产", META, "03_脚本", "04_分镜/视频段", "04_分镜/审核",
                   "04_分镜/成片", "04_分镜/废弃", "05_发布", "06_云端AI key"):
        (root / folder).mkdir(parents=True, exist_ok=True)
    _write(root / "studio.json", {"schema": 3, "title": "测试蓝杯", "episodes": 1, "layout": "v3",
                                  "form": "short", "profile": "commerce", "aspect": "9:16",
                                  "target_seconds": 6, "model": "seedance-2.5"})
    image = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
                             "+A8AAQUBAScY42YAAAAASUVORK5CYII=")
    product = {"schema_version": 1, "product_id": "CUP", "shop_id": "shop", "sku_id": "BLUE-500",
               "platform": "抖音", "market": "CN", "url": "https://example.org/CUP/BLUE-500",
               "color": "蓝色", "quantity": 1, "spec": "500 mL",
               "assets": [_asset(root, "front", "front.png", "image", image),
                          _asset(root, "spec", "spec.txt", "document", b"BLUE-500 500 mL x 1")],
               "claims": [
                   {"claim_id": "C1", "text": "蓝色杯身", "asset_id": "front",
                    "locator": "杯身正面", "verified": True,
                    "phrases": ["先看蓝色杯身", "蓝色款，看这里", "蓝色杯子", "#蓝色水杯", "喜欢蓝色吗？"]},
                   {"claim_id": "C2", "text": "蓝色 500 mL", "asset_id": "spec",
                    "locator": "规格第 1 行", "verified": True, "phrases": ["蓝色五百毫升"]}]}
    _write(root / META / "product.json", product)
    _write(root / META / "plan.json", {
        "schema_version": 1, "sku_id": "BLUE-500", "audio_master": None,
        "bindings": [{"unit": "本片", "shot_number": f"0{n}", "purpose": purpose,
                      "source": "image", "asset_id": "front", "claim_ids": [f"C{n}"]}
                     for n, purpose in enumerate(("外观", "选款"), 1)],
        "generation_jobs": [], "offer_shots": [],
        "packaging_claims": {"cover": ["C1"], "copy": ["C2"], "tags": ["C1"], "comment": ["C1"]}})
    visuals = ["近景，@front 蓝色杯身朝向镜头，左窗柔光。", "中景，@front 蓝色水杯直立于桌面，侧光。"]
    _write(root / BOARD, {"shots": [{"shot_number": f"0{n}", "scene_id": "S1",
                                     "prompt_text": line + "无时间码，无字幕。"}
                                    for n, line in enumerate(visuals, 1)]})
    (root / SCRIPT).write_text(f"""# 测试
## 钩子
先看蓝色杯身
## 场景 1
桌面。
## 分镜
| 时间 | 镜号 | 画面 | 口播 | 字幕 | 主张 |
|---|---|---|---|---|---|
| 0-3s | 01 | {visuals[0]} | | 先看蓝色杯身 | C1 |
| 3-6s | 02 | {visuals[1]} | | 蓝色 500 mL | C2 |
## 封面文案
蓝色杯子
## 发布文案
蓝色 500 mL
## 话题标签
#蓝色水杯
## 评论区引导
喜欢蓝色吗？
""", encoding="utf-8")
    return root


class CommerceScriptTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = make_fixture(Path(folder.name))
        self.product = self.root / META / "product.json"
        self.plan = self.root / META / "plan.json"
        self.script = self.root / SCRIPT
        self.offer = self.root / META / "offer.json"

    def validate(self):
        return commerce_script.validate(self.root, NOW)

    def test_valid(self):
        data = self.validate()
        self.assertEqual(data["target"], 6)
        self.assertEqual(data["packaging"]["tags"], "#蓝色水杯")
        self.assertEqual(data["rows"][1]["subtitle"], "蓝色 500 mL")
        self.assertIsNone(data["offer"])

    def test_published_example_after_replacing_placeholder_rights_and_checksums(self):
        path = Path(__file__).resolve().parents[1] / "references/commerce-script.md"
        doc = path.read_text(encoding="utf-8")
        product, board, plan = [json.loads(s) for s in re.findall(r"```json\n(.*?)\n```", doc, re.DOTALL)]
        self.script.write_text(re.search(r"```markdown\n(.*?)\n```", doc, re.DOTALL)[1], encoding="utf-8")
        _write(self.root / BOARD, board)
        _write(self.plan, plan)
        approved = _read(self.product)
        # 此例按新作品的投放清单放置原件，其他用例仍覆盖旧版扁平资产库。
        for name, folder in (("front.png", "商品原图"), ("spec.txt", "规格证明")):
            source = self.root / "01_资产" / name
            dest = source.parent / folder
            dest.mkdir()
            source.rename(dest / name)
        _write(self.product, product)
        with self.assertRaisesRegex(ValueError, "rights"):
            self.validate()
        for row, source in zip(product["assets"], approved["assets"]):
            for k in ("rights", "rights_until", "sha256"):
                row[k] = source[k]
        for claim in product["claims"]:
            claim["verified"] = True
        _write(self.product, product)
        self.assertEqual(len(self.validate()["rows"]), 2)

    def test_binds_visible_image_and_does_not_follow_hardlinks(self):
        data = _read(self.product)
        data["assets"].append(_asset(self.root, "back", "back.png", "image", b"test"))
        _write(self.product, data)
        self.changes(self.plan, [('"asset_id": "front"', '"asset_id": "back"', "图片不符")])
        try:
            (self.root / "copy.txt").hardlink_to(self.root / "01_资产/spec.txt")
        except OSError:
            self.skipTest("测试文件系统不支持硬链接")
        with self.assertRaisesRegex(ValueError, "禁用链接"):
            self.validate()

    def changes(self, path, cases):
        original = path.read_text(encoding="utf-8")
        for old, new, expected in cases:
            with self.subTest(field=old, replacement=new):
                self.assertIn(old, original)
                path.write_text(original.replace(old, new, 1), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, expected):
                    self.validate()
        path.write_text(original, encoding="utf-8")

    def test_templates_block_and_preserve_data(self):
        original = self.product.read_bytes()
        self.plan.unlink()
        commerce_script.init_templates(self.root)
        self.assertEqual(self.product.read_bytes(), original)
        self.assertEqual(_read(self.plan)["bindings"], [])
        with self.assertRaisesRegex(ValueError, "sku_id"):
            self.validate()
        self.product.unlink()
        commerce_script.init_templates(self.root)
        with self.assertRaisesRegex(ValueError, "product_id"):
            self.validate()

    def test_identity_provenance_and_rights(self):
        self.changes(self.product, [
            ('"product_id": "CUP"', '"product_id": "CUP", "product_id": "CUP"', "JSON"),
            ('"schema_version": 1', '"schema_version": true', "schema_version"),
            ('"quantity": 1', '"quantity": true', "quantity"),
            ('"sku_id": "BLUE-500"', '"sku_id": "RED-500"', "sku_id"),
            ('"color": "蓝色"', '"color": "白色"', "颜色"),
            ('"spec": "500 mL"', '"spec": "300 mL"', "规格"),
            ('"verified": true', '"verified": 1', "verified"),
            ('"role": "image"', '"role": "style"', "角色"),
            ('"asset_id": "spec"', '"asset_id": "front"', "重复"),
            ('"claim_id": "C2"', '"claim_id": "C1"', "重复"),
            ("离线测试授权记录", "待补", "rights"),
            ("2099-01-01T00:00:00Z", "2026-12-21T08:00:00+08:00", "授权过期"),
            ("2099-01-01T00:00:00Z", "2099-01-01T00:00:00", "时区"),
            ("https://example.org", "http://example.org", "HTTPS"),
            ("01_资产/front.png", "01_资产/../front.png", "路径"),
            ('"claims": [', '"claims": [null,', "claim_id"),
            ("杯身正面", "…", "locator"),
            ("先看蓝色杯身", "两件蓝色杯子", "件数"),
            ("先看蓝色杯身", "保温八小时", "性能"),
        ])
        (self.root / "01_资产/front.png").write_bytes(b"replaced")
        with self.assertRaisesRegex(ValueError, "sha256"):
            self.validate()

    def test_approved_question_and_answer_must_remain_intact(self):
        product = _read(self.product)
        product["claims"][0]["phrases"].append("什么颜色？看蓝色杯身。")
        _write(self.product, product)
        text = self.script.read_text(encoding="utf-8").replace("先看蓝色杯身", "什么颜色？看蓝色杯身。")
        self.script.write_text(text, encoding="utf-8")
        self.assertEqual(self.validate()["hook"], "什么颜色？看蓝色杯身。")
        self.script.write_text(text.replace("什么颜色？", ""), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "镜 01 字幕"):
            self.validate()

    def test_duplicate_image_names(self):
        duplicate = self.root / "01_资产/other"
        duplicate.mkdir()
        (duplicate / "FRONT.jpg").write_bytes(b"fake")
        with self.assertRaisesRegex(ValueError, "主名重复"):
            self.validate()

    def test_board_and_binding_alignment(self):
        self.changes(self.script, [
            (" | 01 |", " | 02 |", "镜号"), ("0-3s", "0-1s", "镜 01 时间轴"),
            ("3-6s", "3.01-6s", "镜 02 时间轴"), ("3-6s", "3-5s", "终点"),
            (" | C2 |", " | C1 |", "镜 02 主张"), ("## 分镜", "## 附录", "分镜"),
            ("镜号 | 画面", "镜号 | 镜号", "缺列或重名"), ("杯身朝向", "杯身背向", "镜 01 画面"),
            ("## 场景 1", "## 场景 2", "C11"),
        ])
        self.changes(self.plan, [
            ('"本片"', '"第1集"', "unit"), ('"source": "image"', '"source": "other"', "source"),
            ('"audio_master": null', '"audio_master": "front"', "audio_master"),
            ('"generation_jobs": []', '"generation_jobs": [{}]', "job_id"),
            ('"generation_jobs": []', '"generation_jobs": [{"job_id":"j","shot_number":"02"}]', "来源镜"),
            ('"asset_id": "front"', '"asset_id": "spec"', "镜 01"),
            ('"offer_shots": []', '"offer_shots": ["01"]', "offer.json"),
            ('"purpose": "外观"', '"purpose": "实测"', "实拍"),
        ])
        self.changes(self.root / BOARD, [
            ('"shot_number": "02"', '"shot_number": "01"', "重复"),
            ('"shot_number": "01"', '"shot_number": "1"', "镜号"),
            ('"scene_id": "S1"', '"scene_id": ""', "scene_id"),
        ])

    def test_public_text_is_checked_for_every_surface(self):
        self.changes(self.script, [
            ("先看蓝色杯身", "先看白色杯身", "钩子"),
            ("蓝色 500 mL", "蓝色 300 mL", "镜 02 字幕"),
            ("蓝色 500 mL", "蓝色 500 mL。绝对不漏！", "镜 02 字幕"),
            ("蓝色杯子", "买一送一", "封面文案"),
            ("蓝色杯子", "。。。", "封面文案"),
            ("## 发布文案\n蓝色 500 mL", "## 发布文案\n蓝色 500 mL。只要19.90元", "发布文案"),
            ("#蓝色水杯", "#到手价九元", "话题标签"),
            ("喜欢蓝色吗？", "喜欢蓝色吗？另送一个。", "评论区引导"),
            ("## 场景 1", "## 口播\n无证据的第二套说法\n## 场景 1", "口播"),
            (" | | 蓝色 500", " | 白色三百毫升 | 蓝色 500", "镜 02 口播"),
            (" | | 蓝色 500", " | 蓝色500毫升 | 蓝色 500", "读法"),
        ])
        self.script.write_text(self.script.read_text(encoding="utf-8").replace(
            " | | 蓝色 500", " | 蓝色五百毫升 | 蓝色 500"), encoding="utf-8")
        data = self.validate()
        self.assertEqual(data["rows"][1]["spoken"], "蓝色五百毫升")
        self.assertIsNone(data["plan"]["audio_master"])

    def priced(self):
        product = _read(self.product)
        product["assets"].append(_asset(self.root, "quote", "price.txt", "offer", b"1990 CNY minor"))
        _write(self.product, product)
        plan = _read(self.plan)
        plan.update(window_start="2026-12-21T00:00:00Z", window_end="2026-12-22T00:00:00Z",
                    offer_shots=["02"])
        plan["bindings"][1]["price_text"] = "19.90元（满两件）"
        _write(self.plan, plan)
        _write(self.offer, {"schema_version": 1, "offer_id": "price", "shop_id": "shop", "market": "CN",
                            "sku_id": "BLUE-500", "url": product["url"], "currency": "CNY", "price_minor": 1990,
                            "conditions": "满两件", "asset_id": "quote", "checked_at": "2026-12-20T23:30:00Z",
                            "valid_from": "2026-12-21T08:00:00+08:00", "valid_until": "2026-12-22T00:00:00Z"})
        self.script.write_text(self.script.read_text(encoding="utf-8").replace(
            " | | 蓝色 500", " | 十九元九角，满两件。 | 蓝色 500"), encoding="utf-8")

    def test_offer_window_context_and_amount(self):
        self.priced()
        self.assertEqual(self.validate()["offer"]["price_minor"], 1990)
        with self.assertRaisesRegex(ValueError, "到期"):
            commerce_script.validate(self.root, datetime(2026, 12, 22, tzinfo=UTC))
        self.changes(self.offer, [
            ("1990", "1991", "price_text"), ("1990", "19.90", "price_minor"),
            ("1990", "true", "price_minor"), ("CNY", "USD", "currency"),
            ('"CN"', '"US"', "market"), ('"shop"', '"another"', "shop_id"),
            ('"BLUE-500"', '"OTHER"', "sku_id"), ("example.org", "example.net", "url"),
            ('"quote"', '"spec"', "offer.asset_id"), ("满两件", "无", "price_text"),
            ("2026-12-20T23:30:00Z", "2026-12-21T00:00:01Z", "已核实"),
            ("2026-12-22T00:00:00Z", "2026-12-21T23:59:59Z", "窗口"),
            ("2026-12-22T00:00:00Z", "2026-12-21T00:00:00Z", "窗口"),
        ])
        self.changes(self.script, [
            ("十九元九角，满两件", "19.90元，满两件", "读法"),
            ("十九元九角，满两件", "十九元九角", "报价"),
            ("十九元九角，满两件", "十八元九角，满两件", "报价"),
        ])
        self.changes(self.plan, [
            ("19.90元（满两件）", "19.90元", "price_text"),
            ("2026-12-22T00:00:00Z", "2026-12-22T00:00:01Z", "窗口"),
        ])
        self.changes(self.product, [
            ("2099-01-01T00:00:00Z", "2026-12-21T15:59:59Z", "未覆盖"),
        ])

    def test_multi_shot_proof_and_shared_generated_job(self):
        plan = _read(self.plan)
        for b in plan["bindings"]:
            b.pop("asset_id")
            b.update(source="generated", job_id="one")
        plan["generation_jobs"] = [{"job_id": "one", "shot_number": "01"}]
        _write(self.plan, plan)
        self.assertEqual(len(self.validate()["rows"]), 2)
        product = _read(self.product)
        product["assets"].append(_asset(self.root, "take", "take.mp4", "capture", b"metadata only"))
        product["claims"].append({"claim_id": "C3", "kind": "operation", "text": "按下",
                                  "asset_id": "take", "verified": True, "locator": "第 0 至 144 帧"})
        _write(self.product, product)
        for b in plan["bindings"]:
            b["claim_ids"].append("C3")
        _write(self.plan, plan)
        text = self.script.read_text(encoding="utf-8").replace("C1 |", "C1,C3 |").replace("C2 |", "C2,C3 |")
        self.script.write_text(text, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "实拍"):
            self.validate()
        for i, b in enumerate(plan["bindings"]):
            b.pop("job_id")
            b.update(source="capture", asset_id="take", start_frame=i * 72, end_frame=(i + 1) * 72)
        plan["generation_jobs"] = []
        _write(self.plan, plan)
        with self.assertRaisesRegex(ValueError, "proof_group"):
            self.validate()
        for b in plan["bindings"]:
            b["proof_group"] = "press"
        _write(self.plan, plan)
        self.assertEqual(len(self.validate()["rows"]), 2)
