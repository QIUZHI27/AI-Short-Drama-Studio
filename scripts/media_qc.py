"""实片技术信号与可选的本地图文对照。机器检查不改审片、盲评或任务记录。"""
import argparse
import hashlib
import json
import math
import re
import sys
from pathlib import Path

if __package__:
    from . import generation_trace as trace
    from . import history_index, media_report, task_ledger, versions
else:
    import generation_trace as trace
    import history_index
    import media_report
    import task_ledger
    import versions


def _digest(value):
    return hashlib.sha256(trace._canonical(value)).hexdigest()


def _asset(root, path):
    path = trace.relative_path(path)
    if trace._file(root, path).stat().st_nlink != 1:
        raise ValueError("请用作品内的独立文件")
    return {"path": path, "sha256": trace.hash_file(root, path)}


def _source(root, video=None, unit=None, shot=None, attempt=None):
    if video is not None:
        if any(k is not None for k in (unit, shot, attempt)):
            raise ValueError("文件和回执只能选一种来源")
        return _asset(root, video)
    if not unit or not shot or (attempt is not None and (type(attempt) is not int or attempt < 1)):
        raise ValueError("缺少 --video，或请提供 --unit、--shot 及可选的 --attempt")
    rows, bad = task_ledger.history(root)
    matches = [r for r in rows if (r["unit"], r["shot"]) == (unit, shot)
               and (attempt is None or r["attempt"] == attempt)]
    if bad or not matches or matches[-1]["status"] != "success" or not matches[-1]["trace"]:
        raise ValueError("所选回执无法核对，须为已追踪且生成成功的尝试")
    row = matches[-1]
    # 显式复查旧尝试时才允许按位置索引追溯。当前任务只接受清单核准的移交。
    path = (versions.artifact_path(root, row) if attempt is None
            else history_index.resolve(root, row["artifact"], row["artifact_sha256"]))
    source = _asset(root, path)
    if source["sha256"] != row["artifact_sha256"]:
        raise ValueError("原片与生成回执不符，拒绝关联")
    t = row["trace"]
    source.update(unit=unit, shot=shot, attempt=row["attempt"], input_sha256=t["sha256"],
                  expected={k: t[k] for k in ("width", "height", "frames", "fps")})
    return source


def _plan(root, path):
    if path is None:
        return {}, None
    info = _asset(root, path)
    spec = trace._json(trace._file(root, path))
    trace._schema(spec, {"version"}, {"anchors", "references", "require_audio"})
    if (type(spec["version"]) is not int or spec["version"] != 1
            or type(spec.get("require_audio", False)) is not bool):
        raise ValueError("质检计划须为 version=1，require_audio 为布尔值")
    for key in ("anchors", "references"):
        if key in spec:
            trace._container(spec[key], list, key)
    if not (spec.get("anchors") or spec.get("references") or spec.get("require_audio")):
        raise ValueError("质检计划不能为空")
    if spec.get("anchors") or spec.get("references"):
        if __package__:
            from . import media_semantics
        else:
            import media_semantics
        try:
            media_semantics.validate_inputs(spec.get("anchors"), spec.get("references"), root=root)
        except media_semantics.Invalid as exc:
            raise ValueError(str(exc)) from exc
    info["references"] = [_asset(root, r["path"]) for r in spec.get("references", [])]
    if trace.hash_file(root, path) != info["sha256"]:
        raise ValueError("质检计划在读取时发生变化")
    return spec, info


def _recheck(root, source, plan, *, require_current=False):
    try:
        expected = {**source, "path": history_index.resolve(root, source["path"], source["sha256"])}
    except ValueError as exc:
        raise ValueError("视频或回执已变更，请重新质检") from exc
    if "unit" in source:
        current = _source(root, unit=source["unit"], shot=source["shot"],
                          attempt=None if require_current else source["attempt"])
    elif require_current:
        raise ValueError("工作室复核须提供绑定实际生成回执的报告，单文件报告请单独 verify")
    else:
        current = _source(root, video=expected["path"])
    if current != expected:
        raise ValueError("视频或回执已变更，请重新质检")
    if plan and _plan(root, plan["path"])[1] != plan:
        raise ValueError("质检计划或参考图已变更，请重新质检")


def _finding(code, msg, fix, level="FAIL", **kwargs):
    return {"rule": code, "msg": msg, "fix": fix, "level": level, **kwargs}


