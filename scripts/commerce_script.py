"""单品短片校验。只读本机真实资料，未登记或无法核对的说法由人复核后再继续。"""
import json
import os
import re
import stat
import unicodedata
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

if __package__:
    from . import check_refs, generation_trace, short_plan, state_io, validate_storyboard
else:
    import check_refs
    import generation_trace
    import short_plan
    import state_io
    import validate_storyboard


META = "02_项目/commerce"
SCRIPT = "03_脚本/脚本.md"
BOARD = "04_分镜/sb.json"
PACKAGING = {"cover": "封面文案", "copy": "发布文案", "tags": "话题标签", "comment": "评论区引导"}


def project_file(root, name):
    """沿用已有位置，返回供带货路径校验及指纹计算使用的相对路径。"""
    return state_io.project_path(root, name).relative_to(root).as_posix()


def release_file(root, name="release.json"):
    return state_io.short_dir(root, "publish") + "/" + name


def _require(condition, label):
    if not condition:
        raise ValueError(label)


def _file(root, name, *, optional=False):
    name = Path(name).as_posix() if isinstance(name, Path) else name
    path = root
    try:
        parts = generation_trace.relative_path(name).split("/")
        for i, part in enumerate(parts):
            path /= part
            try:
                info = path.lstat()
            except FileNotFoundError:
                if optional and i == len(parts) - 1:
                    return None
                raise
            plain = stat.S_ISDIR(info.st_mode) if i < len(parts) - 1 else (
                stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size > 0)
            _require(plain and not _reparse(info), f"{name} 须为工程内独立非空文件，禁用链接")
        return path
    except OSError as exc:
        raise ValueError(f"{name} 缺失或不可读") from exc


def _reparse(info):
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _load(root, name, *, optional=False):
    path = _file(root, name, optional=optional)
    if path is None:
        return None
    try:
        result = generation_trace._json(path)
        _require(isinstance(result, dict), f"{name} 须为对象")
        generation_trace.check_text(json.dumps(result, ensure_ascii=False))
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError(f"{name} 无法核对 JSON，请检查编码、重复字段、凭证和内容") from exc
    if str(name).startswith(META):
        version = result.get("schema_version")
        _require(type(version) is int and version == 1, f"{name} 需要 schema_version=1")
    return result


def init_templates(root, *, new_project=False):
    """创建空模板。文件独占新建，重跑时保留已有资料。"""
    dest = Path(root)
    for part in META.split("/"):
        dest /= part
        dest.mkdir(exist_ok=True)
        info = dest.lstat()
        _require(stat.S_ISDIR(info.st_mode) and not _reparse(info), f"{META} 不可使用目录链接")
    product = dict.fromkeys(("product_id", "shop_id", "market", "sku_id", "platform",
                             "url", "color", "spec"), "")
    product.update(schema_version=1, language="zh-CN", quantity=None, assets=[], claims=[])
    plan = {"schema_version": 1, "sku_id": "", "audio_master": None, "bindings": [],
            "generation_jobs": [], "offer_shots": [], "packaging_claims": {k: [] for k in PACKAGING},
            "disclosure": {"ad": "", "ai": "", "basis": ""}}
    for name, data in (("product.json", product), ("plan.json", plan)):
        try:
            stream = (dest / name).open("x", encoding="utf-8", newline="\n")
        except FileExistsError:
            continue
        with stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    if new_project:
        for name, body in ((SCRIPT, DRAFT), (BOARD, '{"shots": []}\n')):
            try:
                with (root / name).open("x", encoding="utf-8", newline="\n") as stream:
                    stream.write(body)
            except FileExistsError:
                continue


DRAFT = """# 带货短视频脚本

## 钩子

## 场景 1

## 分镜

| 时间 | 镜号 | 画面 | 口播 | 字幕 | 主张 |
|---|---|---|---|---|---|

## 封面文案

## 发布文案

## 话题标签

## 评论区引导
"""


