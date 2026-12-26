"""把带货镜头映射到原生 generation_trace 和 task_ledger。无网络请求。"""

import hashlib
import json
import math
import re

if __package__:
    from . import commerce_script, estimate_cost, model_profiles, task_ledger
    from . import generation_trace as trace
else:
    import commerce_script
    import estimate_cost
    import generation_trace as trace
    import model_profiles
    import task_ledger


def digest(obj):
    payload = json.dumps(obj, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _quote(job, snapshot):
    duration, res, model = job.get("duration"), job.get("res"), job.get("model")
    if (
        type(duration) is not int
        or duration <= 0
        or not isinstance(model, str)
        or not isinstance(res, str)
        or not re.fullmatch("[1-9][0-9]*p", res)
        or type(job.get("external")) is not bool
    ):
        raise ValueError("生成计划须提供 model、整数 duration、res 和布尔 external")
    diagnosis = model_profiles.diagnose(snapshot)
    if not diagnosis["ok"]:
        raise ValueError("生成参数未通过模型校验，先用 generation_trace.py preview 核对")
    resolved = diagnosis["profile"]
    if (
        model != (snapshot["model"] if resolved == "unknown" else resolved)
        or not math.isclose(snapshot["frames"] / snapshot["fps"], duration, abs_tol=1e-6)
        or min(snapshot["width"], snapshot["height"]) != int(res[:-1])
    ):
        raise ValueError("报价的模型、时长或分辨率与实际生成输入不符")
    # 项目明确报价优先，禁止把不明价格猜成零。
    if "quoted_credits" in job:
        value = job["quoted_credits"]
        if (
            type(value) is not int
            or value < 0
            or not isinstance(job.get("quote_source"), str)
            or not job["quote_source"].strip()
        ):
            raise ValueError("自定义报价需最小非负整数积分和 quote_source")
        return value, diagnosis["findings"]
    try:
        return estimate_cost.load_unit_price(model, duration, res), diagnosis["findings"]
    except KeyError as exc:
        raise ValueError("该模型档位待报价，请填写 quoted_credits 和 quote_source") from exc


def _identity(snapshot):
    # 编辑来源、规格文件名或包装变更不能让同一组模型输入再次计费。
    return digest({k: v for k, v in snapshot.items()
                   if k not in {"spec_path", "sha256", "storyboard", "prompt_file", "compiled"}})


class JobCheck:
    """仅供本次预检、预算与产物绑定共用，不可放入公开的报价或发布包。"""

    def __init__(self, root, *, hashes=None):
        self.ledger = task_ledger.snapshot(root)
        self.hashes = hashes if hashes is not None else {}

    def changed(self):
        return self.ledger.changed() or trace.files_changed(self.hashes)

    def validate(self, root):
        if self.ledger.path != task_ledger.ledger_path(root) or self.ledger.bad_lines:
            raise ValueError("生成台账有冲突或损坏，无法核对费用")
        if self.ledger.unsettled_superseded:
            raise ValueError("有被强制重提替换的旧任务，请用 task_ledger recover 核对并 settle 核销")
        if self.changed():
            raise ValueError("核对期间任务或素材发生变化，请重新核对")


def prepare(root, data, *, check=None):
    """同一任务允许被多次裁切，禁止为相同输入创建多个付费任务。"""
    plan = data["plan"]
    jobs = plan.get("generation_jobs", [])
    if not isinstance(jobs, list):
        raise TypeError("generation_jobs 须为任务列表")
    bound = {}
    for row in data["rows"]:
        bind = row["binding"]
        if bind["source"] == "generated":
            bound.setdefault(bind["job_id"], []).append(row["shot_number"])
    registered = {item["path"].replace("\\", "/"): item for item in data["assets"].values()}
    prepared, identities, sources = {}, set(), set()
    cache = check.hashes if check is not None else {}
    for job in jobs:
        if not isinstance(job, dict):
            raise TypeError("生成任务须为对象")
        key, shot = job.get("job_id"), job.get("shot_number")
        if (
            not isinstance(key, str)
            or not task_ledger.JOB_ID.fullmatch(key)
            or key in prepared
            or shot not in bound.get(key, ())
            or shot in sources
        ):
            raise ValueError("job_id 重复、未绑定或来源镜号错误")
        spec = trace.relative_path(job.get("input_spec"))
        if not spec.startswith("02_项目/commerce/") or not spec.endswith(".json"):
            raise ValueError("input_spec 须是 02_项目/commerce/ 下的生成规格 JSON")
        snapshot = trace.capture(root, spec, _cache=cache)
        if job.get("external") and not snapshot.get("provider"):
            raise ValueError(f"{key} 外传前须在 input_spec 中明确 provider")
        if commerce_script.MONEY.search(snapshot["prompt"]):
            raise ValueError(f"{key} 生成提示含价格，价格只允许来自报价层")
        board = snapshot.get("storyboard")
        if not trace.matches_shot(snapshot, "本片", shot) or (
            board and (board["shot"] != shot or board["path"] != "04_分镜/sb.json")
        ):
            raise ValueError(f"{key} 输入指向了其他镜头")
        for ref in snapshot["references"]:
            asset = registered.get(ref["path"])
            if (
                not asset
                or asset["sha256"] != ref["sha256"]
                or asset["role"] in ("document", "offer")
                or (asset["role"] == "style" and ref["role"] != "style")
            ):
                raise ValueError(f"{key} 参考素材未授权、已变化或用途不符")
        value, findings = _quote(job, snapshot)
        identity = _identity(snapshot)
        if identity in identities:
            raise ValueError("重复生成输入，应合并为同一个 job_id 并在各镜绑定取段")
        identities.add(identity)
        sources.add(shot)
        prepared[key] = {
            "job_id": key,
            "shot_number": shot,
            "input_spec": spec,
            "input_sha256": snapshot["sha256"],
            "expected_video": {f: snapshot[f] for f in ("width", "height", "frames", "fps")},
            "content_sha256": identity,
            "reference_rights": [digest(registered[ref["path"]]) for ref in snapshot["references"]],
            "model": job["model"],
            "credits": value,
            "external": job["external"],
            "provider": snapshot.get("provider"),
            "quote_source": job.get("quote_source", "estimate_cost"),
            "findings": findings,
        }
    if set(prepared) != set(bound):
        raise ValueError("计划与实际需生成镜头不一一对应")
    meta = commerce_script.META
    variant = commerce_script._load(root, meta + "/variant.json", optional=True)
    reuse = commerce_script._load(root, meta + "/reuse.json", optional=True)
    if reuse or variant and (prepared or variant.get("reuse_sha256")):
        if (
            not variant
            or not reuse
            or variant.get("reuse_sha256") != digest(reuse)
            or not trace.HEX.fullmatch(reuse.get("source_release_sha256", ""))
            or reuse["source_release_sha256"] != variant.get("source_release_sha256")
            or not isinstance(reuse.get("jobs"), list)
            or len(reuse["jobs"]) != len(prepared)
        ):
            raise ValueError("变体复用清单与基准发布包不符")
        for item in reuse["jobs"]:
            job = prepared.get(item["job_id"])
            if (
                not job
                or "borrowed" in job
                or job["shot_number"] != item["shot_number"]
                or job["input_sha256"] != item["input_sha256"]
                or not trace.relative_path(item["artifact"]).startswith("04_分镜/视频段/")
                or trace.hash_file(root, item["artifact"], _cache=cache) != item["artifact_sha256"]
            ):
                raise ValueError("借用的输入或产物已变化，需重新规划活动")
            commerce_script._file(root, item["artifact"])
            job["borrowed"] = item
    return list(prepared.values())


def budget(root, jobs, ceiling, retry=0.1, *, check=None):
    """所有已付尝试计入实耗，未返回任务预留全额，成功且同源的镜头复用。"""
    if ceiling is not None and (type(ceiling) is not int or ceiling < 0):
        raise ValueError("budget_credits 应为非负整数")
    check = check or JobCheck(root)
    check.validate(root)
    latest = check.ledger.latest
    accepted = {_identity(r["trace"]) for r in latest.values() if r["status"] == "success" and r["trace"]}
    spent = check.ledger.total
    if not math.isfinite(spent):
        raise ValueError("实际积分无效")
    pending = {k for k, r in latest.items() if r["status"] == "pending"}
    due = reserved = 0
    details = []
    for job in jobs:
        key = ("本片", job["shot_number"])
        past = latest.get(key)
        same = (
            past
            and past["job_id"] == job["job_id"]
            and (past.get("trace") or {}).get("sha256") == job["input_sha256"]
        )
        if "borrowed" in job:
            if past:
                raise ValueError("借用的基准镜头不能同时存在本地生成记录")
            state = "reuse"
        elif key in pending:
            if not same:
                raise ValueError("旧输入仍在执行，先收回执或取消任务")
            pending.remove(key)
            state = "pending"
            if past.get("est_credits") != job["credits"]:
                raise ValueError("在途任务的原报价不可改写，请先核销")
            reserved += job["credits"]
        elif same and past["status"] == "success":
            if trace.hash_file(root, past["artifact"], _cache=check.hashes) != past["artifact_sha256"]:
                raise ValueError("生成回执产物已变化，拒绝错误复用")
            state = "reuse"
        else:
            if job["content_sha256"] in accepted:
                raise ValueError("相同输入已有成功回执，须沿用原 job_id、来源镜和规格文件")
            state = "submit"
            due += job["credits"]
        details.append({**job, "action": state})
    if pending:
        raise ValueError("另有未结算的任务，请先核销")
    check.validate(root)
    total = sum(j["credits"] for j in jobs if "borrowed" not in j)
    buffer = round(due * retry)
    return {
        "jobs": details,
        "estimated_credits": total,
        "spent": spent,
        "reserved": reserved,
        "remaining_cost": due,
        "retry_buffer": buffer,
        "total": spent + reserved + due + buffer,
        "budget_credits": ceiling,
        "within_budget": (ceiling is not None or not total) and spent + reserved + due <= (ceiling or 0),
    }


def bind_outputs(root, data, summary, *, check=None):
    if not summary["jobs"]:
        return
    if any(job["action"] != "reuse" for job in summary["jobs"]):
        raise ValueError("缺少当前生成任务的成功回执，请核对最新尝试和实际产物")
    check = check or JobCheck(root)
    check.validate(root)
    if any("borrowed" not in j for j in summary["jobs"]):
        report = trace.verify(root, require_trace=True, _snapshot=check.ledger, _cache=check.hashes)
        if not report["ok"]:
            raise ValueError(next(f["msg"] for f in report["findings"] if f["level"] == "FAIL"))
    latest = check.ledger.latest
    for job in summary["jobs"]:
        rec = job.get("borrowed")
        if not rec:
            rec = latest.get(("本片", job["shot_number"]))
            if (
                not rec
                or rec["status"] != "success"
                or not rec["trace"]
                or rec["job_id"] != job["job_id"]
                or rec["trace"]["sha256"] != job["input_sha256"]
            ):
                raise ValueError("生成结果版本已变，请重新核对")
        if not trace.relative_path(rec["artifact"]).startswith("04_分镜/视频段/"):
            raise ValueError("采用的生成片段须位于 04_分镜/视频段/")
        commerce_script._file(root, rec["artifact"])
        asset_id = "generated-" + job["job_id"]
        if asset_id in data["assets"]:
            raise ValueError("生成资产编号与原始素材重复")
        data["assets"][asset_id] = {
            "asset_id": asset_id,
            "path": rec["artifact"],
            "role": "generated",
            "expected_video": job["expected_video"],
            "sha256": rec["artifact_sha256"],
            "sku_id": data["product"]["sku_id"],
        }
        for row in data["rows"]:
            bind = row["binding"]
            if bind["source"] == "generated" and bind["job_id"] == job["job_id"]:
                row["binding"] = {**bind, "asset_id": asset_id}
    check.validate(root)