def _result(findings, **fields):
    fails = sum(f["level"] == "FAIL" for f in findings)
    return {"ok": not fails, "findings": findings, **fields,
            "summary": {"fail": fails, "warn": sum(f["level"] == "WARN" for f in findings),
                        "total": len(findings)}}


def _compare(source, signals, require_audio):
    findings = list(signals["findings"])
    if not signals["available"] or not signals["ok"]:
        findings.append(_finding("MQ1", signals.get("reason") or "未取得完整 GPU 信号",
                                 "核对解码器、显卡、格式和完整性。未自动切换 CPU"))
        return findings
    if require_audio and not signals["audio"]["present"]:
        findings.append(_finding("MQ2", "本镜要求声音，原片没有音轨", "核对导出与原始音轨"))
    for key, expected in source.get("expected", {}).items():
        actual = signals["video"].get(key)
        if actual is None or not math.isclose(actual, expected, abs_tol=0.01 if key == "fps" else 0):
            findings.append(_finding("MQ3", f"{key} 生成输入 {expected}，实际 {actual}",
                                     "核对平台回执、转码和文件版本", "WARN", field=key))
    return findings


def _semantic_findings(result):
    if result["status"] == "not_requested":
        return []
    if result["status"] != "checked" or not result["ok"]:
        return [_finding("MQ4", result.get("reason") or "未取得完整语义证据",
                         "核对本地模型、CUDA、参考图和英文对照描述")]
    findings = []
    for item in result["evidence"]:
        if item["kind"] != "text":
            continue
        worst = item["worst"]
        if worst["score"] <= 0:
            findings.append(_finding("MQ5", f"{item['label']} 在最低分抽样帧未优于反例",
                                     "定位原帧，核对目标是否在指定区域、是否被遮挡及反例是否恰当",
                                     "WARN", frame=worst["frame"], start=worst["time"], score=worst["score"]))
    return findings


def inspect(root, *, video=None, unit=None, shot=None, attempt=None, plan=None, model_dir=None,
            device="cuda:0", sample_count=8, require_audio=False):
    """仅分析指定版本。先核对输入，推理后再比对，避免把运行中替换的文件当成证据。"""
    root = Path(root).resolve(strict=True)
    if not root.is_dir() or not re.fullmatch(r"cuda:[0-9]+", device) or not 1 <= sample_count <= 32:
        raise ValueError("请核对项目目录、CUDA 设备和抽样数 1–32")
    source = _source(root, video, unit, shot, attempt)
    spec, plan_info = _plan(root, plan)
    require_audio = require_audio or spec.get("require_audio", False)
    requested = bool(model_dir is not None or spec.get("references") or spec.get("anchors"))
    if __package__:
        from . import media_signals
    else:
        import media_signals
    samples = []
    signals = media_signals.inspect_media(trace._file(root, source["path"]), device=device,
                                          samples=samples if requested else None, sample_count=sample_count)
    findings = _compare(source, signals, require_audio)
    semantic = {"status": "not_requested", "evidence": []}
    if requested:
        if not model_dir or not samples or not signals["available"] or not signals["ok"]:
            semantic = {"status": "unavailable", "evidence": [],
                        "reason": "缺少本地 --model-dir" if not model_dir else "未取得有效抽样帧"}
        else:
            if __package__:
                from . import media_semantics
            else:
                import media_semantics
            semantic = media_semantics.inspect_semantics(
                samples, root=root, model_dir=Path(model_dir), anchors=spec.get("anchors"),
                references=spec.get("references"), device=device)
        findings.extend(_semantic_findings(semantic))
    _recheck(root, source, plan_info)
    # 追踪参与出报告的实现。升级渲染或度量规则后可另存一份，原包保持不动。
    modules = [Path(__file__), Path(media_report.__file__), Path(media_signals.__file__),
               Path(__file__).with_name("studio_ui.py")]
    if requested:
        modules.append(Path(__file__).with_name("media_semantics.py"))
    rules = _digest({m.name: m.read_text(encoding="utf-8") for m in modules})
    return _result(findings, version=1, page_version=2, rules_sha256=rules, source=source, plan=plan_info,
                   settings={"sample_count": sample_count, "require_audio": require_audio, "device": device},
                   signals=signals, semantics=semantic, human_review_required=True)


