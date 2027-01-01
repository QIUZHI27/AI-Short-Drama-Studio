"""记录实际生成输入，逐镜只读核对最新任务、当前来源与成片摘要。

python scripts/generation_trace.py verify <项目> [--require-trace] [--json]
由 task_ledger.submit 调用 capture。此处不连接供应商，也不触发重新生成。
"""
import argparse
import hashlib
import json
import math
import re
import sys
import tempfile
from pathlib import Path, PureWindowsPath

if __package__:
    from .input_freeze import sha256_file
    from .state_io import file_revision, project_path, strict_json, watch_file
    from .validate_storyboard import read_text_any, shot_key, strip_fences
else:
    from input_freeze import sha256_file
    from state_io import file_revision, project_path, strict_json, watch_file
    from validate_storyboard import read_text_any, shot_key, strip_fences


ROLES = {"character", "scene", "prop", "style", "image", "first_frame", "last_frame",
         "video", "audio", "motion", "voice"}
REQUIRED = {"model", "model_version", "fps", "frames", "width", "height", "seed"}
OPTIONAL = {"version", "provider", "prompt", "prompt_file", "storyboard", "negative_prompt",
            "references", "workflow_file", "parameters", "compiled"}
HEX = re.compile(r"[0-9a-f]{64}")
SECRET_NAME = re.compile(
    r"api[_. -]?key|access[_. -]?key|token(?:$|[_. -])|secret|password|"
    r"passwd|authorization|private[_ -]?key|credentials?|cookie|口令|密钥|密码|令牌", re.IGNORECASE)
SECRET_VALUE = re.compile(
    r"(?:api[_ -]?key|access[_ -]?key|token|secret|password|passwd|authorization|cookie|"
    r"口令|密钥|密码|令牌)['\"]?\s*[:=]|https?://[^/\s]+@|bearer\s+\S+|"
    r"[?&#](?:[\w.-]*[-_.])?(?:signature|sig|credential|key|auth|hmac|auth_key|"
    r"ossaccesskeyid|awsaccesskeyid|key-pair-id|policy)=|"
    r"-----BEGIN [\w ]*PRIVATE KEY-----|(?<![a-z0-9])(?:sk-|gh[pousr]_|github_pat_)[\w-]{12,}|"
    r"AKIA[A-Z0-9]{16}|eyJ[\w-]{8,}\.[\w-]+\.[\w-]+", re.IGNORECASE)


def check_text(value):
    """在文本进入台账前拦截常见凭证格式。报错不得包含原文。"""
    if (not isinstance(value, str) or "\0" in value or SECRET_VALUE.search(value)
            or re.search(r"[\ud800-\udfff]", value)):
        raise ValueError("文本无效或疑似含凭证，拒绝登记")


def relative_path(path):
    """在任何操作系统上均拒绝盘符、UNC、父目录、数据流和项目密钥目录。"""
    check_text(path)
    name = path.replace("\\", "/")
    for part in name.split("/"):
        if (not part or part.endswith((" ", ".")) or re.search(r'[:*?"<>|\x00-\x1f]', part)
                or PureWindowsPath(part).is_reserved() or SECRET_NAME.search(part)
                or part.lower() in {".git", ".aws", ".ssh", ".npmrc", ".netrc", "key", "keys",
                                    "id_rsa", "id_ed25519", "id_dsa", "id_ecdsa"}
                or part.lower().endswith(("云端ai key", ".pem", ".pfx", ".p12", ".key"))
                or part.lower().startswith(".env")):
            raise ValueError("请使用项目内相对路径，不得引用密钥或特殊文件")
    return name


def _file(root, path):
    base = Path(root).resolve(strict=True)
    target = base
    for part in relative_path(path).split("/"):
        target = target / part
        if target.is_symlink() or (hasattr(target, "is_junction") and target.is_junction()):
            raise ValueError("不允许链接文件或链接目录")
    if not target.is_file() or not target.resolve(strict=True).is_relative_to(base):
        raise ValueError("文件缺失或不在项目内")
    return target