def missing_materials(root):
    """在草稿阶段集中列可判断的缺口。不能替代 validate 的完整检查。"""
    missing = []
    for path, fields in (
            (META + "/product.json", ("shop_id", "product_id", "sku_id", "market", "platform",
                                      "color", "spec", "quantity", "url", "assets", "claims")),
            (META + "/plan.json", ("sku_id", "bindings", "packaging_claims")), (BOARD, ("shots",))):
        try:
            data = _load(root, path)
        except ValueError:
            missing.append(path)
            continue
        missing.extend(f"{path} · {key}" for key in fields if not data.get(key))
        assets = data.get("assets")
        for asset in assets if isinstance(assets, list) else []:
            if not isinstance(asset, dict):
                continue
            try:
                _file(root, asset.get("path"))
            except (ValueError, TypeError):
                missing.append(f"补素材 · {asset.get('asset_id', '?')}")
        if path.endswith("plan.json"):
            if data.get("offer_shots") and not (root / META / "offer.json").is_file():
                missing.append("补报价和适用条件 · offer.json")
            for row in data.get("bindings", []) if isinstance(data.get("bindings"), list) else []:
                if isinstance(row, dict) and row.get("source") == "capture" and (
                        not row.get("asset_id") or not {"start_frame", "end_frame"} <= row.keys()):
                    missing.append(f"补实拍及帧区间 · {row.get('shot_number', '?')}")
    if not (root / SCRIPT).is_file():
        missing.append(SCRIPT)
    return missing


def _text(value, label):
    _require(isinstance(value, str) and value.strip() == value and value.casefold() not in {
        "", "待填写", "待填", "待核", "待补", "待定", "未核", "未知", "无授权", "todo", "tbd",
        "null", "none", "...", "…", "—", "-", "?", "？"}, f"{label} 缺失或仍为占位文字")
    _require(not re.search(r"[\x00-\x1f\u200b-\u200f\ufeff]", value), f"{label} 含不可见字符")
    return value


def _id(value, label):
    value = _text(value, label)
    _require(re.fullmatch(r"[\w.-]{1,128}", value) and value not in (".", ".."), f"{label} 编号无效")
    return value


def _date(row, key, label):
    try:
        time = datetime.fromisoformat(_text(row.get(key), key))
        _require(time.utcoffset() is not None, key)
    except (ValueError, OverflowError) as exc:
        raise ValueError(f"{label}.{key} 须为含时区的 ISO 时间") from exc
    return time


def _index(records, key):
    _require(isinstance(records, list) and records, f"{key} 对应的列表为空或缺失")
    result = {}
    for i, item in enumerate(records):
        _require(isinstance(item, dict), f"第 {i+1} 条 {key} 须为对象")
        name = _id(item.get(key), f"第 {i+1} 条 {key}")
        _require(name not in result, f"重复的 {key} {name}")
        result[name] = item
    return result


def _ref(record, assets, roles, label, key="asset_id"):
    asset_id = _id(record.get(key), f"{label}.{key}")
    _require(asset_id in assets and assets[asset_id]["role"] in roles,
             f"{label}.{key} 缺素材，或角色不是 {'/'.join(roles)}")
    return assets[asset_id]


def _images(root):
    """核对完整图库。check_refs 的同名首选规则不适用于多规格写实片。"""
    def fail(exc):
        raise exc
    seen = set()
    base = root / "01_资产"
    for parent, folders, names in os.walk(base, onerror=fail):
        for p in [Path(parent)] + [Path(parent) / s for s in folders]:
            info = p.lstat()
            _require(stat.S_ISDIR(info.st_mode) and not _reparse(info), "01_资产 包含目录链接")
        for name in names:
            path = Path(name)
            if path.suffix.lower() in check_refs.ASSET_EXTS:
                stem = unicodedata.normalize("NFKC", path.stem).casefold()
                _require(stem not in seen, "01_资产 图片主名重复，须按 SKU 和视角分别命名")
                seen.add(stem)