def verify(root, report_id, *, require_current=False):
    """重验本地证据包及其输入，允许按原尝试复查，绝不推断它是当前最新成片。"""
    data = media_report.load(root, report_id)
    if not isinstance(data, dict) or _digest(data) != report_id or data.get("version") != 1:
        raise ValueError("质检报告指纹或版本不符")
    try:
        _recheck(root, data["source"], data["plan"], require_current=require_current)
        media_report.verify_page(root, report_id, data)
        result = _result(data["findings"], report_id=report_id, source=data["source"], human_review_required=True,
                         inspection_ok=data["ok"], inspection_summary=data["summary"])
        if data["ok"] is not result["ok"] or result["summary"] != data["summary"]:
            raise ValueError("原始技术检查状态与诊断内容不一致")
    except (TypeError, KeyError, AttributeError, IndexError) as exc:
        raise ValueError("质检报告格式无效") from exc
    return result


def _print(result):
    if source := result.get("source"):
        print(f"原片 {source['path']}  SHA-256 {source['sha256']}")
    if signals := result.get("signals"):
        print(f"技术信号 {signals['available']}，图文对照 {result['semantics']['status']}")
        for e in result["semantics"]["evidence"]:
            w = e["worst"]
            print(f"  {e['label']}  最低 {w['score']:.4f}  帧 {w['frame']}  {w['time']:.3f}s")
    for f in result["findings"]:
        where = f" {f['start']:.3f}s" if "start" in f else ""
        print(f"[{f['level']} {f['rule']}]{where} {f['msg']}。{f['fix']}")
    if "page" in result:
        print(f"回看 {result['page']}")
    if "inspection_ok" in result:
        print(f"报告与输入匹配，原技术检查完成 {result['inspection_ok']}")
    print("仅供定位和复查。成片仍需正式审片。")


def selftest():
    signal = {"available": True, "ok": True, "audio": {"present": False}, "video": {"frames": 120},
              "findings": []}
    assert not _compare({"expected": {"frames": 120}}, signal, False)
    assert _compare({}, signal, True)[0]["rule"] == "MQ2"
    assert _compare({"expected": {"frames": 96}}, signal, False)[0]["level"] == "WARN"
    assert _semantic_findings({"status": "unavailable"})[0]["level"] == "FAIL"
    print("media_qc selftest PASS（缺音轨、规格偏差与未取得语义证据）")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selftest", action="store_true")
    sub = parser.add_subparsers(dest="command")
    check = sub.add_parser("inspect", help="检查单个本地视频或一次实际任务的产物")
    verify_cmd = sub.add_parser("verify", help="核对已存报告、原片及参考输入是否仍匹配")
    for p in (check, verify_cmd):
        p.add_argument("root", type=Path)
        p.add_argument("--json", action="store_true")
    check.add_argument("--video", help="项目内相对路径。也可改用 --unit 和 --shot")
    check.add_argument("--unit")
    check.add_argument("--shot")
    check.add_argument("--attempt", type=int)
    check.add_argument("--plan", help="项目内质检计划 JSON")
    check.add_argument("--model-dir", help="本机 CLIP safetensors 模型目录，启用语义检查")
    check.add_argument("--sample-count", type=int, default=8)
    check.add_argument("--device", default="cuda:0")
    check.add_argument("--require-audio", action="store_true")
    check.add_argument("--save", action="store_true", help="写入本地证据包和回看片页")
    verify_cmd.add_argument("--report-id", required=True)
    verify_cmd.add_argument("--require-current", action="store_true", help="要求对应同镜最新的已追踪成功回执")
    args = parser.parse_args(argv)
    if args.selftest:
        return selftest()
    if not args.command:
        parser.print_help()
        return 2
    try:
        root = args.root.resolve(strict=True)
        if args.command == "verify":
            result = verify(root, args.report_id, require_current=args.require_current)
        else:
            result = inspect(root, video=args.video, unit=args.unit, shot=args.shot, attempt=args.attempt,
                             plan=args.plan, model_dir=args.model_dir, device=args.device,
                             sample_count=args.sample_count, require_audio=args.require_audio)
            if args.save and result["signals"]["available"]:
                report_id = _digest(result)
                page = media_report.save(root, result, report_id)
                result = {**result, "report_id": report_id, "page": page}
    except (OSError, ValueError, RuntimeError, RecursionError, OverflowError, ImportError) as exc:
        message = str(exc) if type(exc) is ValueError else "无法完成检查，请核对文件权限、依赖和 CUDA 后端"
        result = _result([_finding("MQ0", message, "先检查作品路径、回执、计划与运行环境")])
    if args.json:
        print(json.dumps(result, allow_nan=False, ensure_ascii=False, indent=2))
    else:
        _print(result)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
