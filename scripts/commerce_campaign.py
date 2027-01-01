"""单变量带货活动。只读预览、独立版本工程和按已发布成片核验的聚合复盘。"""
import csv
import hashlib
import os
import re
import shutil
import stat
import tempfile
from contextlib import nullcontext
from datetime import UTC, datetime
from decimal import Decimal
from functools import wraps
from pathlib import Path

if __package__:
    from . import (
        commerce_jobs,
        commerce_script,
        quality_report,
        short_plan,
        state_io,
        studio,
    )
    from . import generation_trace as trace
    from .commerce_script import BOARD, SCRIPT, _file, _load
else:
    import commerce_jobs
    import commerce_script
    import generation_trace as trace
    import quality_report
    import short_plan
    import state_io
    import studio
    from commerce_script import BOARD, SCRIPT, _file, _load

CAMPAIGN = "campaign.json"
LOCKED = "campaign-plan.json"
META = "02_项目/commerce/"
IDENTITY = ("platform", "market", "shop_id", "product_id", "sku_id", "url", "offer_id")
VARIABLES = {"hook": "钩子", "cover": "封面文案", "cta": "评论区引导"}


def _text(value, name):
    if not isinstance(value, str) or not value.strip() or value.strip() != value or len(value.splitlines()) != 1:
        raise ValueError(f"{name} 须为非空单行文本")
    trace.check_text(value)
    return value


def _hex(value, name):
    if not isinstance(value, str) or not trace.HEX.fullmatch(value):
        raise ValueError(f"{name} 须为 64 位小写 SHA-256")
    return value


_digest = commerce_jobs.digest


def _ordinary(path):
    if os.path.lexists(path):
        info = path.lstat()
        if (path.is_symlink() or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or (not stat.S_ISDIR(info.st_mode) and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1))):
            raise ValueError("活动不能读写链接、重解析点、多重硬链接或特殊文件")
    return path


def _root(root):
    root = _ordinary(Path(root))
    if not root.is_dir():
        raise ValueError("请指定已有活动目录")
    return root.resolve(strict=True)