def _stamp(file):
    stamp = file_revision(file)
    if stamp is None:
        raise FileNotFoundError("待核对的文件已不存在")
    return stamp


def files_changed(hashes):
    """仅在一次检查内复用摘要，结束前再次确认已读文件的版本。"""
    return any(file_revision(path) != stamp for path, stamp in hashes)


def hash_file(root, path, *, _cache=None):
    """按 1 MiB 分块读取。仅在同一轮核对中复用未变化的共享文件摘要。"""
    file = _file(root, path)
    stamp = _stamp(file)
    if _cache is not None and _cache.get((file, stamp)) is not None:
        return _cache[file, stamp]
    digest = sha256_file(file)
    if _stamp(file) != stamp:
        raise ValueError("读取过程中文件发生变更，请待写入完成后再核对")
    if _cache is not None:
        _cache[file, stamp] = digest
    return digest


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def _json(file, board=False):
    try:
        text = strip_fences(read_text_any(file)) if board else file.read_bytes().decode("utf-8-sig")
        return strict_json(text)
    except (RecursionError, ValueError) as exc:
        raise ValueError("JSON 不合法，请检查编码、重复键及非有限数字") from exc


def _schema(obj, required, optional=()):
    if not isinstance(obj, dict) or not required.issubset(obj) or obj.keys() - required - set(optional):
        raise ValueError("生成规格有未知项或缺少必填字段")


def _container(value, kind, field):
    if not isinstance(value, kind):
        expected = "数组" if kind is list else "对象"
        raise ValueError(f"{field} 须为 JSON {expected}")  # noqa: TRY004 外部文件内容错误
    return value


def _text(value):
    check_text(value)
    if not value.strip():
        raise ValueError("必填文本不能为空")
    return value