def _catalog(root, product, until, now, *, _cache=None):
    for key in ("product_id", "shop_id", "sku_id", "market", "platform", "color", "spec"):
        _text(product.get(key), f"product.{key}")
    _require(product["color"] != "色", "product.color 须填写颜色名")
    _require(type(product.get("quantity")) is int and product["quantity"] > 0,
             "product.quantity 须为正整数")
    url = _text(product.get("url"), "product.url")
    try:
        info = urlsplit(url)
        _require(info.scheme == "https" and info.hostname and info.username is None and not info.fragment
                 and not re.search(r"[\s\\]", url) and info.port != 0, "url")
    except ValueError as exc:
        raise ValueError("product.url 须为不含凭证的 HTTPS 商品链接") from exc
    assets = _index(product.get("assets"), "asset_id")
    seen = set()
    for name, row in assets.items():
        label = f"asset {name}"
        _require(row.get("sku_id") == product["sku_id"], f"{label}.sku_id 错款")
        role = _text(row.get("role"), f"{label}.role")
        _require(role in ("image", "capture", "audio", "document", "offer", "style"),
                 f"{label}.role 未知")
        _require(_text(row.get("rights"), f"{label}.rights") not in ("无", "未授权", "未知", "待授权"),
                 f"{label}.rights 缺少授权依据")
        expiry = _date(row, "rights_until", label)
        _require(expiry > now and expiry >= until, f"{label}.rights_until 授权过期或未覆盖窗口")
        path = _text(row.get("path"), f"{label}.path")
        _require(path.startswith("01_资产/") and "\\" not in path and path.casefold() not in seen,
                 f"{label}.path 须为 01_资产 内唯一的相对路径")
        seen.add(path.casefold())
        file = _file(root, path)
        if role == "image":
            _require(file.suffix.lower() in check_refs.ASSET_EXTS, f"{label} 需要商品原图")
        if role == "capture":
            _require(file.suffix.lower() in (".mp4", ".mov", ".webm", ".mkv", ".m4v"),
                     f"{label} 需要实拍视频")
        _require(row.get("sha256") == generation_trace.hash_file(root, path, _cache=_cache),
                 f"{label}.sha256 与文件不符，须重核原件")
    _images(root)
    return assets


def _claims(product, assets):
    claims = _index(product.get("claims"), "claim_id")
    records = {}
    for name, row in claims.items():
        label = f"claim {name}"
        _require(row.get("verified") is True, f"{label}.verified 须为已核实")
        _require(row.get("sku_id", product["sku_id"]) == product["sku_id"], f"{label}.sku_id 错款")
        _text(row.get("locator"), f"{label}.locator")
        text = _text(row.get("text"), f"{label}.text")
        aliases = row.get("phrases", [])
        _require(isinstance(aliases, list), f"{label}.phrases 须为列表")
        phrases = [text] + [_text(s, f"{label}.phrases") for s in aliases]
        role = _ref(row, assets, ("image", "capture", "document"), label)["role"]
        kind = row.get("kind", "fact")
        _require(kind in ("fact", "appearance", "spec", "operation", "performance"), f"{label}.kind 无效")
        if kind == "operation":
            _require(role == "capture", f"{label} 操作须有实拍证据")
        if kind in ("spec", "performance") or any(re.search(
                r"保温|防漏|续航|耐用|承重|实测|抗菌|防水|毫升|\d\s*ml(?![a-z])", s, re.IGNORECASE) for s in phrases):
            _require(role in ("capture", "document"), f"{label} 商品图不能证明规格或性能")
        for phrase in phrases:
            _facts(phrase, product, label)
        records[name] = (phrases, row)
    return records


def _han(number):
    """首期展示值允许 0 至 99999，用于核对标准读法。"""
    _require(0 <= number < 100000, "金额、数量或规格超过当前中文读法范围")
    digits = "零一二三四五六七八九"
    result = ""
    gap = False
    for power in range(4, -1, -1):
        digit = number // 10**power % 10
        if not digit:
            gap = bool(result)
            continue
        if gap:
            result += "零"
        if power != 1 or digit != 1 or result:
            result += digits[digit]
        result += ("", "十", "百", "千", "万")[power]
        gap = False
    return result or "零"


NUMBER = r"(?:\d+(?:\.\d+)?|[一二三四五六七八九十零两百千万点]+)"
UNITS = {"毫升": "ml", "升": "l", "克": "g", "千克": "kg", "公斤": "kg", "毫克": "mg",
         "毫米": "mm", "厘米": "cm", "米": "m"}