def _checked(function):
    @wraps(function)
    def run(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except (KeyError, TypeError, OSError, csv.Error, OverflowError) as exc:
            raise ValueError("活动资料缺失、字段格式错误或文件不可读写，请核对原件与目录权限") from exc
    return run


def _lock(root, apply):
    if not apply:
        return nullcontext()
    _ordinary(root / ".campaign.json.lock")
    return state_io.write_lock(_ordinary(root / CAMPAIGN))


def _campaign(root):
    data = _load(root, CAMPAIGN)
    if (type(data.get("schema_version")) is not int or data["schema_version"] != 1
            or data.get("base") != "A" or data.get("variable") not in tuple(VARIABLES)):
        raise ValueError("需要 schema_version=1、base=A、variable=hook/cover/cta")
    _text(data.get("campaign_id"), "campaign_id")
    return data


def _variant_id(value):
    if not re.fullmatch("[A-Z][A-Z0-9_-]{0,31}", _text(value, "variant_id")):
        raise ValueError("版本名须以大写字母开头，仅限大写字母、数字、下划线、短横线，最长 32 位")
    return trace.relative_path(value)


def _release(root, expected=None):
    release = _load(root, commerce_script.release_file(root), optional=expected is not None)
    if expected is not None and (not release or release.get("release_sha256") != expected):
        history = "history/" + _hex(expected, "release_sha256") + ".json"
        release = _load(root, commerce_script.release_file(root, history))
    for key in IDENTITY:
        if key != "offer_id" or release.get(key) != "":
            _text(release.get(key), key)
    for key in ("release_sha256", "review_sha256", "artifact_sha256", "script_sha256",
                "board_sha256", "control_sha256", "product_sha256", "plan_sha256", "render_sha256"):
        _hex(release.get(key), key)
    if release["offer_id"]:
        _hex(release.get("offer_sha256"), "offer_sha256")
    elif release.get("offer_sha256") != "":
        raise ValueError("无报价时不得绑定报价文件")
    if release.get("schema_version") != 1 or not isinstance(release.get("packaging"), dict):
        raise ValueError("缺少有效的发布清单或包装")
    approvals = release.get("approvals")
    if (not isinstance(approvals, dict) or not {"product", "segments", "whole", "disclosure"} <= approvals.keys()
            or not all(isinstance(v, str) and trace.HEX.fullmatch(v) for v in approvals.values())
            or _digest(approvals) != release["review_sha256"]):
        raise ValueError("发布包缺必需批准或审核指纹不匹配")
    if release["release_sha256"] != _digest({k: v for k, v in release.items() if k != "release_sha256"}):
        raise ValueError("发布包内容与其发布指纹不符")
    return release


@_checked
def init_campaign(root: Path, apply=False):
    """A 完成发布包后生成未批准模板。无覆盖模式。"""
    root = _root(root)
    with _lock(root, apply):
        if any(os.path.lexists(root / name) for name in (CAMPAIGN, LOCKED)):
            raise ValueError("活动配置或已锁定计划已存在，禁止覆盖")
        release = _release(_root(root / "A"))
        data = {"schema_version": 1, "campaign_id": root.name, "base": "A",
                "base_release_sha256": release["release_sha256"], "variable": "hook",
                "budget_credits": None, "authorized_sha256": "",
                "variants": [{"variant_id": "B", "value": ""}], "posts": []}
        _text(data["campaign_id"], "campaign_id")
        if apply:
            state_io.write_json(root / CAMPAIGN, data)
        return {"ok": True, "state": "draft", "applied": apply, "campaign": data}


def _edit(script, plan, product, variable, item):
    """只允许一个分镜表中的第一句及对应字幕，或一项包装。保持其他字节不变。"""
    allowed = {"variant_id", "value"} | ({"subtitle"} if variable == "hook" else set())
    if set(item) - allowed:
        raise ValueError("每版只能修改一个约定变量，禁止覆盖商品、价格或预算")
    value = _text(item.get("value"), "value")
    lines = script.splitlines(keepends=True)
    title = VARIABLES[variable]
    matches = [i for i, s in enumerate(lines) if re.fullmatch(r"#{1,6}\s*" + title, s.strip())]
    if len(matches) != 1:
        raise ValueError(f"脚本须恰有一个 {title} 标题")
    i = matches[0] + 1
    while i < len(lines) and not lines[i].strip():
        i += 1
    if i == len(lines) or lines[i].strip().startswith("#"):
        raise ValueError(f"{title} 正文为空")
    # 只改一段完整文案。拒绝多行变体，避免只替换第一行，留下旧报价或旧限定词。
    if "\n" in commerce_script._sections(script)[title]:
        raise ValueError(f"{title} 有多行，请先在 A 确认单行受控文案")
    lines[i] = lines[i].replace(lines[i].strip(), value, 1)
    patch = {}
    if variable == "hook":
        subtitle = _text(item.get("subtitle", value), "subtitle")
        first = next(short_plan.storyboard_rows(script), None)
        if not first or not {"口播", "字幕", "镜号"}.issubset(first[1]) or len(first[1]) != len(first[2]):
            raise ValueError("开场变体需要含镜号、口播、字幕的首行分镜")
        number, headers, cells = first
        shot = cells[headers.index("镜号")]
        refs = [b for b in plan["bindings"] if b["shot_number"] == shot]
        if len(refs) != 1:
            raise ValueError("首镜缺少唯一绑定")
        claims = refs[0]["claim_ids"]
        spoken = bool(cells[headers.index("口播")])
        if not spoken and value != subtitle:
            raise ValueError("无口播首镜只允许一个字幕变量")
        raw = lines[number - 1]
        parts = re.split(r"(?<!\\)\|", raw)
        for label, new in (("字幕", subtitle), ("口播", value if spoken else "")):
            idx = headers.index(label) + int(raw.lstrip().startswith("|"))
            if new:
                parts[idx] = parts[idx].replace(parts[idx].strip(), new, 1) if parts[idx].strip() else f" {new} "
        lines[number - 1] = "|".join(parts)
        patch = {"hook": value if spoken else "", "hook_subtitle": subtitle}
    else:
        key = "cover" if variable == "cover" else "comment"
        claims = plan["packaging_claims"][key]
        patch = {key: value}
    approved = {phrase for c in product["claims"] if c.get("verified") is True and c["claim_id"] in claims
                for phrase in [c["text"], *c.get("phrases", [])]}
    for word in patch.values():
        if word and ("|" in word or word.startswith("#") or word not in approved):
            raise ValueError("变体只能使用本位置已绑定且核过的完整原话，不得嵌入标题或表格")
    return "".join(lines).encode("utf-8"), patch


def _inputs(base, plan, product):
    names = [BOARD, META + "product.json"]
    if _file(base, META + "offer.json", optional=True):
        names.append(META + "offer.json")
    for asset in product["assets"]:
        path = trace.relative_path(asset["path"])
        if not path.startswith("01_资产/") or any(p.startswith(".") for p in path.split("/")):
            raise ValueError("只复制 01_资产 下已核验的商品清单原件")
        if trace.hash_file(base, path) != asset["sha256"]:
            raise ValueError("素材变化，请重新核对商品卡")
        names.append(path)
    for job in plan["generation_jobs"]:
        spec = trace.relative_path(job["input_spec"])
        if not spec.startswith(META) or not spec.endswith(".json") or spec in {
                META + "plan.json", META + "product.json", META + "offer.json", META + "variant.json",
                META + "reuse.json"}:
            raise ValueError("请把生成输入规格放在 02_项目 下的独立 JSON")
        snapshot = trace.capture(base, spec)
        extra = [snapshot[k] for k in ("prompt_file", "workflow_file") if k in snapshot]
        if "compiled" in snapshot:
            extra.extend(snapshot["compiled"][k] for k in ("intent", "target"))
        for source in extra:
            if (not source.startswith(META) or not source.endswith((".json", ".md", ".txt"))
                    or Path(source).stem in {"product", "offer", "plan", "variant", "reuse", "approvals"}
                    or any(p.startswith(".") for p in source.split("/"))):
                raise ValueError("变体只复制 02_项目/commerce 下明确登记的生成文本与规格依赖")
            names.append(source)
        names.append(spec)
    result = {}
    for name in sorted(set(names)):
        source = _file(base, name)
        if source.suffix.lower() in {".json", ".txt", ".md", ".csv"}:
            trace.check_text(source.read_text(encoding="utf-8-sig"))
        result[name] = trace.hash_file(base, name)
    return result


def _reused_outputs(base, plan, result, shared):
    """只复制核过的最终采用片段。标记借用来源，不伪造 B 的生成或消费事件。"""
    if not plan["generation_jobs"]:
        return None
    jobs = result["cost"]["jobs"]
    if (len(jobs) != len(plan["generation_jobs"])
            or {j["job_id"] for j in jobs} != {j["job_id"] for j in plan["generation_jobs"]}):
        raise ValueError("复用任务与 A 的生成计划不一致")
    mapped = []
    for job in jobs:
        source = result["edit"]["sources"]["generated-" + job["job_id"]]
        name = trace.relative_path(source["path"])
        if (job["action"] != "reuse" or source["role"] != "generated"
                or not name.startswith("04_分镜/视频段/") or Path(name).suffix.lower() not in studio.VIDEO_EXTS
                or trace.hash_file(base, name) != source["sha256"]):
            raise ValueError("A 缺少可复用的已核验生成片段，禁止自动重提")
        _file(base, name)
        shared[name] = source["sha256"]
        mapped.append({"job_id": job["job_id"], "shot_number": job["shot_number"],
                       "input_sha256": _hex(job["input_sha256"], "input_sha256"),
                       "artifact": name, "artifact_sha256": source["sha256"]})
    return {"schema_version": 1, "source_release_sha256": result["release_sha256"], "jobs": mapped}


def _make_draft(base, dest, cfg, plan, script, shared, mark, reuse):
    for name in (*studio.project_directories("short"), META):
        (dest / name).mkdir(parents=True, exist_ok=True)
    for name, digest in shared.items():
        file = dest / name
        file.parent.mkdir(parents=True, exist_ok=True)
        with _file(base, name).open("rb") as src, file.open("xb") as dst:
            shutil.copyfileobj(src, dst)
        if trace.hash_file(dest, name) != digest:
            raise ValueError("复制期间共享输入有变，停止扩版")
    plan = {k: plan[k] for k in ("schema_version", "sku_id", "audio_master", "bindings", "generation_jobs",
                                 "offer_shots", "packaging_claims", "window_start", "window_end",
                                 "budget_credits", "disclosure", "audio_script_sha256",
                                 "cover_frame", "cover_asset_id") if k in plan}
    if mark["recording_required"]:
        plan = dict(plan, audio_master=None)
        plan.pop("audio_script_sha256", None)
    state_io.write_json(state_io.project_path(dest, "studio.json"), cfg)
    state_io.write_json(dest / META / "plan.json", plan)
    state_io.write_json(dest / META / "variant.json", mark)
    if reuse:
        state_io.write_json(dest / META / "reuse.json", reuse)
    (dest / SCRIPT).write_bytes(script)
    data = commerce_script.validate(dest, datetime.now(UTC))
    tasks = commerce_jobs.prepare(dest, data)
    if reuse:
        receipts = commerce_jobs.budget(dest, tasks, plan.get("budget_credits"))
        if receipts["remaining_cost"] or any(j["action"] != "reuse" for j in receipts["jobs"]):
            raise ValueError("变体未能复用 A 片段，已停止，未提交生成")
        commerce_jobs.bind_outputs(dest, data, receipts)


def _package(release):
    keys = ("cover", "copy", "tags", "comment")
    result = {k: release["packaging"].get(k) for k in keys}
    if not all(isinstance(v, str) and v.strip() for v in result.values()):
        raise ValueError("发布包四项包装不完整")
    return {**result, "hook": release["hook"], "hook_subtitle": release["hook_subtitle"]}


@_checked
def variants(root: Path, apply=False):
    """核验 A 后预览整组。持锁写入不可覆盖的计划，再逐个原子提交，可按原计划续跑。"""
    if __package__:
        from . import commerce
    else:
        import commerce
    root = _root(root)
    with _lock(root, apply):
        data = _campaign(root)
        base = _root(root / "A")
        cfg = _load(base, commerce_script.project_file(base, "studio.json"))
        if (cfg.get("form") != "short" or cfg.get("profile") != "commerce"
                or not commerce.has_short_layout(base)):
            raise ValueError("A 须为独立目录的 short + commerce 工程")
        result = commerce.check(base, "release")
        if not result["ok"]:
            return {"ok": False, "state": result["state"], "applied": False,
                    "blockers": ["基准版 A 未通过发布检查"], "findings": result.get("findings", [])}
        release = _release(base)
        if (data.get("base_release_sha256") != release["release_sha256"]
                or any(result[k] != release[k] for k in (*IDENTITY, "artifact_sha256", "release_sha256",
                                                          "product_sha256", "plan_sha256", "offer_sha256"))
                or trace.hash_file(base, SCRIPT) != release["script_sha256"]
                or trace.hash_file(base, BOARD) != release["board_sha256"]):
            raise ValueError("A 发布包与核对过的活动基准不一致")
        if not isinstance(data.get("variants"), list) or not data["variants"]:
            raise ValueError("至少填写一个候选版本")
        plan = _load(base, META + "plan.json")
        product = _load(base, META + "product.json")
        shared = _inputs(base, plan, product)
        reuse = _reused_outputs(base, plan, result, shared)
        cfg = {k: cfg[k] for k in ("schema", "title", "episodes", "layout", "form", "profile",
                                    "target_seconds", "aspect", "model") if k in cfg}
        script = _file(base, SCRIPT).read_bytes().decode("utf-8")
        trace.check_text(script)
        control = _package(release)
        variable = data["variable"]
        unit = result["estimated_credits"]
        budget = data.get("budget_credits")
        if type(unit) is not int or unit < 0 or (budget is not None and (type(budget) is not int or budget < 0)):
            raise ValueError("总预算和每版积分须为非负整数")
        entries = {"A": {"script_sha256": release["script_sha256"], "packaging": control}}
        drafts = {}
        for item in data["variants"]:
            if not isinstance(item, dict) or "variant_id" not in item:
                raise ValueError("版本须为对象")
            key = _variant_id(item.get("variant_id"))
            if key in entries:
                raise ValueError("版本编号重复")
            edited, patch = _edit(script, plan, product, variable, item)
            packaging = {**control, **patch}
            if any(entry["packaging"] == packaging for entry in entries.values()):
                raise ValueError("与基准版或其他版本无差异")
            recording = variable == "hook" and control["hook"] != packaging["hook"]
            drafts[key] = edited
            entries[key] = {"script_sha256": hashlib.sha256(edited).hexdigest(), "packaging": packaging,
                            "recording_required": recording}
        spent = result.get("cost", {}).get("spent", unit)
        additional = 0 if reuse else unit * len(drafts)
        total = spent + additional
        locked = {"campaign_id": data["campaign_id"], "base_release_sha256": release["release_sha256"],
                  "shared_sha256": _digest([shared, cfg, plan]), "board_sha256": release["board_sha256"],
                  "control_sha256": release["control_sha256"], "offer_sha256": release["offer_sha256"],
                  "base_render_sha256": release["render_sha256"],
                  "base_artifact_sha256": release["artifact_sha256"],
                  "identity": {k: release[k] for k in IDENTITY}, "variable": variable, "versions": entries,
                  "base_spent": spent, "additional_credits": additional, "estimated_credits": total,
                  "reuse_sha256": _digest(reuse) if reuse else "", "budget_credits": budget}
        fingerprint = _digest(locked)
        blockers = []
        if budget is None or total > budget:
            blockers.append("总预算未填或不足，保留整组计划，不裁掉版本")
        if data.get("authorized_sha256") != fingerprint:
            blockers.append("请核对预览，再把获准的 plan_sha256 填入 authorized_sha256")
        frozen = _load(root, LOCKED, optional=True)
        if frozen is not None and _digest(frozen) != fingerprint:
            raise ValueError("已有活动与本次计划不同，请另建活动保留原件")
        marks, reused = {}, []
        for key in drafts:
            marks[key] = {"schema_version": 1, "variant_id": key, "campaign_id": data["campaign_id"],
                          "source_release_sha256": release["release_sha256"], "reuse_sha256": locked["reuse_sha256"],
                          "plan_sha256": fingerprint, "recording_required": entries[key]["recording_required"]}
            if os.path.lexists(root / key):
                if frozen is None or _load(_root(root / key), META + "variant.json") != marks[key]:
                    raise ValueError(f"{key} 已存在或归属不符，禁止覆盖")
                reused.append(key)
        ready = not blockers
        output = dict(locked, ok=ready, state="ready" if ready else "blocked", plan_sha256=fingerprint,
                      blockers=blockers, applied=False, created=[], reused=reused)
        if not apply or not ready:
            return output
        with tempfile.TemporaryDirectory(dir=root, prefix=".campaign-") as tmp:
            for key, edited in drafts.items():
                if key not in reused:
                    _make_draft(base, Path(tmp) / key, cfg, plan, edited, shared, marks[key], reuse)
            current = commerce.check(base, "release", quick=True)
            if (not current["ok"] or current["release_sha256"] != release["release_sha256"]
                    or current.get("cost", {}).get("spent", unit) != spent or _campaign(root) != data
                    or _release(base) != release):
                raise ValueError("暂存期间计划或基准发布包有变，请复核")
            if frozen is None:
                if os.path.lexists(root / LOCKED):
                    raise ValueError("已存在其他活动计划，禁止覆盖")
                state_io.write_json(root / LOCKED, locked)
            for key in drafts:
                if key in reused:
                    continue
                if os.path.lexists(root / key):
                    raise ValueError(f"{key} 已存在，禁止覆盖")
                (Path(tmp) / key).rename(root / key)
                output["created"].append(key)
        output.update(applied=True, state="draft")
        return output


CSV_FIELDS = [
    "campaign_id", "variant_id", "artifact_sha256", "platform", "market", "post_id", "sku_id", "offer_id",
    "traffic_type", "window_start", "window_end", "attribution", "views", "viewers", "retention_definition",
    "early_retention", "completion_rate", "avg_watch_seconds", "product_impressions", "product_clicks",
    "click_users", "paid_buyers", "paid_orders", "refund_orders", "paid_gmv", "refund_amount", "ad_spend",
    "currency", "observed_at",
]
COUNTS = ("views", "viewers", "product_impressions", "product_clicks", "click_users",
          "paid_buyers", "paid_orders", "refund_orders")
MONEY = ("paid_gmv", "refund_amount", "ad_spend")
RATES = ("early_retention", "completion_rate")


def _date(value):
    date = datetime.fromisoformat(_text(value, "时间"))
    if date.tzinfo is None:
        raise ValueError("时间须带 UTC 偏移或 Z")
    return date


def _registered(root, data, locked):
    """按发布时的留档核对，不要求历史活动在查询当天仍有报价和销售授权。"""
    if not isinstance(data.get("posts"), list) or not data["posts"]:
        raise ValueError("请先在 posts 登记真实发布 ID 和对应的发布包指纹")
    if locked is not None and (data["campaign_id"] != locked["campaign_id"]
                   or data.get("authorized_sha256") != _digest(locked)
                   or data["variable"] != locked["variable"]
                   or data["base_release_sha256"] != locked["base_release_sha256"]):
        raise ValueError("活动配置与批准的原始计划不符")
    posts, quality = {}, {}
    for info in data["posts"]:
        if not isinstance(info, dict) or "post_id" not in info:
            raise ValueError("posts 中的发布记录须为对象")
        key = _variant_id(info.get("variant_id"))
        if key not in (locked["versions"] if locked else {"A"}):
            raise ValueError("发布版本未列入已批准的实验计划")
        project = _root(root / key)
        release = _release(project, _hex(info.get("release_sha256"), "release_sha256"))
        artifact = trace.relative_path(release["artifact"])
        if not artifact.startswith(("04_分镜/成片/", state_io.short_dir(project, "final") + "/")):
            raise ValueError("请核对实际发布文件位置")
        if __package__:
            from . import history_index
        else:
            import history_index
        artifact = history_index.resolve(project, artifact, release["artifact_sha256"])
        _file(project, artifact)
        if (release["release_sha256"] != info.get("release_sha256")
                or release["artifact_sha256"] != info.get("artifact_sha256")
                or trace.hash_file(project, artifact) != info["artifact_sha256"]
                or (key == "A" and data.get("base_release_sha256") != info["release_sha256"])):
            raise ValueError("实际发布记录、发布包与成片指纹不符")
        if locked:
            expected = locked["versions"][key]
            if (expected["script_sha256"] != release["script_sha256"]
                    or expected["packaging"] != _package(release)
                    or locked["board_sha256"] != release["board_sha256"]
                    or locked["control_sha256"] != release["control_sha256"]
                    or locked["offer_sha256"] != release["offer_sha256"]
                    or (locked["variable"] != "hook" and locked["base_render_sha256"] != release["render_sha256"])
                    or (key != "A" and locked["variable"] == "hook" and
                        locked["base_artifact_sha256"] == release["artifact_sha256"])
                    or any(release[k] != locked["identity"][k] for k in IDENTITY)):
                raise ValueError("实际发布脚本、包装、画面稿、SKU、链接或报价偏离单变量计划")
        published = _date(info.get("published_at"))
        if (published < _date(release["packaged_at"]) or published > datetime.now(UTC)
                or (release.get("window_start") and published < _date(release["window_start"]))
                or (release.get("window_end") and published >= _date(release["window_end"]))):
            raise ValueError("真实发布时间须在打包后且位于批准窗口内")
        post_id = _text(info.get("post_id"), "post_id")
        if post_id in posts:
            raise ValueError("同一平台与市场的发布 ID 不得重复登记")
        posts[post_id] = (key, published, release)
        if key not in quality:
            for ledger in ("_tasks.jsonl", "_review_ledger.jsonl"):
                _ordinary(state_io.project_path(project, ledger))
            reviews = quality_report.report(project)
            quality[key] = {"scope": "current_project", "ok": reviews["ok"],
                            "summary": reviews["summary"], "metrics": reviews["metrics"],
                            "by_symptom": reviews["by_symptom"], "rules_sha256": reviews["rules_sha256"]}
    return posts, quality


def _number(value, key):
    if value == "":
        return None
    pattern = r"[0-9]{1,18}" if key in COUNTS else r"[0-9]{1,18}(?:\.[0-9]{1,9})?"
    if not re.fullmatch(pattern, value):
        raise ValueError(f"{key} 要求非负数字，未知请留空")
    if key in COUNTS:
        return int(value)
    amount = Decimal(value)
    if key in RATES and amount > 1:
        raise ValueError(f"{key} 须用 0 到 1 的比例")
    return amount


def _metrics(row, complete):
    nums = {k: _number(row[k], k) for k in (*COUNTS, *MONEY, *RATES, "avg_watch_seconds")}
    if row["currency"] and not re.fullmatch("[A-Z]{3}", row["currency"]):
        raise ValueError("币种须为三个大写英文字母")
    if (nums["refund_orders"] is not None and nums["paid_orders"] is not None
            and nums["refund_orders"] > nums["paid_orders"]):
        raise ValueError("同口径退款订单超过支付订单")
    attributed = complete and bool(row["attribution"])
    money = attributed and bool(row["currency"])

    def divide(a, b, enabled=True, multiplier=1):
        if not enabled or not complete or nums[a] is None or not nums[b]:
            return None
        return float(nums[a] * multiplier / nums[b])

    metrics = {}
    for key in (*RATES, "avg_watch_seconds"):
        metrics[key] = float(nums[key]) if complete and row["retention_definition"] and nums[key] is not None else None
    metrics.update(
        ctr=divide("product_clicks", "product_impressions"),
        clicks_per_1000_views=divide("product_clicks", "views", multiplier=1000),
        buyer_rate=divide("paid_buyers", "click_users", attributed),
        orders_per_1000_clicks=divide("paid_orders", "product_clicks", attributed, 1000),
        refund_rate=divide("refund_orders", "paid_orders", attributed),
        roas=divide("paid_gmv", "ad_spend", money),
        net_gmv=(format(nums["paid_gmv"] - nums["refund_amount"], "f") if money
                 and nums["paid_gmv"] is not None and nums["refund_amount"] is not None else None))
    return metrics


def _snapshots(path, campaign, posts):
    selected, seen = {}, {}
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        if sorted(reader.fieldnames or []) != sorted(CSV_FIELDS):
            raise ValueError("须使用完整且不重复的聚合 CSV 表头，不接收额外个人字段")
        count = 0
        for count, row in enumerate(reader, 1):
            if None in row or None in row.values():
                raise ValueError(f"CSV 第 {reader.line_num} 行列数不匹配")
            row = {k: v.strip() for k, v in row.items()}
            for value in row.values():
                trace.check_text(value)
            if row["campaign_id"] != campaign or row["post_id"] not in posts:
                raise ValueError("活动编号错误或发布 ID 未登记")
            variant, published, release = posts[row["post_id"]]
            if variant != row["variant_id"] or any(
                    release[k] != row[k] for k in ("platform", "market", "sku_id", "offer_id", "artifact_sha256")):
                raise ValueError("数据行与已登记发布版本、商品、市场或成片指纹不一致")
            start, end, observed = (_date(row[k]) for k in ("window_start", "window_end", "observed_at"))
            if not published <= start < end or observed < start or observed > datetime.now(UTC):
                raise ValueError("观察时间或统计窗口无效，不得早于发布、倒置或使用未来观测值")
            for k in ("traffic_type", "retention_definition", "attribution"):
                if row[k] or k == "traffic_type":
                    _text(row[k], k)
            complete = observed >= end
            metrics = _metrics(row, complete)
            key = (row["platform"], row["market"], row["post_id"], row["sku_id"],
                   row["traffic_type"], start, end, row["attribution"])
            group = {k: row[k] for k in ("platform", "market", "sku_id", "offer_id", "traffic_type",
                                         "attribution", "currency", "retention_definition")}
            group.update(start_offset_s=(start - published).total_seconds(),
                         end_offset_s=(end - published).total_seconds(),
                         utc_offset=start.strftime("%z"), end_utc_offset=end.strftime("%z"))
            if key in selected and selected[key][1] != group:
                raise ValueError("同一快照的币种、时区或指标定义冲突，请分开导出")
            if (key, observed) in seen and seen[key, observed] != row:
                raise ValueError("同一快照在相同采集时间出现冲突值")
            seen[key, observed] = row
            if key not in selected or observed > selected[key][0]:
                selected[key] = (observed, group, {"source": row, "release_sha256": release["release_sha256"],
                                                    "review_sha256": release["review_sha256"],
                                                    "published_at": published.isoformat(),
                                                    "window_complete": complete, "metrics": metrics,
                                                    "unknown": [k for k, v in metrics.items() if v is None]})
    if not selected:
        raise ValueError("CSV 未提供有效数据行")
    return selected, count


@_checked
def report(root: Path, csv_path: Path):
    """幂等只读。一个窗口、一种归因、一个币种一组，保留原始分子分母，不叠加累计数。"""
    root = _root(root)
    data = _campaign(root)
    locked = _load(root, LOCKED, optional=True)
    posts, quality = _registered(root, data, locked)
    name = Path(csv_path)
    if name.is_absolute():
        # Windows 同一活动根可写成长名称或 8.3 短名称。只核对根目录的身份，
        # 下级路径保留原样交给 _file 逐层检查，不能提前 resolve 掉链接或 ..。
        prefix = Path(*name.parts[:len(root.parts)])
        if prefix != root and (os.name != "nt" or prefix.drive.lower() != root.drive.lower()
                               or ".." in prefix.parts or not _ordinary(prefix).samefile(root)):
            raise ValueError("请指定活动目录内的 CSV")
        name = name.relative_to(prefix)
    if name.suffix.lower() != ".csv":
        raise ValueError("请指定活动目录内的 CSV")
    path = _file(root, name.as_posix())
    # 短名称也不能隐藏密钥目录等禁用路径。
    canonical = path.resolve(strict=True).relative_to(root)
    if canonical != name:
        path = _file(root, canonical.as_posix())
    snapshots, count = _snapshots(path, data["campaign_id"], posts)
    groups = {}
    for key in sorted(snapshots):
        _, dims, sample = snapshots[key]
        group = groups.setdefault(_digest(dims), {"dimensions": dims, "samples": [], "winner": None})
        group["samples"].append(sample)
    expected = set(locked["versions"]) if locked else {"A"}
    for group in groups.values():
        samples = group["samples"]
        present = {r["source"]["variant_id"] for r in samples}
        paired = (len(expected) >= 2 and present == expected and len(samples) == len(present)
                  and group["dimensions"]["attribution"] and all(r["window_complete"] for r in samples))
        deltas = {}
        if paired:
            baseline = next(r["metrics"] for r in samples if r["source"]["variant_id"] == "A")
            for sample in samples:
                variant = sample["source"]["variant_id"]
                if variant != "A":
                    deltas[variant] = {
                        k: float(Decimal(str(v)) - Decimal(str(baseline[k])))
                        for k, v in sample["metrics"].items() if v is not None and baseline[k] is not None}
        group.update(deltas_vs_A=deltas, status="descriptive" if any(deltas.values()) else "pending")
    return {"ok": True, "state": "observed", "campaign_id": data["campaign_id"],
            "input_rows": count, "snapshots": len(snapshots), "superseded": count - len(snapshots),
            "groups": list(groups.values()), "quality": quality, "winner": None,
            "note": "仅对同口径完整配对列差值。未知为 null，不推断因果、利润、退款成熟或胜者。质量台账单列当前工程。"}