def _parameters(value, depth=0):
    if depth > 16:
        raise ValueError("parameters 嵌套过深")
    if isinstance(value, dict):
        for key, item in value.items():
            if not re.fullmatch(r"[\w.-]+", _text(key)) or SECRET_NAME.search(key):
                raise ValueError("参数名无效或疑似含凭证")
            _parameters(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _parameters(item, depth + 1)
    elif isinstance(value, str):
        check_text(value)
    elif type(value) is float:
        if not math.isfinite(value):
            raise ValueError("参数必须是有限数")
    elif value is not None and type(value) not in (int, bool):
        raise ValueError("参数必须为 JSON 值")


def _shot_id(value):
    if type(value) not in (int, str):
        raise ValueError("分镜号须为整数或字符串")
    return _text(str(value)).strip()


def _shot_text(root, source, cache):
    board = _json(watch_file(_file(root, source["path"]), cache), board=True)
    shots = _container(board, dict, "分镜").get("shots")
    by_number = {}
    for row in _container(shots, list, "shots"):
        number = shot_key(_shot_id(_container(row, dict, "分镜条目").get("shot_number")))
        if number in by_number:
            raise ValueError("分镜号重复")
        by_number[number] = row
    key = shot_key(source["shot"])
    if key not in by_number:
        raise ValueError("分镜未找到指定镜号")
    return by_number[key].get(source["field"])


def _compiled(data, root, cache):
    """复核分段来源。回看历史仅依赖已存快照，现用输入须能从原始意图逐字重建。"""
    code = data["compiled"]
    keys = {"version", "intent", "target", "intent_sha256", "target_sha256", "compiler_sha256",
            "profile", "mode", "language", "segments"}
    bound = {"unit", "shot", "continuity_sha256"}
    _schema(code, keys, bound)
    if (type(code["version"]) is not int or code["version"] != 1 or code["language"] not in ("zh", "en")
            or ("prompt_file" in data or "storyboard" in data)
            or (bound.intersection(code) and not bound.issubset(code))):
        raise ValueError("编译来源版本、正文来源或镜号绑定无效")
    for field in ("intent", "target"):
        if relative_path(code[field]) != code[field]:
            raise ValueError("编译输入须使用项目内规范相对路径")
    for field in ("intent_sha256", "target_sha256", "compiler_sha256", "continuity_sha256"):
        if field in code and not HEX.fullmatch(_text(code[field])):
            raise ValueError("编译来源指纹无效")
    for field in ("profile", "mode", "unit", "shot"):
        if field in code:
            value = _text(code[field])
            if re.search(r"[/\\\x00-\x1f]", value) or value.strip() != value:
                raise ValueError("编译来源标识无效")
    pos = 0
    for segment in _container(code["segments"], list, "compiled.segments"):
        _schema(segment, {"source", "start", "end"})
        if (not re.fullmatch(r"[A-Za-z0-9_.\[\]-]+", _text(segment["source"]))
                or type(segment["start"]) is not int or segment["start"] != pos
                or type(segment["end"]) is not int or segment["end"] <= pos):
            raise ValueError("编译正文来源区间重叠、缺失或无效")
        pos = segment["end"]
    if pos != len(data["prompt"]):
        raise ValueError("编译来源未覆盖完整正文")
    if root is not None:
        if __package__:
            from . import prompt_compiler
        else:
            import prompt_compiler
        for key in ("intent", "target"):
            watch_file(_file(root, code[key]), cache)
        if "unit" in code:
            watch_file(project_path(root, "_continuity.json"), cache)
        compiled = prompt_compiler.compile_spec(root, code["intent"], code["target"], unit=code.get("unit"),
                                                shot=code.get("shot"), _cache=cache)
        if _canonical(compiled) != _canonical(data):
            changed = [k for k in ("intent_sha256", "target_sha256", "compiler_sha256", "continuity_sha256")
                       if compiled["compiled"].get(k) != code.get(k)]
            raise ValueError("编译结果与当前来源不符，请重新编译并审核" +
                             ("（" + "、".join(changed) + "）" if changed else ""))


def matches_shot(trace, unit, shot):
    code = trace.get("compiled", {})
    return "unit" not in code or (code["unit"], code["shot"]) == (unit, shot)


def _normalize(data, root=None, cache=None):
    """读取规格和复核历史使用同一套约束。历史校验不访问当前素材。"""
    stored = root is None
    _schema(data, REQUIRED, OPTIONAL | ({"workflow_sha256"} if stored else set()))
    trace = dict(data)
    if type(trace.setdefault("version", 1)) is not int or trace["version"] != 1:
        raise ValueError("仅支持 version=1")
    for key in ("model", "model_version", "provider"):
        if key in trace:
            _text(trace[key])
    for key in ("width", "height", "frames"):
        if type(trace[key]) is not int or trace[key] <= 0:
            raise ValueError(f"{key} 须为正整数")
    fps, seed = trace["fps"], trace["seed"]
    if type(fps) not in (int, float) or fps <= 0 or (type(fps) is float and not math.isfinite(fps)):
        raise ValueError("fps 须为正有限数")
    if seed is not None and (type(seed) is not int or seed < 0):
        raise ValueError("seed 须为非负整数，未返回时显式填写 null")
    check_text(trace.setdefault("negative_prompt", ""))
    _parameters(_container(trace.setdefault("parameters", {}), dict, "parameters"))

    sources = data.keys() & {"prompt_file", "storyboard"}
    if len(sources) > 1 or (not stored and len(sources) + int("prompt" in data) != 1):
        raise ValueError("prompt、prompt_file、storyboard 只能选一项")
    if "prompt_file" in data:
        path = trace["prompt_file"] = relative_path(data["prompt_file"])
        if not stored:
            try:
                trace["prompt"] = watch_file(_file(root, path), cache).read_bytes().decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                raise ValueError("prompt_file 须为 UTF-8 文本") from exc
    if "storyboard" in data:
        board = data["storyboard"]
        _schema(board, {"path", "shot"}, {"field"})
        field = board.get("field", "video_prompt")
        if field not in ("video_prompt", "prompt_text"):
            raise ValueError("storyboard.field 须为 video_prompt 或 prompt_text")
        trace["storyboard"] = {"path": relative_path(board["path"]),
                               "shot": _shot_id(board["shot"]), "field": field}
        if not stored:
            trace["prompt"] = _shot_text(root, trace["storyboard"], cache)
    _text(trace.get("prompt"))
    if "compiled" in data:
        _compiled(data, root, cache)

    def digest(path, recorded):
        if not stored:
            return hash_file(root, path, _cache=cache)
        if not isinstance(recorded, str) or not HEX.fullmatch(recorded):
            raise ValueError("文件摘要无效")
        return recorded

    refs = _container(data.get("references", []), list, "references")
    endpoints = set()
    trace["references"] = []
    for i, ref in enumerate(refs):
        _schema(ref, {"role", "path"}, {"purpose", "sha256"} if stored else {"purpose"})
        role, path = _text(ref["role"]), relative_path(ref["path"])
        if role not in ROLES or role in endpoints:
            raise ValueError(f"references[{i}].role 未知或首尾帧重复")
        if role in ("first_frame", "last_frame"):
            endpoints.add(role)
        purpose = ref.get("purpose", "")
        check_text(purpose)
        try:
            sha = digest(path, ref.get("sha256"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"references[{i}] 文件或摘要无效") from exc
        trace["references"].append({"role": role, "purpose": purpose, "path": path, "sha256": sha})
    if "workflow_file" in data:
        path = trace["workflow_file"] = relative_path(data["workflow_file"])
        trace["workflow_sha256"] = digest(path, data.get("workflow_sha256"))
    elif "workflow_sha256" in data:
        raise ValueError("工作流摘要缺少来源")
    return trace


def capture(root, spec_path, *, _cache=None):
    """哈希只覆盖解析后的实际输入和来源，不受规格排版、相邻镜改稿影响。"""
    path = relative_path(spec_path)
    trace = _normalize(_json(watch_file(_file(root, path), _cache)), root, _cache)
    trace["spec_path"] = path
    trace["sha256"] = hashlib.sha256(_canonical(trace)).hexdigest()
    return trace


def validate(trace):
    """检查落账结构及摘要，不用已改动的当前文件反推历史。"""
    data = dict(_container(trace, dict, "生成快照"))
    sha = data.pop("sha256", None)
    path = relative_path(data.pop("spec_path", None))
    clean = _normalize(data)
    clean["spec_path"] = path
    payload = _canonical(clean)
    if payload != _canonical({**data, "spec_path": trace["spec_path"]}) or hashlib.sha256(payload).hexdigest() != sha:
        raise ValueError("生成快照格式或摘要不符")


def _diff(old, new, prefix=""):
    if isinstance(old, dict) and isinstance(new, dict):
        for key in sorted(old.keys() | new.keys()):
            name = f"{prefix}.{key}" if prefix else key
            if key not in old or key not in new:
                yield name
            else:
                yield from _diff(old[key], new[key], name)
    elif isinstance(old, list) and isinstance(new, list):
        for i in range(max(len(old), len(new))):
            name = f"{prefix}[{i}]"
            if i >= min(len(old), len(new)):
                yield name
            else:
                yield from _diff(old[i], new[i], name)
    elif type(old) is not type(new) or old != new:
        yield prefix


def diff_fields(old, new):
    """比较影响生成的变量。仅移动规格或提示词文件不算改动正文。"""
    ignored = {"sha256", "spec_path", "version", "prompt_file", "storyboard", "workflow_file", "compiled"}
    return [field for field in _diff(old, new) if field.split(".", 1)[0] not in ignored]


def verify(root, *, require_trace=False, _snapshot=None, _cache=None):
    if __package__:
        from . import manifest, task_ledger, versions
    else:
        import manifest
        import task_ledger
        import versions
    root = Path(root)
    if not root.is_dir():
        raise ValueError("项目目录不存在")
    current_tasks = _snapshot if _snapshot is not None else task_ledger.snapshot(root)
    if current_tasks.path != task_ledger.ledger_path(root):
        raise ValueError("生成台账与当前项目不符")
    latest, bad = current_tasks.latest, current_tasks.bad_lines
    findings, successes = [], []
    hashes = _cache if _cache is not None else {}
    checked = skipped = 0
    ledger = current_tasks.path.relative_to(root).as_posix()

    def add(rule, message, fix, file=ledger, level="FAIL"):
        findings.append({"level": level, "rule": rule, "file": file, "line": 0,
                         "msg": message, "fix": fix})

    if bad:
        add("G01", f"台账有 {bad} 行损坏或冲突", "核对事件顺序与输入摘要，保留原始记录")
    for (unit, shot), row in latest.items():
        trace = row.get("trace")
        label = f"{unit}/{shot} 第 {row['attempt']} 次"
        if trace is None:
            skipped += 1
            if require_trace:
                add("G07", f"{label} 未记录生成快照", "核对原始提交记录，后续提交带 --input-spec")
            continue
        checked += 1
        # snapshot 已用 validate 复核全部历史结构和摘要，损坏记录计入 bad。
        path = trace["spec_path"]
        if trace["seed"] is None:
            add("G06", f"{label} 未记录随机种子，无法严格复现", "保留任务回执", path, "WARN")
        try:
            current = capture(root, path, _cache=hashes)
        except (ValueError, OSError) as exc:
            reason = str(exc) if isinstance(exc, ValueError) else "文件不可读取"
            add("G02", f"{label} 无法核对输入，{reason}", "核对生成规格、镜号和素材位置", path)
        else:
            if current["sha256"] != trace["sha256"]:
                fields = [k for k in _diff(trace, current) if k != "sha256"]
                add("G03", f"{label} 生成输入变化，字段 {'、'.join(fields)}",
                    "核对生成时的正文、参数与素材顺序，按需重新审核", path)
        if row.get("draft_sha256"):
            try:
                draft = versions.draft_digest(root, unit, shot)
            except (ValueError, OSError):
                draft = None
            if draft != row["draft_sha256"]:
                add("G03", f"{label} 提交后对应稿件发生变化", "核对改稿范围，重新生成受影响的片段或整片", path)
        if row["status"] == "success":
            successes.append(row)
            try:
                actual = hash_file(root, versions.artifact_path(root, row, hashes), _cache=hashes)
            except (ValueError, OSError):
                actual = None
            if not actual or actual != row.get("artifact_sha256"):
                add("G04", f"{label} 产物缺失或摘要不符", "核对成功回执指向的原始产物")
    if successes:
        for issue in manifest.trace_issues(root, successes, _cache=hashes):
            add("G05", issue, "核对该镜生成记录、清单绑定与实际成片")
    if require_trace and not latest:
        add("G07", "没有可核对的生成记录", "检查项目目录与任务台账")
    if files_changed(hashes):
        add("G09", "核对期间生成输入、清单或产物发生变化", "请等待文件稳定后重新核对")
    if current_tasks.changed():
        add("G08", "核对期间任务台账发生变化，本次结果已失效", "等待登记结束后重新核对")
    fail = sum(f["level"] == "FAIL" for f in findings)
    return {"ok": not fail, "findings": findings, "checked": checked, "skipped": skipped,
            "summary": {"total": len(findings), "fail": fail, "warn": len(findings) - fail}}


def selftest():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        spec = {"model": "demo", "model_version": "1", "prompt": "入镜。", "seed": 0,
                "width": 960, "height": 544, "frames": 96, "fps": 24}
        path = root / "spec.json"
        path.write_text(json.dumps(spec), encoding="utf-8")
        old = capture(root, path.name)
        validate(old)
        path.write_text(json.dumps({**spec, "prompt": "出镜。"}), encoding="utf-8")
        new = capture(root, path.name)
        assert old["sha256"] != new["sha256"] and diff_fields(old, new) == ["prompt"]
        try:
            validate({**old, "seed": 1})
        except ValueError:
            pass
        else:
            raise AssertionError("未识别快照改动")
    print("selftest PASS（快照、正文差异、篡改检测）")


def _inspect(args):
    """预检和回看共用脱敏视图。历史记录不依赖当前素材或原稿仍在原位。"""
    root = Path(args.root)
    if not root.is_dir():
        raise ValueError("项目目录不存在")
    result = {}
    if args.command == "preview":
        trace = capture(root, args.input_spec)
    else:
        if __package__:
            from . import task_ledger
        else:
            import task_ledger
        rows, bad = task_ledger.history(root)
        if bad:
            raise ValueError("台账含损坏或冲突记录，无法可靠回看")
        matches = [r for r in rows if r["unit"] == args.unit and r["shot"] == args.shot
                   and (args.attempt is None or r["attempt"] == args.attempt)]
        if not matches or not matches[-1]["trace"]:
            raise ValueError("指定任务没有快照，请核对集号、镜号和提交次数")
        row = matches[-1]
        trace = row["trace"]
        if "strategy" in row:
            result["strategy"] = row["strategy"]
        if "settled_status" in row:
            result["settled_status"] = row["settled_status"]
        result.update({k: row[k] for k in ("unit", "shot", "attempt", "job_id", "status",
                                          "artifact", "artifact_sha256", "actual_credits")})
    result["input_sha256"] = trace["sha256"]
    feedback = getattr(args, "use_feedback", False)
    if args.profile or feedback:
        if __package__:
            from . import model_profiles
        else:
            import model_profiles
        if args.profile not in (None, "auto", *model_profiles.PROFILES):
            raise ValueError("可选模型档案为 auto、" + "、".join(model_profiles.PROFILES))
        diagnosis = model_profiles.diagnose(trace, profile=args.profile)
        result.update(diagnosis)
        symptoms = getattr(args, "symptom", [])
        line = getattr(args, "line", "general")
        if args.command == "show":
            if __package__:
                from . import review_ledger
            else:
                import review_ledger
            events, bad = review_ledger.load_events(root)
            related = [e for e in events if e.get("attempt") == row["attempt"]
                       and e["shot"] == review_ledger.shot_id(row)]
            if bad or (related and not review_ledger.matches(row, related[-1])):
                raise ValueError("审片数据异常，暂不能关联修订建议，省略 --profile 可单独回看快照")
            if related and related[-1]["verdict"] == "fail":
                symptoms = related[-1]["symptoms"]
                line = related[-1]["line"]
        result["repairs"] = model_profiles.repair_tips(diagnosis, symptoms)
        if feedback:
            if __package__:
                from . import repair_catalog
            else:
                import repair_catalog
            result["feedback"] = repair_catalog.advice(root, trace, diagnosis["mode"], line,
                                                       symptoms, args.holdout_unit)
    if args.include_content:
        result["trace"] = trace
    else:
        result["trace"] = {k: v for k, v in trace.items()
                           if k not in ("prompt", "negative_prompt", "parameters", "references")}
        result["trace"]["references"] = [{k: ref[k] for k in ("role", "path", "sha256")}
                                          for ref in trace["references"]]
        for key in ("prompt", "negative_prompt", "parameters"):
            value = trace[key]
            payload = value.encode("utf-8") if isinstance(value, str) else _canonical(value)
            result[key + "_sha256"] = hashlib.sha256(payload).hexdigest()
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="只读核对逐镜生成输入和产物")
    parser.add_argument("--selftest", action="store_true")
    sub = parser.add_subparsers(dest="command")
    check = sub.add_parser("verify")
    check.add_argument("root")
    check.add_argument("--require-trace", action="store_true",
                       help="没有任务或任一镜最新提交未记录快照时判定失败")
    check.add_argument("--json", action="store_true")
    preview = sub.add_parser("preview", help="只读预检输入，取得提交前指纹")
    preview.add_argument("--input-spec", required=True, help="项目内的规格相对路径")
    preview.add_argument("--symptom", action="append", default=[], help="针对已观察到的 F 编码给出修订建议，可重复")
    preview.add_argument("--line", choices=("general", "walk"), default="general",
                         help="匹配历史反馈时使用的评测口径，默认 general")
    show = sub.add_parser("show", help="按集、镜和提交次数回看快照")
    show.add_argument("--unit", required=True)
    show.add_argument("--shot", required=True)
    show.add_argument("--attempt", type=int, help="省略时查看最新尝试")
    for command in (preview, show):
        command.add_argument("root")
        command.add_argument("--profile", default="auto" if command is preview else None,
                             help="按模型和版本诊断。预检默认 auto，历史回看需显式启用")
        command.add_argument("--include-content", action="store_true", help="显示私有原文、完整参数与素材用途")
        command.add_argument("--use-feedback", action="store_true", help="附加本项目同条件下的候选改词策略")
        command.add_argument("--holdout-unit", action="append", default=[], help="留出集只用于复核，需配合 --use-feedback")
        command.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.selftest:
        selftest()
        return 0
    if args.command in ("preview", "show"):
        if args.holdout_unit and not args.use_feedback:
            parser.error("--holdout-unit 需与 --use-feedback 一起使用")
        try:
            info = _inspect(args)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        except OSError:
            print("无法读取项目或台账", file=sys.stderr)
            return 4
        if args.json or args.include_content:
            print(json.dumps(info, ensure_ascii=False, indent=2))
        else:
            if args.command == "show":
                print(f"{info['unit']}/{info['shot']} 第 {info['attempt']} 次 {info['status']}")
                if "strategy" in info:
                    print(f"登记策略 {info['strategy']}")
            trace = info["trace"]
            print(f"{trace['model']} {trace['model_version']}  {trace['width']}×{trace['height']}  "
                  f"{trace['frames']} 帧  {trace['fps']} fps  参考素材 {len(trace['references'])} 项")
            print(f"输入指纹 {info['input_sha256']}")
            if "profile" in info:
                print(f"提示词档案 {info['profile']}")
                for f in info["findings"]:
                    print(f"[{f['level']} {f['rule']}] {f['msg']}。{f['fix']}")
                for tip in info["guidance"]:
                    print(f"  · {tip}")
                for tip in info["repairs"]:
                    print(f"  [{tip['symptom']}] {tip['action']} {tip['check']}")
            if "feedback" in info:
                advice = info["feedback"]
                for f in advice["findings"]:
                    print(f"[反馈 {f['rule']}] {f['msg']}。{f['fix']}")
                if not advice["candidates"]:
                    print("暂无可用的同条件候选。以上为通用修订建议。")
                for g in advice["candidates"]:
                    print(f"  [候选 {g['strategy']}] 在 {g['independent_shots']} 镜、"
                          f"{g['distinct_baselines']} 组原始输入上观察到修复，"
                          f"每次有效修复 {g['credits_per_effective']} 积分。{g['action']} {g['check']}")
                    h = g["holdout"]
                    if h is not None:
                        print(f"    同条件留出组有效 {h['effective']}/{h['eligible']}，反例 {h['counterexamples']}，"
                              f"排除 {h['excluded']}，偏好旧稿或都差 {h['votes']['older'] + h['votes']['both_bad']} 票")
                    else:
                        print("    暂无同条件留出对照，须人工复核。")
        return 0 if info.get("ok", True) else 1
    if args.command != "verify":
        parser.print_help()
        return 2
    try:
        report = verify(Path(args.root), require_trace=args.require_trace)
    except (ValueError, OSError):
        print("无法读取项目或台账，请检查目录与权限。", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"最新提交核对 {report['checked']} 镜，跳过无快照记录 {report['skipped']} 镜")
        for f in report["findings"]:
            print(f"[{f['level']} {f['rule']}] {f['msg']}。{f['fix']}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