SPEC = re.compile(rf"({NUMBER})(毫升|毫克|毫米|厘米|千克|公斤|升|克|米|ml|mg|kg|mm|cm|g|l|m)(?![a-z])")
MONEY = re.compile(rf"[¥￥$€£]|{NUMBER}(?:元|块钱?|角|折|毛)|\d+\.\d+(?![\da-z毫升克厘千米])|"
                   r"优惠|降价|到手价|售价|现价|原价|特价|折扣|包邮|免单|立减|满减|返现|券后|只要\d|CNY|USD",
                   re.IGNORECASE)


def _facts(text, product, label):
    # 只处理约定的单位与词形。其余说法由逐句核过的原文清单约束。
    clean = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).casefold()
    color = product["color"].removesuffix("色")
    colors = re.findall(r"[红橙黄绿青蓝紫金银黑白灰粉棕咖米]色", clean.replace(color + "色", ""))
    _require(not colors, f"{label} 颜色与 product.color 不符")
    qty = product["quantity"]
    for value in re.findall(rf"({NUMBER})(?:件|只|套|双|盒|包|瓶|支|个装|袋|罐)", clean):
        _require(value.replace("两", "二") in (str(qty), _han(qty)), f"{label} 件数与 product.quantity 不符")
    spec = re.sub(r"\s+", "", unicodedata.normalize("NFKC", product["spec"])).casefold()
    valid = set()
    for value, unit in SPEC.findall(spec):
        valid.add((value, UNITS.get(unit, unit)))
        if value[0].isdecimal():
            whole, _, decimal = value.partition(".")
            spoken = _han(int(whole))
            if decimal:
                spoken += "点" + "".join(_han(int(digit)) for digit in decimal)
            valid.add((spoken, UNITS.get(unit, unit)))
    for value, unit in SPEC.findall(clean):
        _require((value.replace("两", "二"), UNITS.get(unit, unit)) in valid,
                 f"{label} 规格与 product.spec 不符")


def _window(plan, now):
    if "window_start" not in plan and "window_end" not in plan:
        return None, now
    start, end = (_date(plan, k, "plan") for k in ("window_start", "window_end"))
    _require(start < end and now < end, "plan.window_end 已到期或展示窗口无效")
    return start, end


def _price(offer, plan, product, assets, start, end, now):
    shots = plan.get("offer_shots", [])
    _require(isinstance(shots, list) and all(isinstance(s, str) for s in shots)
             and len(shots) == len(set(shots)), "plan.offer_shots 须为不重复的镜号列表")
    if offer is None:
        _require(not shots, "plan.offer_shots 缺少 offer.json")
        return None
    _require(shots and start is not None, "offer.json 须明确 offer_shots、window_start 及 window_end")
    _id(offer.get("offer_id"), "offer.offer_id")
    for field in ("sku_id", "shop_id", "market", "url"):
        _require(offer.get(field) == product[field], f"offer.{field} 与商品不符")
    for field in ("product_id", "color", "quantity", "spec", "platform"):
        if field in offer:
            _require(type(offer[field]) is type(product[field]) and offer[field] == product[field],
                     f"offer.{field} 与商品不符")
    _ref(offer, assets, ("offer",), "offer")
    checked, begins, expires = (_date(offer, k, "offer")
                                for k in ("checked_at", "valid_from", "valid_until"))
    _require(checked <= now and begins <= now < expires and begins <= start < end <= expires,
             "offer 需已核实、当前有效并覆盖完整展示窗口 [valid_from,valid_until)")
    amount = offer.get("price_minor")
    _require(offer.get("currency") == "CNY" and type(amount) is int and 0 < amount < 10000000,
             "offer.currency/price_minor 首期仅支持人民币分整数，金额大于 0 且低于十万元")
    conditions = _text(offer.get("conditions"), "offer.conditions")
    yuan, cents = divmod(amount, 100)
    jiao, fen = divmod(cents, 10)
    display = f"{yuan}.{cents:02d}元"
    speech = _han(yuan) + "元"
    if jiao:
        speech += _han(jiao) + "角"
    if fen:
        speech += ("" if jiao else "零") + _han(fen) + "分"
    if conditions != "无":
        display += f"（{conditions}）"
        speech += "，" + conditions
    return {"display": display, "speech": speech}


