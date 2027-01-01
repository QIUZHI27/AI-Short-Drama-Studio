"""电商短片的阶段检查、音画交付、人工审核与活动入口。默认只读，不联网。"""

import argparse
import json
import os
import stat
import sys
import tempfile
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime
from pathlib import Path

if __package__:
    from . import commerce_jobs as jobs
    from . import commerce_script as script
    from . import generation_trace as trace
    from . import state_io
else:
    import commerce_jobs as jobs
    import commerce_script as script
    import generation_trace as trace
    import state_io

META = script.META
LOG = META + "/approvals.jsonl"
SCOPES = ("budget", "transfer", "product", "segments", "whole", "disclosure", "publish")
STAGES = ("script", "generate", "render", "release", "auto")
ERRORS = (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError, RecursionError)
is_project = state_io.commerce_project


def _media():
    if __package__:
        from . import commerce_media
    else:
        import commerce_media
    return commerce_media


def _require(value, message):
    if not value:
        raise ValueError(message)


def _safe(root, name):
    """写入点与锁不得经过软链、目录联接或已存在的多重链接。"""
    path = root
    for part in trace.relative_path(name).split("/"):
        path = path / part
        if os.path.lexists(path):
            mode = path.lstat()
            _require(
                not stat.S_ISLNK(mode.st_mode)
                and not getattr(mode, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                and (stat.S_ISDIR(mode.st_mode) or stat.S_ISREG(mode.st_mode) and mode.st_nlink == 1),
                f"{name} 路径含链接或特殊文件",
            )
    return path


@contextmanager
def _lock(root, *, playback=False):
    """任务登记持任务锁直至追加。审批和打包固定先取同一把任务锁，再取审批锁。"""
    tasks = _safe(root, script.project_file(root, "_tasks.jsonl"))
    _safe(root, tasks.with_name(f".{tasks.name}.lock").relative_to(root).as_posix())
    _safe(root, META + "/.approvals.jsonl.lock")
    with state_io.write_lock(tasks), state_io.write_lock(_safe(root, LOG)):
        _require(tasks == state_io.project_path(root, "_tasks.jsonl"), "账本位置已变化，请重新核对")
        if not playback:
            if __package__:
                from . import project_archive
            else:
                import project_archive
            project_archive.require_open(root)
        yield


def has_short_layout(root):
    """兼容尚无最终成片目录的旧工程。只核对密钥目录本身。"""
    if __package__:
        from . import studio
    else:
        import studio
    dirs = (*studio.SHORT_TOP_DIRS[:4], state_io.short_dir(root, "publish"))
    keys = root / state_io.short_dir(root, "keys")
    return (all(_safe(root, d).is_dir() for d in dirs)
            and keys.is_dir() and not keys.is_symlink() and not script._reparse(keys.lstat()))


def enable(root, apply=False):
    config_name = script.project_file(root, "studio.json")
    config = script._load(root, config_name)
    _require(
        config.get("form") == "short"
        and config.get("aspect", "9:16") == "9:16"
        and config.get("schema") == 3
        and config.get("layout", "v3") == "v3"
        and config.get("episodes", 1) == 1
        and type(config.get("target_seconds")) in (int, float)
        and 0 < config["target_seconds"] <= 60
        and has_short_layout(root),
        "仅支持已建档的竖屏 short 独立目录工程，不自动迁移旧布局",
    )
    _require(config.get("profile") in (None, "commerce"), "已有其他 profile，不覆盖")
    _require(
        not any((root / "04_分镜/成片").glob("commerce-*.mp4")) or config.get("profile"),
        "检测到历史带货产物，请先核对配置",
    )
    _safe(root, META)
    backup = "02_项目/history/studio-before-commerce-" + trace.hash_file(root, config_name)[:16] + ".json"
    changed = config.get("profile") != "commerce"
    if apply:
        _safe(root, "02_项目/.commerce-enable.lock")
        with state_io.write_lock(root / "02_项目/commerce-enable"):
            _require(config_name == script.project_file(root, "studio.json")
                     and config == script._load(root, config_name), "工程配置已变，请重新预览")
            if changed:
                path = _safe(root, backup)
                path.parent.mkdir(exist_ok=True)
                if not path.exists():
                    with path.open("xb") as stream:
                        stream.write((root / config_name).read_bytes())
                _require(
                    trace.hash_file(root, backup) == trace.hash_file(root, config_name), "原配置备份核对失败"
                )
            script.init_templates(root)
            if changed:
                state_io.write_json(root / config_name, {**config, "profile": "commerce"})
    return {
        "ok": True,
        "dry_run": not apply,
        "change": changed,
        "backup": backup if changed else None,
        "profile": "commerce",
        "templates": [META + "/" + f for f in ("product.json", "plan.json")],
    }


def _read_approvals(root):
    path = _safe(root, LOG)

    def valid(row):
        return (
            row.get("scope") in SCOPES
            and row.get("decision") in ("approve", "reject")
            and all(isinstance(row.get(k), str) and row[k].strip() for k in ("by", "reason", "at", "sha256"))
            and trace.HEX.fullmatch(row["sha256"])
            and row.get("event_sha256") == jobs.digest({k: v for k, v in row.items() if k != "event_sha256"})
        )

    records, bad = state_io.read_jsonl(path, valid)
    _require(not bad, "approvals.jsonl 含损坏的审核记录")
    latest, previous = {}, ""
    for record in records:
        _require(record.get("previous") == previous, "审核记录次序或内容已变")
        latest[record["scope"]] = record
        previous = record["event_sha256"]
    return latest, previous


def _result(stage):
    return {
        "ok": True,
        "state": "ready",
        "stage": stage,
        "message": "本阶段核验通过",
        "script_ready": False,
        "findings": [],
        "scopes": {},
        "approvals": {},
    }


def _issue(out, code, msg, *, state="blocked", file=META, fix="请按提示核对该项后重试"):
    out["findings"].append(
        {"level": "FAIL", "rule": code, "msg": str(msg), "file": file, "line": 0, "fix": fix}
    )
    if out["ok"] or state == "blocked":
        out.update(ok=False, state=state, message=str(msg))


def _scope(out, latest, scope, subject, *, required=True):
    token = jobs.digest([scope, subject])
    out["scopes"][scope] = token
    event = latest.get(scope)
    if event and event["sha256"] == token and event["decision"] == "approve":
        out["approvals"][scope] = event["event_sha256"]
    elif required:
        stale = event and event["sha256"] != token
        _issue(
            out,
            "EC-" + scope,
            f"{scope} " + ("审核已过期" if stale else "尚未获准"),
            state="stale" if stale else "review",
            file=LOG,
            fix="人工复核后按当前指纹登记 review",
        )


def _script(root, out, now, hashes):
    config_name = script.project_file(root, "studio.json")
    for name in (config_name, script.SCRIPT, script.BOARD, META + "/product.json",
                 META + "/plan.json", META + "/offer.json"):
        state_io.watch_file(root / name, hashes)
    cfg = script._load(root, config_name)
    _require(
        cfg.get("profile") == "commerce" and cfg.get("form") == "short" and cfg.get("aspect", "9:16") == "9:16",
        "需要竖屏 short 带货工程",
    )
    _safe(root, script.project_file(root, "_tasks.jsonl"))
    try:
        data = script.validate(root, now, _cache=hashes)
    except ValueError:
        out["missing"] = script.missing_materials(root)
        raise
    prod, plan = data["product"], data["plan"]
    out["evidence"] = {
        r["claim_id"]: {
            "text": r["text"],
            "locator": r["locator"],
            "path": data["assets"][r["asset_id"]]["path"],
        }
        for r in prod["claims"]
    }
    out["packaging"] = data["packaging"]
    if "cover_asset_id" in plan:
        _require("cover_frame" not in plan, "封面只能选一张商品原图或一帧成片")
        image = script._ref(plan, data["assets"], ("image",), "封面", key="cover_asset_id")
        out["cover"] = {"asset_id": image["asset_id"], "path": image["path"], "sha256": image["sha256"]}
    else:
        frame = plan.get("cover_frame", 0)
        _require(type(frame) is int and 0 <= frame < round(data["target"] * _media().FPS),
                 "cover_frame 应为成片内从零开始的整数帧号")
        out["cover"] = {"frame": frame, "fps": _media().FPS}
    out.update({k: prod[k] for k in ("sku_id", "platform", "market", "product_id", "shop_id", "url")})
    spoken = [[r["shot_number"], r["start"], r["end"], r["spoken"]] for r in data["rows"] if r["spoken"]]
    master = plan.get("audio_master")
    if spoken:
        out["spoken"] = spoken
        if master:
            out["audio_script_sha256"] = jobs.digest([data["assets"][master]["sha256"], spoken])
    out.update(
        script_ready=True,
        script_sha256=trace.hash_file(root, script.SCRIPT),
        board_sha256=trace.hash_file(root, script.BOARD),
        plan_sha256=trace.hash_file(root, META + "/plan.json"),
        product_sha256=trace.hash_file(root, META + "/product.json"),
        offer_sha256=trace.hash_file(root, META + "/offer.json") if data.get("offer") else "",
        offer_id=(data.get("offer") or {}).get("offer_id", ""),
        window_start=plan.get("window_start"),
        window_end=plan.get("window_end"),
        shot_count=len(data["rows"]),
    )
    return data


def _preflight(root, data, out, latest, audit):
    tasks = jobs.prepare(root, data, check=audit)
    ceiling = data["plan"].get("budget_credits")
    money = jobs.budget(root, tasks, ceiling, check=audit)
    out.update(estimated_credits=money["estimated_credits"], cost=money)
    tasks = [job for job in tasks if "borrowed" not in job]
    if tasks:
        auth = [data["product"]["sku_id"], tasks, ceiling]
        if money["estimated_credits"] or money["spent"]:
            _scope(out, latest, "budget", auth)
        external = [job for job in tasks if job["external"]]
        if external:
            _scope(out, latest, "transfer", [data["product"]["sku_id"], external])
        if not money["within_budget"]:
            _issue(out, "EC-budget-limit", "预算缺失或不足，需覆盖实扣、在途和待生成的完整任务")
    return money


def _render_data(root, data, out, money, audit):
    if out.get("spoken"):
        _require(
            out.get("audio_script_sha256")
            and data["plan"].get("audio_script_sha256") == out["audio_script_sha256"],
            "口播或时间轴与主音轨未核对，按当前稿重录、回听并登记 audio_script_sha256",
        )
    jobs.bind_outputs(root, data, money, check=audit)
    # 报价仅换覆盖层，包装文案不影响渲染。音频、画面和每个引用按实物字节绑定。
    used = {r["binding"]["asset_id"] for r in data["rows"]}
    master = data["plan"].get("audio_master")
    if master is not None:
        used.add(master)
    inputs = {k: [data["assets"][k][f] for f in ("role", "path", "sha256")] for k in used}
    data["evidence"] = {
        cid: out["evidence"][cid] for row in data["rows"] for cid in row["binding"]["claim_ids"]
    }
    data["originals"] = {k: v["path"] for k, v in data["assets"].items() if v["role"] == "image"}
    data["render_sha256"] = jobs.digest(
        [
            3,
            data["product"]["sku_id"],
            inputs,
            data["evidence"],
            data["originals"],
            master,
            data["rows"],
            data["target"],
        ]
    )
    out.update(render_sha256=data["render_sha256"])
    # 限于本次只读核对。实际渲染前后和发布包校验各自重新读取源文件。
    out["edit"] = _media().edit_list(root, data, _cache=audit.hashes)


def _reports(root, data, verified):
    """只复核显式登记的质检报告，不在查看状态时启动推理。"""
    if __package__:
        from . import history_index, media_qc
    else:
        import history_index
        import media_qc
    refs = data["plan"].get("media_reports", {})
    _require(isinstance(refs, dict), "media_reports 须为镜号到报告指纹的映射")
    by_shot = {r["shot_number"]: r["binding"] for r in data["rows"]}
    for number, report_id in refs.items():
        _require(number == "final" or number in by_shot, "质检报告镜号不在剪辑单")
        bind = by_shot.get(number)
        generated = bool(bind and bind["source"] == "generated" and not (root / META / "reuse.json").exists())
        _require(isinstance(report_id, str) and trace.HEX.fullmatch(report_id), "质检报告指纹无效")
        report = media_qc.verify(root, report_id, require_current=generated)
        source = report["source"]
        expected = data["assets"][bind["asset_id"]]["sha256"] if bind else verified["artifact_sha256"]
        _require(report["ok"] and expected == source["sha256"], f"{number} 质检未通过或来源不符")
        if not bind and verified.get("page_version") == 3:
            _require(history_index.resolve(root, source["path"], expected) == verified["artifact"],
                     "整片质检报告未绑定本次送审或移交的成片")
        if generated:
            job = next(j for j in data["plan"]["generation_jobs"] if j["job_id"] == bind["job_id"])
            _require(source["unit"] == "本片" and source["shot"] == job["shot_number"], "质检报告绑错镜头")
    return refs


def _release(root, data, out, latest, quick, preparing):
    verified = _media().verify(root, data, quick=quick)
    out.update(verified)
    refs = _reports(root, data, verified)
    plan, prod, offer = data["plan"], data["product"], data.get("offer")
    proof = [prod, offer, plan["bindings"], plan.get("packaging_claims"), data["packaging"], out["cover"]]
    movie = [verified["artifact_sha256"], verified["receipt_sha256"], out["render_sha256"], refs]
    identity = {
        k: out[k]
        for k in (
            "sku_id",
            "platform",
            "market",
            "shop_id",
            "product_id",
            "url",
            "offer_id",
            "window_start",
            "window_end",
            "artifact",
            "artifact_sha256",
            "script_sha256",
            "board_sha256",
            "render_sha256",
            "product_sha256",
            "offer_sha256",
            "plan_sha256",
        )
    }
    _scope(out, latest, "product", [proof, movie])
    _scope(out, latest, "segments", [movie, out["board_sha256"]])
    _scope(out, latest, "whole", movie)
    disclosure = plan.get("disclosure")
    if (
        not isinstance(disclosure, dict)
        or disclosure.get("ad") not in ("mark", "not_applicable")
        or disclosure.get("ai") not in ("mark", "not_applicable")
        or not isinstance(disclosure.get("basis"), str)
        or not disclosure["basis"].strip()
        or (plan.get("generation_jobs") and disclosure["ai"] != "mark")
    ):
        _issue(out, "EC-disclosure", "需分别登记 disclosure.ad、ai 及核验依据 basis，生成内容须标明 AI")
    else:
        # 交付只移动实体，不改变审核对象。披露绑定同一合成收据，不绑定可变的物理位置。
        subject = identity
        if verified.get("page_version") == 3:
            subject = {**identity, "artifact": verified["receipt_sha256"]}
        _scope(out, latest, "disclosure", [subject, disclosure, data["packaging"]])
    out["rejected"] = [scope for scope, token in out["scopes"].items()
                       if latest.get(scope, {}).get("decision") == "reject" and latest[scope]["sha256"] == token]
    if verified.get("film_status") == "rejected" and not out["rejected"]:
        _issue(out, "EC-rejected", "当前成片仍为驳回版，须重新确认审核决定")
    # 内部交付从不自动获得对外发布授权，独立记录 publish 不改写旧包。
    approvals = {k: v for k, v in out["approvals"].items() if k != "publish"}
    control = [
        {**prod, "assets": [a for a in prod["assets"] if a["role"] != "audio"]},
        plan["bindings"],
        plan["generation_jobs"],
        plan.get("offer_shots", []),
        plan["packaging_claims"],
        out["cover"],
        {k: v["sha256"] for k, v in data["assets"].items() if v["role"] == "generated"},
    ]
    language = prod.get("language", "zh-CN")
    _require(isinstance(language, str) and language.strip(), "请填写发布语言")
    body = dict(
        identity,
        schema_version=1,
        language=language,
        review_sha256=jobs.digest(approvals),
        media_reports=refs,
        review=verified["review"],
        control_sha256=jobs.digest(control),
        approvals=approvals,
        disclosure=disclosure,
        packaging=data["packaging"],
        cover=out["cover"],
        hook=data["rows"][0]["spoken"],
        hook_subtitle=data["rows"][0]["subtitle"],
    )
    out["package"] = body
    if not preparing and out["ok"]:
        release = script.release_file(root)
        saved = script._load(root, release, optional=True)
        if saved is None:
            _issue(out, "EC-package", "已审，等待 package 生成发布包", state="review", file=release)
        else:
            signed = {**body, "packaged_at": saved.get("packaged_at")}
            if not signed["packaged_at"] or saved != {**signed, "release_sha256": jobs.digest(signed)}:
                _issue(out, "EC-stale", "发布包内容或审核版本已变化", state="stale", file=release)
            else:
                out["release_sha256"] = saved["release_sha256"]
                _scope(out, latest, "publish", saved["release_sha256"], required=False)
                out["message"] = "发布包已核对，未执行外发"
    out["publication_authorized"] = bool(out.get("release_sha256") and "publish" in out["approvals"])


def _evaluate(root, stage, *, quick=False, preparing=False, now=None):
    out = _result(stage)
    data = None
    hashes = {}
    try:
        _require(stage in STAGES, "未知带货阶段")
        data = _script(root, out, now or datetime.now(UTC), hashes)
        if stage == "auto":
            if (os.path.lexists(root / script.release_file(root))
                    or os.path.lexists(root / "04_分镜/当前版本清单.json")
                    or any((root / "04_分镜/成片").glob("*.mp4"))):
                stage = "release"
            elif state_io.project_path(root, "_tasks.jsonl").is_file():
                stage = "generate"
            else:
                stage = "script"
            out["stage"] = stage
        if stage == "script":
            changed = trace.files_changed(hashes)
        else:
            state_io.watch_file(_safe(root, LOG), hashes)
            audit = jobs.JobCheck(root, hashes=hashes)
            latest, _ = _read_approvals(root)
            money = _preflight(root, data, out, latest, audit)
            if out["ok"] and stage in ("render", "release"):
                _render_data(root, data, out, money, audit)
                if stage == "release":
                    state_io.watch_file(_safe(root, script.release_file(root)), hashes)
                    versions = _media().versions
                    state_io.watch_file(_safe(root, versions.MANIFEST), hashes)
                    doc = versions.manifest(root)
                    if doc:
                        film = doc["film"]
                        paths = versions.paths(film["render_sha256"], film["version"])
                        for name in {**paths, "artifact": film["path"]}.values():
                            state_io.watch_file(_safe(root, name), hashes)
                    _release(root, data, out, latest, quick, preparing)
            changed = audit.changed()
        if changed:
            # 废弃整份旧判断，避免调用方从失败结果中拿到旧授权、报价或选片。
            out = _result(stage)
            _issue(out, "EC-changed", "核对期间计划、任务、素材或审批发生变化，请重新核对", state="stale")
            data = None
    except ERRORS as exc:
        if data is not None:
            # 保留补录口播所需的对稿信息，丢弃未完成核验的授权、费用和发布包。
            diagnostic = {k: out[k] for k in ("script_ready", "spoken", "audio_script_sha256") if k in out}
            out, data = {**_result(stage), **diagnostic}, None
        _issue(out, "EC-" + out["stage"], str(exc) or "资料或产物不完整")
    return out, data


def check(root, stage="script", *, quick=False, now=None):
    root = Path(root).resolve()
    out, data = _evaluate(root, stage, quick=quick, now=now)
    if stage == "render" and out["ok"]:
        try:
            out["inputs"] = _media().render(root, data, apply=False)["inputs"]
        except ERRORS as exc:
            _issue(out, "EC-media", exc, file="04_分镜", fix="核对原件、主音轨和 FFmpeg 环境")
    return out


def review_gate(project):
    """直接核验实物、帧区间和人工决定，无独立片段的带货作品也不得空审通过。"""
    info, _ = _evaluate(Path(project).resolve(), "release", preparing=True, quick=True)
    count = info.get("shot_count", 0)
    findings = info["findings"]
    approved = {"product", "segments", "whole", "disclosure"} <= info["approvals"].keys()
    if info["ok"] and not (count and approved and info.get("artifact_sha256") and info.get("receipt_sha256")):
        _issue(info, "EC-review", "缺少当前成片、有效时段或审核依据")
    failures = sum(item["level"] == "FAIL" for item in findings)
    return {"ok": info["ok"], "expected": count, "reviewed": count if "segments" in info["approvals"] else 0,
            "bad_lines": 0, "findings": findings, "mode": "commerce",
            "summary": {"total": len(findings), "fail": failures, "warn": len(findings) - failures}}


def refresh_history(root):
    _media().versions.refresh_history(Path(root).resolve())


def review_page(root, apply=False):
    """原合成收据绑定时段页。通用双轨入口复用它，不按成片目录猜版本。"""
    root = Path(root).resolve()
    versions = _media().versions
    if apply and os.path.lexists(root / versions.MANIFEST):
        with _lock(root, playback=True):
            refresh_history(root)
            info, data = _evaluate(root, "render")
            try:
                _require(info["ok"], info["message"])
                _media().verify(root, data, quick=True, restore_page=True)
            except ERRORS:
                # 不覆盖来源不明的网页；仅已知生成页能被替换为不可播放的缺口说明。
                versions.write_page(root, versions.REVIEW, versions.STALE)
    info = check(root, "release", quick=True)
    ready = bool(info.get("artifact_sha256") and info.get("shot_count")
                 and not info.get("rejected") and info.get("film_status") != "rejected")
    out = root / info.get("review", versions.REVIEW)
    return {"ready": ready, "segments": info["shot_count"] if ready else 0, "whole": int(ready),
            "gaps": [] if ready else [info["message"]], "out": str(out)}


def estimate(root, retry=0.10):
    root = Path(root).resolve()
    out = _result("estimate")
    audit = jobs.JobCheck(root)
    data = _script(root, out, datetime.now(UTC), audit.hashes)
    tasks = jobs.prepare(root, data, check=audit)
    costs = jobs.budget(root, tasks, data["plan"].get("budget_credits"), retry, check=audit)
    return {**out, **costs, "shots": len(tasks), "subtotal": costs["remaining_cost"], "retry_ratio": retry}


def guard_submit(root, args, trace_sha):
    """在 task_ledger 排他锁内重查，拒绝过期计划、重复发单与未授权的费用。"""
    info = check(root, "generate")
    _require(info["ok"], info["message"])
    job = next((j for j in info["cost"]["jobs"] if j["job_id"] == args.job_id), None)
    _require(
        job and args.unit == "本片" and args.shot == job["shot_number"] and job["input_sha256"] == trace_sha,
        "任务编号、来源镜或实际生成输入与计划不一致",
    )
    _require(job["action"] == "submit", "该任务已在执行或可直接复用，拒绝重复计费")
    _require(args.est_credits in (None, job["credits"]), "估算与计划不一致")
    return job["credits"]


def review(root, scope, decision, by, reason, expect, apply=False):
    root = Path(root).resolve()
    _require(scope in SCOPES and decision in ("approve", "reject"), "审核范围或决定不正确")
    stage = "generate" if scope in ("budget", "transfer") else "release"

    def subject():
        info = check(root, stage)
        if scope not in info["scopes"]:
            raise ValueError(info["message"] if not info["ok"] else "本项目无需该项授权")
        return info["scopes"][scope], info

    if not apply:
        return {"ok": True, "scope": scope, "dry_run": True, "sha256": subject()[0]}
    for text in (by, reason):
        trace.check_text(text)
        _require(text.strip() and len(text) <= 500 and len(text.splitlines()) == 1, "请填真实审核人和单行依据")
    with _lock(root):
        token, info = subject()
        _require(expect == token, "审核对象已变化或缺少 --expect-sha，请重新预览")
        _, previous = _read_approvals(root)
        record = {
            "scope": scope,
            "decision": decision,
            "by": by,
            "reason": reason,
            "sha256": token,
            "at": datetime.now(UTC).isoformat(),
            "previous": previous,
        }
        record["event_sha256"] = jobs.digest(record)
        state_io.append_jsonl(root / LOG, record)
        if info.get("page_version") == 3 and scope in ("product", "segments", "whole", "disclosure"):
            if decision == "reject":
                _media().change_status(root, info, "rejected")
            elif info["film_status"] == "rejected" and not (set(info["rejected"]) - {scope}):
                _media().change_status(root, info, "candidate")
    return {"ok": True, "scope": scope, "dry_run": False, "decision": decision, "sha256": token}


def package(root, apply=False):
    root = Path(root).resolve()
    if not apply:
        out, _ = _evaluate(root, "release", preparing=True)
        return {**out, "dry_run": True}
    with _lock(root):
        out, _ = _evaluate(root, "release", preparing=True)
        if not out["ok"]:
            return out
        release = script.release_file(root)
        old = script._load(root, release, optional=True)
        body = out["package"]
        target = _safe(root, release)
        if old:
            unsigned = {k: v for k, v in old.items() if k != "release_sha256"}
            _require(jobs.digest(unsigned) == old.get("release_sha256"), "旧发布包校验失败，请先保存并核对原件")
            if unsigned == {**body, "packaged_at": old.get("packaged_at")}:
                return check(root, "release", quick=True)
            archive = _safe(root, script.release_file(root, "history/" + old["release_sha256"] + ".json"))
            archive.parent.mkdir(exist_ok=True)
            if archive.exists():
                _require(trace._json(archive) == old, "历史归档冲突")
            else:
                state_io.write_json(archive, old)
        if out.get("page_version") == 3 and out["film_status"] != "approved":
            _media().change_status(root, out, "approved")
            current, _ = _evaluate(root, "release", preparing=True, quick=True)
            _require(current["ok"] and out["approvals"] == current["approvals"]
                     and out["artifact_sha256"] == current["artifact_sha256"], "交付时审核对象变化，未生成发布包")
            body = current["package"]
        signed = {**body, "packaged_at": datetime.now(UTC).isoformat()}
        signed["release_sha256"] = jobs.digest(signed)
        state_io.write_json(target, signed)
    return check(root, "release", quick=True)


def render(root, apply=False, *, edit_only=False):
    root = Path(root).resolve()
    out, data = _evaluate(root, "render")
    if not out["ok"] or edit_only:
        return out
    with _lock(root) if apply else nullcontext():
        rendered = _media().render(root, data, apply=apply)
        if apply:
            current, _ = _evaluate(root, "render")
            _require(
                current["ok"] and current["render_sha256"] == data["render_sha256"],
                "合成中输入变化，已保留历史版本，请核实后重新渲染",
            )
            rendered.update(_media().verify(root, data))
    return {**out, **rendered, "dry_run": not apply}


def selftest():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        for d in ("01_资产", "02_项目", "03_脚本", "04_分镜", "05_发布", "06_云端AI key"):
            (root / d).mkdir()
        state_io.write_json(root / "studio.json", {"form": "short", "target_seconds": 15, "schema": 3})
        assert enable(root)["change"] and not (root / META).exists()
        assert enable(root, True)["change"] and not enable(root)["change"]
        assert not check(root)["ok"] and not check(root, "release")["ok"]
        assert not (root / script.release_file(root)).exists()
    print("selftest PASS（只读预览、显式启用、模板拦截）")


def _run(args):
    root = args.root.resolve()
    _require(root.is_dir(), "目录不存在")
    if args.command == "enable":
        return enable(root, args.apply)
    if args.command == "check":
        return check(root, args.stage)
    if args.command == "estimate":
        return estimate(root)
    if args.command == "review":
        return review(root, args.scope, args.decision, args.by, args.reason, args.expect_sha, args.apply)
    if args.command == "edit":
        return render(root, edit_only=True)
    if args.command == "render":
        return render(root, args.apply)
    if args.command == "package":
        return package(root, args.apply)
    if __package__:
        from . import commerce_campaign as campaign
    else:
        import commerce_campaign as campaign
    if args.command == "init-campaign":
        return campaign.init_campaign(root, args.apply)
    if args.command == "variants":
        return campaign.variants(root, args.apply)
    return campaign.report(root, args.csv)


def main(argv=None):
    parser = argparse.ArgumentParser(description="单品短视频工作室，写入须显式 --apply")
    if (sys.argv[1:] if argv is None else argv) == ["--selftest"]:
        selftest()
        return 0
    sub = parser.add_subparsers(dest="command", required=True)
    for command, help_text in {
        "enable": "显式为已建档短片开启带货模式并备份原配置",
        "check": "检查当前阶段",
        "estimate": "按真实生成任务估算",
        "edit": "输出分轨剪辑单",
        "render": "GPU 合成与审片页",
        "review": "按指纹记录人工审核决定",
        "package": "核验后生成发布包，不对外发送",
        "init-campaign": "从 A 版建立活动预览",
        "variants": "预算内创建独立变体",
        "report": "按发布记录复盘",
    }.items():
        cmd = sub.add_parser(command, help=help_text)
        cmd.add_argument("root", type=Path)
        cmd.add_argument("--json", action="store_true")
        if command in ("enable", "render", "review", "package", "init-campaign", "variants"):
            group = cmd.add_mutually_exclusive_group()
            group.add_argument("--apply", action="store_true")
            group.add_argument("--dry-run", action="store_true")
        if command == "check":
            cmd.add_argument("--stage", choices=STAGES, default="auto")
        if command == "review":
            cmd.add_argument("--scope", required=True, choices=SCOPES)
            cmd.add_argument("--decision", choices=("approve", "reject"))
            cmd.add_argument("--by")
            cmd.add_argument("--reason")
            cmd.add_argument("--expect-sha")
        if command == "report":
            cmd.add_argument("--csv", type=Path, default=Path("performance.csv"))
    args = parser.parse_args(argv)
    if args.command == "review":
        if args.apply and not all((args.by, args.reason, args.decision, args.expect_sha)):
            parser.error("--apply 必须提供 --decision、--by、--reason 和 --expect-sha")
        args.decision = args.decision or "approve"
    try:
        result = _run(args)
    except ERRORS as exc:
        result = _result(args.command)
        _issue(result, "EC-" + args.command, str(exc))
    result.setdefault("findings", [])
    if not args.json and result.get("message"):
        print(result["message"])
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