def _coverage(text, ids, claims, product, label, *, price=None, spoken=False):
    _require(isinstance(ids, list) and all(isinstance(c, str) and c in claims for c in ids)
             and len(ids) == len(set(ids)), f"{label} 主张编号缺失、重复或未核实")
    allowed = {s.rstrip("。") for claim_id in ids for s in claims[claim_id][0]}
    if spoken:
        _require(not re.search(r"\d|[¥￥$]", text), f"{label} 数字和价格须写成中文口播读法")
    count = 0
    for line in text.splitlines():
        line = re.sub(r"^[-*]\s+", "", line.strip())
        # 审核过的完整问答可以原样复用，拆开引用则需分别登记，不从长句中推导授权。
        sentences = [line] if line.rstrip("。") in allowed else re.split(r"(?<=[。！？!?])", line)
        for sentence in sentences:
            sentence = sentence.strip().rstrip("。")
            if not sentence:
                continue
            count += 1
            if price and sentence == price["speech" if spoken else "display"]:
                continue
            _require(not MONEY.search(re.sub(r"\s+", "", unicodedata.normalize("NFKC", sentence))),
                     f"{label} 报价缺失、金额或条件不符，请单列与 offer 一致的整句")
            _facts(sentence, product, label)
            _require(sentence in allowed, f"{label} 存在未经逐句核实的文字，请检查 claim_ids 和 phrases")
    _require(count or not text, f"{label} 没有有效文字")


def _sections(text):
    # 话题中的 #水杯 不是 Markdown 标题。单独口播稿易与表格产生两个事实版本。
    sections = {}
    head = None
    for line in text.splitlines():
        found = re.fullmatch(r"#{1,6}\s+(.+)", line.strip())
        if found:
            head = found[1].strip()
            _require(head not in sections, f"{SCRIPT} 小节重复 {head}")
            sections[head] = []
        elif head is not None and line.strip():
            sections[head].append(line.strip())
    required = {"钩子", "分镜", *PACKAGING.values()}
    for key in sorted(required):
        _require(sections.get(key), f"{SCRIPT} 缺少 {key} 正文")
    _require(not any(re.search("口播|台词|旁白", label) for label in sections),
             f"{SCRIPT} 请将口播集中到分镜表，不另写口播小节")
    return {key: "\n".join(sections[key]) for key in required}


def _table(body):
    lines = body.splitlines()
    _require(len(lines) >= 3, f"{SCRIPT} 分镜表为空")
    headers = short_plan.table_cells(lines[0])
    required = {"时间", "镜号", "画面", "口播", "字幕", "主张"}
    _require(required.issubset(headers) and len(set(headers)) == len(headers),
             "分镜表缺列或重名，须有时间、镜号、画面、口播、字幕、主张")
    sep = short_plan.table_cells(lines[1])
    _require(len(sep) == len(headers) and all(re.fullmatch(r":?-+:?", c) for c in sep),
             "分镜表分隔行有误")
    rows = []
    for n, line in enumerate(lines[2:], 1):
        cells = short_plan.table_cells(line)
        _require(len(headers) == len(cells), f"分镜表第 {n} 行列数与表头不符")
        rows.append(dict(zip(headers, cells)))
    return rows


def _bind(binding, assets, jobs, claims, label):
    _require(binding.get("unit") == "本片", f"{label} unit 须为本片")
    purpose = _text(binding.get("purpose"), f"{label} purpose")
    source = binding.get("source")
    _require(source in ("image", "capture", "generated"), f"{label} source 不支持")
    if source == "generated":
        job_id = _id(binding.get("job_id"), f"{label} job_id")
        _require("asset_id" not in binding and job_id in jobs, f"{label} 生成镜缺少唯一任务绑定")
    else:
        _require("job_id" not in binding, f"{label} 实物素材不能同时绑定生成任务")
        _ref(binding, assets, (source,), label)
    ids = binding.get("claim_ids")
    _require(isinstance(ids, list) and all(isinstance(k, str) and k in claims for k in ids)
             and len(set(ids)) == len(ids), f"{label} claim_ids 缺失、重复或无效")
    operations = [claims[k][1] for k in ids if claims[k][1].get("kind") == "operation"]
    if operations or "proof_group" in binding or re.search("操作|实测|结果|证明", purpose):
        _require(source == "capture", f"{label} 操作或证明须为连续实拍")
        _require(any(claims[k][1]["asset_id"] == binding["asset_id"] for k in ids)
                 and all(c["asset_id"] == binding["asset_id"] for c in operations),
                 f"{label} 操作证据与实拍来源不符")
    return ids


def _operation_groups(rows, claims):
    # 相同操作分为多镜时，显式要求媒体层核对同一组原片的连续入出点。
    for key, (_, claim) in claims.items():
        related = [r["binding"] for r in rows if key in r["binding"]["claim_ids"] and
                   (claim.get("kind") == "operation" or re.search("操作|实测|结果|证明", r["binding"]["purpose"]))]
        if len(related) > 1:
            first = _id(related[0].get("proof_group"), f"claim {key} 多镜操作的 proof_group")
            _require(all(b.get("proof_group") == first for b in related),
                     f"claim {key} 多镜操作须登记同一 proof_group")


def _rows(root, product, plan, sections, claims, assets, target, price):
    table = _table(sections["分镜"])
    board = _load(root, BOARD)
    boards = _index(board.get("shots"), "shot_number")
    bindings = _index(plan.get("bindings"), "shot_number")
    numbers = [_id(row["镜号"], "分镜表镜号") for row in table]
    _require(list(boards) == numbers == list(bindings),
             "镜号与顺序须在脚本、sb.json、plan.bindings 中逐一相符，不可重复或漏镜")
    _require("audio_master" in plan, "plan.audio_master 必填，无声用 null")
    if plan["audio_master"] is not None:
        _ref(plan, assets, ("audio", "capture"), "plan", key="audio_master")
    jobs = {} if plan.get("generation_jobs") == [] else _index(plan.get("generation_jobs"), "job_id")
    _require(set(plan.get("offer_shots", [])) <= set(numbers), "plan.offer_shots 中有不存在的镜号")
    result = []
    cursor = 0.0
    known = {Path(item["path"]).stem for item in assets.values() if item["role"] == "image"}
    for number, row in zip(numbers, table):
        label = f"镜 {number}"
        binding = bindings[number]
        ids = _bind(binding, assets, jobs, claims, label)
        marked = [] if row["主张"] in ("", "无", "-") else re.split(r"[,，、\s]+", row["主张"])
        _require(marked == ids, f"{label} 主张与 plan.claim_ids 不符")
        time = short_plan.SHOT_LINE_RE.fullmatch(row["时间"])
        _require(time, f"{label} 时间须为 0-3s 格式的区间")
        start, end = float(time[1]), float(time[2])
        _require(start == cursor and end <= target and end - start >= short_plan.SHOT_MIN - 1e-9,
                 f"{label} 时间轴断档、重叠、超长或不足 {short_plan.SHOT_MIN:g} 秒")
        cursor = end
        visual = _text(row["画面"], f"{label} 画面")
        shot = boards[number]
        _require(shot.get("prompt_text") in (visual, visual + "无时间码，无字幕。"),
                 f"{label} 画面与 sb.json 的 prompt_text 不符")
        _text(shot.get("scene_id"), f"{label} scene_id")
        for phrase in (visual, shot.get("video_prompt", "")):
            _require(isinstance(phrase, str), f"{label} 画面提示须为文本")
            _require(not MONEY.search(phrase), f"{label} 画面含价格，须移至报价叠层")
            for ref in check_refs.REF_RE.findall(phrase):
                _require(ref in known or check_refs.is_ignored(ref), f"{label} 画面引用未授权商品图")
                if binding["source"] == "image" and not check_refs.is_ignored(ref):
                    _require(ref == Path(assets[binding["asset_id"]]["path"]).stem,
                             f"{label} 画面引用与实际采用的图片不符")
        quote = None
        if number in plan.get("offer_shots", []):
            quote = price
            _require(binding.get("price_text") == quote["display"], f"{label} price_text 报价或条件不符")
        else:
            _require("price_text" not in binding, f"{label} price_text 缺报价或未登记 offer_shots")
        for name in ("口播", "字幕"):
            _coverage(row[name], ids, claims, product, f"{label} {name}", price=quote, spoken=name == "口播")
        _require(short_plan.speaking_chars(row["口播"]) <= short_plan.budget(end - start)["chars"][1],
                 f"{label} 单镜口播超时，请减字或延长该镜")
        result.append({"shot_number": number, "start": start, "end": end, "visual": visual,
                       "spoken": row["口播"], "subtitle": row["字幕"], "binding": binding})
    _require(cursor == target, "分镜时间轴终点与 studio.json 的 target_seconds 不符")
    _operation_groups(result, claims)
    for job_id, job in jobs.items():
        shot = _id(job.get("shot_number"), f"job {job_id}.shot_number")
        _require(shot in bindings and bindings[shot].get("job_id") == job_id,
                 f"plan.generation_jobs {job_id} 来源镜 {shot} 没有对应绑定")
    findings = []
    validate_storyboard.check(board, None, findings=findings,
                              script_scenes=validate_storyboard.read_script_scenes(root / SCRIPT))
    for issue in findings:
        if issue["level"] == "FAIL":
            raise ValueError(f"{BOARD} {issue['rule']} {issue['msg']}")
    return result


def validate(root: Path, now: datetime, *, _cache=None) -> dict:
    """以传入的同一时刻核对脚本、证据与完整展示窗口，不复用历史通过状态。"""
    _require(isinstance(now, datetime) and now.utcoffset() is not None, "now 须包含时区")
    try:
        root = Path(root).resolve(strict=True)
        cfg = _load(root, project_file(root, "studio.json"))
        _require(cfg.get("form") == "short" and cfg.get("profile") == "commerce"
                 and cfg.get("schema") == 3 and cfg.get("layout", "v3") == "v3" and cfg.get("episodes", 1) == 1
                 and cfg.get("aspect", "9:16") == "9:16", "studio.json 须为竖屏 short 且 profile=commerce")
        target = cfg.get("target_seconds")
        _require(type(target) in (float, int) and 0 < target <= 60, "studio.json 的 target_seconds 无效")
        product = _load(root, f"{META}/product.json")
        plan = _load(root, f"{META}/plan.json")
        offer = _load(root, f"{META}/offer.json", optional=True)
        start, end = _window(plan, now)
        assets = _catalog(root, product, end, now, _cache=_cache)
        _require(plan.get("sku_id") == product["sku_id"], "plan.sku_id 与商品不符")
        claims = _claims(product, assets)
        price = _price(offer, plan, product, assets, start, end, now)
        script = _file(root, SCRIPT).read_text(encoding="utf-8-sig")
        generation_trace.check_text(script)
        sections = _sections(script)
        rows = _rows(root, product, plan, sections, claims, assets, float(target), price)
        _coverage(sections["钩子"], rows[0]["binding"]["claim_ids"], claims, product, "钩子")
        _require(any(text.startswith(sections["钩子"]) for text in (rows[0]["spoken"], rows[0]["subtitle"])),
                 "钩子须出现在首镜口播或字幕开头")
        packaging = {key: sections[head] for key, head in PACKAGING.items()}
        refs = plan.get("packaging_claims")
        _require(isinstance(refs, dict) and refs.keys() == PACKAGING.keys(), "plan.packaging_claims 缺四项包装对应关系")
        for name, text in packaging.items():
            _coverage(text, refs[name], claims, product, PACKAGING[name])
        result = short_plan.analyze(script, float(target))
        _require(not result["issues"] and result["segments"] == len(rows),
                 f"{SCRIPT} 请核对口播或分镜时间 " + "、".join(result["issues"]))
        return {"product": product, "plan": plan, "offer": offer, "rows": rows, "assets": assets,
                "packaging": packaging, "target": float(target), "hook": sections["钩子"]}
    except (OSError, UnicodeError, OverflowError, RecursionError) as exc:
        raise ValueError("商品材料路径、内容或编码无效") from exc
