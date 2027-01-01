# -*- coding: utf-8 -*-
"""视觉验收账本（ai-short-drama-studio 技能）。

解决什么问题：项目规则说「未实际查看生成的图/视频，不得声称视觉验收通过」，
但这句话过去只靠自觉。文件存在、JSON 过机检、拼接命令 exit 0——都不能证明
人（或 agent）真的看过那一镜。

这个脚本把「看了」变成可核验的记录：每镜登记一次审阅，写清看了哪个文件、
什么时候看的、结论是什么、发现了什么问题。**未登记的镜头不予通过**。

设计来源：2026-11-30 GitHub 反推项目调研里 video-reverse-storyboard 的
「回执 + 门禁」形态（该项目无许可证，只借形态，不复制其代码）。核心做法是
审阅进度账本 + 定稿前强制 gate；本实现改成适合本项目的轻量版。

用法：
  # 登记一次审阅（看完一镜后）
  python scripts/review_ledger.py mark <项目目录> --shot 第1集/S001 \\
      --file 05_shots/第1集/视频段/段01.mp4 --verdict pass --note "动作连贯，花型比例正确"

  # 记录发现的问题（判定为 fail 时必须写 note）
  python scripts/review_ledger.py mark <项目目录> --shot 第1集/S002 \\
      --file 05_shots/第1集/视频段/段02.mp4 --verdict fail --note "第三秒手部穿模"

  # 查看进度（读缺口）
  python scripts/review_ledger.py status <项目目录>

  # 定稿门禁：有未审阅的镜头则 exit 1，不生成任何东西
  python scripts/review_ledger.py gate <项目目录> [--json]

短视频与短剧的 _review_ledger.jsonl 分别放在 02_项目、02_项目文档，兼容根目录旧账本（追加写，不覆盖历史）。

退出码：
  0  通过
  1  有缺口（未审阅的镜 / 有 fail 未复检）
  2  用法或路径错误
"""
import argparse
import json
import re
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path

if __package__:
    from . import generation_trace, task_ledger
    from . import state_io, versions
    from .manifest import shot_unit, tracked_shot
    from .state_io import (
        append_jsonl,
        project_path,
        file_revision,
        read_jsonl,
        source_files,
        strict_json,
        watch_file,
        write_lock,
    )
else:
    import generation_trace
    import task_ledger
    import state_io
    import versions
    from manifest import shot_unit, tracked_shot
    from state_io import (
        append_jsonl,
        project_path,
        file_revision,
        read_jsonl,
        source_files,
        strict_json,
        watch_file,
        write_lock,
    )

LEDGER_NAME = "_review_ledger.jsonl"
VERDICTS = ("pass", "fail", "provisional")
# references/prompt-craft.md 的成片症状。与提示词规则 Lxx 分开记录。
SYMPTOMS = ("F01", "F02", "F03", "F05", "F06", "F07", "F09", "F10",
            "F11", "F12", "F17", "F19", "F20")


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ledger_path(project: Path) -> Path:
    return project_path(project, LEDGER_NAME)


def _valid_event(ev):
    if not (isinstance(ev.get("shot"), str) and ev["shot"].strip()
            and ev.get("verdict") in VERDICTS and isinstance(ev.get("ts", ""), str)
            and all(ev.get(k) is None or isinstance(ev[k], str) for k in ("reviewer", "note"))):
        return False
    if "attempt" not in ev:
        if "file_sha256" in ev and (not isinstance(ev.get("file"), str)
                                     or not isinstance(ev["file_sha256"], str)
                                     or not generation_trace.HEX.fullmatch(ev["file_sha256"])):
            return False
        return not any(k in ev for k in ("input_sha256", "artifact_sha256", "symptoms",
                                         "checked", "usable_seconds"))
    if type(ev["attempt"]) is not int or ev["attempt"] < 1:
        return False
    for key in ("input_sha256", "artifact_sha256"):
        if not isinstance(ev.get(key), str) or not re.fullmatch("[0-9a-f]{64}", ev[key]):
            return False
    for key in ("symptoms", "checked"):
        codes = ev.get(key)
        if not isinstance(codes, list) or not all(c in SYMPTOMS for c in codes):
            return False
        if len(codes) != len(set(codes)):
            return False
    seconds = ev.get("usable_seconds")
    return (isinstance(ev.get("file"), str) and bool(ev["file"])
            and ev.get("line") in ("general", "walk")
            and set(ev["symptoms"]) <= set(ev["checked"])
            and (ev["verdict"] == "fail" or not ev["symptoms"])
            and (ev["verdict"] != "fail" or bool(str(ev.get("note") or "").strip()))
            and (seconds is None or (ev["verdict"] == "pass" and type(seconds) in (int, float)
                                     and 0 < seconds <= sys.float_info.max)))


def shot_id(row):
    return f"{row['unit']}/{row['shot']}"


def _within_duration(trace, seconds):
    if seconds is None:
        return True
    # 半帧以内的取整误差允许通过。此处校验登记值，无法代替实测。
    return Decimal(str(seconds)) * Decimal(str(trace["fps"])) <= trace["frames"] + Decimal("0.5")


def matches(row, review):
    """只接受与成功回执逐项吻合的审片记录。"""
    return bool(row and review and row["trace"] and row["status"] == "success"
                and review["shot"] == shot_id(row) and review.get("attempt") == row["attempt"]
                and review.get("file") == row["artifact"]
                and review.get("artifact_sha256") == row["artifact_sha256"]
                and review.get("input_sha256") == row["trace"]["sha256"]
                and _within_duration(row["trace"], review.get("usable_seconds")))


def artifact_matches(project, row):
    try:
        return generation_trace.hash_file(project, versions.artifact_path(project, row)) == row["artifact_sha256"]
    except (ValueError, OSError):
        return False


def _bind(project, ev, args):
    attempt = getattr(args, "attempt", None)
    symptoms = sorted(set(getattr(args, "symptom", [])))
    checked = sorted(set(getattr(args, "checked", [])) | set(symptoms))
    seconds = getattr(args, "usable_seconds", None)
    line = getattr(args, "line", None)
    rows, bad = task_ledger.history(project)
    candidates = [r for r in rows if shot_id(r) == ev["shot"]]
    if attempt is None:
        if checked or seconds is not None or line or (candidates and candidates[-1]["trace"]):
            raise ValueError("关联生成记录或标注症状时需传 --attempt N")
        return
    selected = [r for r in candidates if r["attempt"] == attempt]
    if bad or len(selected) != 1 or not selected[0]["trace"] or selected[0]["status"] != "success":
        raise ValueError("未找到唯一且可追踪的成功回执，请核对台账、集号/镜号和 --attempt")
    row = selected[0]
    if ev["file"] and generation_trace.relative_path(ev["file"]) not in (
            row["artifact"], versions.artifact_path(project, row)):
        raise ValueError("审片路径与本次生成回执不一致")
    if not artifact_matches(project, row):
        raise ValueError("成片缺失或内容已改变，不能沿用该次回执")
    ev.update(attempt=attempt, input_sha256=row["trace"]["sha256"],
              artifact_sha256=row["artifact_sha256"], file=row["artifact"], file_exists=True,
              symptoms=symptoms, checked=checked, usable_seconds=seconds, line=line or "general")
    if not _valid_event(ev):
        raise ValueError("仅 fail 可标注症状，仅 pass 可记大于零的实际可用秒数")
    if not _within_duration(row["trace"], seconds):
        raise ValueError("实记可用时长超过本次生成规格，请核对帧数和帧率")


def load_events(project: Path, consume=list):
    return read_jsonl(ledger_path(project), _valid_event, consume)


def fold(events):
    """把事件流折叠成「每镜最新状态」。

    后写的事件覆盖先写的：同一镜先 fail 后 pass，最终状态是 pass（已复检通过）。
    """
    state = {}
    for e in events:
        shot = e.get("shot")
        if not shot:
            continue
        state[shot] = e
    return state


def cmd_mark(args):
    project = Path(args.project)
    if not project.is_dir():
        print(f"项目目录不存在：{project}", file=sys.stderr)
        return 2
    if not args.shot.strip():
        print("镜号不能为空", file=sys.stderr)
        return 2
    if args.verdict not in VERDICTS:
        print(f"verdict 必须是 {'/'.join(VERDICTS)}，实得 {args.verdict}",
              file=sys.stderr)
        return 2
    if args.verdict == "fail" and not (args.note or "").strip():
        print("判定 fail 时必须写 --note 说明发现的问题", file=sys.stderr)
        return 2

    ev = {
        "ts": now(),
        "shot": args.shot,
        "file": args.file or "",
        "file_exists": False,
        "verdict": args.verdict,
        "note": (args.note or "").strip(),
        "reviewer": args.reviewer or "",
    }
    try:
        lp = ledger_path(project)
        for key in ("shot", "file", "note", "reviewer"):
            generation_trace.check_text(ev[key])
        with write_lock(lp):
            _bind(project, ev, args)
            if "attempt" not in ev and ev["file"]:
                ev["file"] = generation_trace.relative_path(ev["file"])
                ev["file_exists"] = (project / ev["file"]).is_file()
                if ev["file_exists"]:
                    ev["file_sha256"] = generation_trace.hash_file(project, ev["file"])
                elif ev["verdict"] == "pass":
                    raise ValueError("文件不存在，不能登记通过")
            append_jsonl(lp, ev)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"审核记录写入失败，请先核对账本：{exc}", file=sys.stderr)
        return 4

    # 记录已落盘。页面更新失败时只重建页面，不重复登记审片事件。
    try:
        if __package__:
            from . import dual_review
        else:
            import dual_review
        for folder in versions.units(project):
            if folder.name == "04_分镜" or args.shot.startswith(folder.name + "/"):
                dual_review.refresh_unit(folder)
    except (ValueError, OSError, RecursionError) as exc:
        print(f"审片已登记，双轨页需单独重建：{exc}", file=sys.stderr)
    print(f"已登记 {args.shot}  {args.verdict}")
    if args.file and not ev["file_exists"]:
        print(f"  注意：{args.file} 在项目目录下不存在，已按原文记录")
    print(f"  账本：{lp}")
    return 0


def expected_shots(project: Path, tracked_files=(), tracked=(), *, _cache=None, _bindings=None):
    """从分镜目录推断应该审阅哪些镜。

    每集优先读 _manifest.json（生成清单，最权威）；没有则扫视频段目录。
    两者都没有时返回空——调用方需接受「无法枚举」并提示。
    """
    shots = set()
    covered = set()
    clips = []
    for manifest in source_files(project, ("_manifest.json", ".mp4")):
        if manifest.name != "_manifest.json":
            if manifest.parent.name == "视频段" and manifest.suffix.lower() == ".mp4":
                clips.append(manifest)
            continue
        try:
            data = strict_json(watch_file(manifest, _cache).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, RecursionError) as exc:
            raise ValueError(f"无法读取审阅清单 {manifest}：{exc}") from exc
        folder = manifest.parent
        if folder.name == "视频段":
            folder = folder.parent
        if not isinstance(data, dict):
            raise ValueError(f"审阅清单格式无效：{manifest}")
        seen = set()
        for key in ("segments", "shots", "clips"):
            items = data.get(key, [])
            if not isinstance(items, list):
                raise ValueError(f"审阅清单 {key} 格式无效：{manifest}")
            for item in items:
                if not isinstance(item, dict):
                    raise ValueError(f"审阅清单条目格式无效：{manifest}")
                sid = item.get("shot") or item.get("id") or item.get("name")
                if type(sid) not in (str, int) or not str(sid).strip() or str(sid) in seen:
                    raise ValueError(f"审阅清单镜号缺失、无效或重复：{manifest}")
                seen.add(str(sid))
                unit = shot_unit(project, folder, str(sid), tracked)
                name = f"{unit}/{tracked_shot(unit, str(sid), tracked)}"
                shots.add(name)
                if _bindings is not None and item.get("file"):
                    _bindings[name] = (manifest.parent / item["file"]).relative_to(project).as_posix()
                covered.add(folder)
    # 按集回退，避免一集有清单时漏掉其他集的视频。
    for f in clips:
        folder = f.parent.parent
        # 追踪回执已给出逻辑镜号。A-v1、A-v2 不能被按文件主名重复算作两镜。
        if folder not in covered and f not in tracked_files:
            name = f"{shot_unit(project, folder, f.stem, tracked)}/{f.stem}"
            shots.add(name)
            if _bindings is not None:
                _bindings[name] = f.relative_to(project).as_posix()
    return sorted(shots)


def analyze(project: Path, *, verify_files=True):
    """返回应审镜头、当前审片、缺口和异常行数。"""
    return _analyze(project, task_ledger.snapshot(project), verify_files=verify_files)


def _legacy_movies(project, state, latest):
    """旧工程出现整片时也要审整片。没有清单的多候选不擅自选版。"""
    for folder in [project / "04_分镜", *(project / "07_分镜").glob("第*集")]:
        if not folder.is_dir() or versions.exists(folder):
            continue
        short = folder.name == "04_分镜"
        units = {"短片", "本片", "04_分镜"} if short else {folder.name}
        master = state_io.short_master(project) if short else None
        movies = [p for p in (folder / "成片").glob("*") if p.suffix.lower() in versions.MEDIA]
        ids = {sid for sid in (*state, *latest) if sid.endswith("/整片") and sid[:-3] in units}
        if not movies and not master and not ids:
            continue
        sid = next(iter(ids)) if len(ids) == 1 else ("本片" if short else folder.name) + "/整片"
        if len(ids) > 1 or len(movies) > 1:
            yield sid, None
        elif master and movies and generation_trace.sha256_file(master) != generation_trace.sha256_file(movies[0]):
            yield sid, None
        else:
            yield sid, (master or (movies[0] if movies else None))


def _analyze(project, tasks, *, verify_files, _cache=None):
    latest = {shot_id(row): row for row in tasks.latest.values()}
    if len(latest) != len(tasks.latest):
        raise ValueError("集号与镜号拼接后有歧义，无法确认审片对象")
    reviewed = set()

    def current(events):
        for event in events:
            sid = event["shot"]
            if "attempt" in event:
                reviewed.add(sid)
                if sid in latest and event["attempt"] != latest[sid]["attempt"]:
                    continue
            yield event

    state, bad = load_events(project, lambda events: fold(current(events)))
    bad += tasks.bad_lines
    tracked = {k for k, r in latest.items() if r["trace"]}
    files = {project / path for path in tasks.artifacts}
    movies = dict(_legacy_movies(project, state, latest))
    bindings = {}
    planned = expected_shots(project, files, tasks.latest, _cache=_cache, _bindings=bindings)
    reviewed.update(sid for sid, ev in state.items() if ev.get("file")
                    and Path(ev["file"]).parent.name == "视频段" and "attempt" not in ev)
    expected = sorted(set(planned) | tracked | reviewed | set(movies))
    gaps = []
    for sid in expected:
        e = state.get(sid)
        if sid in movies and (not movies[sid] or (e and e.get("file") != movies[sid].relative_to(project).as_posix())):
            gaps.append({"shot": sid, "why": "整片缺失、存在多份候选或审核路径不符"})
        elif e is None:
            gaps.append({"shot": sid, "why": "未审阅"})
        elif (sid in tracked or "attempt" in e) and not matches(latest.get(sid), e):
            gaps.append({"shot": sid, "why": "审片与最新生成回执不一致"})
        elif verify_files and sid in tracked and not artifact_matches(project, latest[sid]):
            gaps.append({"shot": sid, "why": "审阅后成片缺失或内容改变"})
        elif sid not in tracked and sid not in movies and e.get("file") and bindings.get(sid) != e["file"]:
            gaps.append({"shot": sid, "why": "审核路径与实际镜头不一致或片段缺失"})
        elif sid not in tracked and e.get("verdict") == "pass":
            try:
                if not e.get("file_sha256") or generation_trace.hash_file(
                        project, e["file"], _cache=_cache) != e["file_sha256"]:
                    raise ValueError
            except (ValueError, OSError):
                gaps.append({"shot": sid, "why": "缺少有效的实物审核指纹，请指定 --file 重新审阅"})
        elif e.get("verdict") == "fail":
            gaps.append({"shot": sid, "why": "判定 fail 未复检",
                         "note": e.get("note", "")})
        elif e.get("verdict") == "provisional":
            gaps.append({"shot": sid, "why": "暂定，证据不足",
                         "note": e.get("note", "")})
    if verify_files:
        for folder in versions.units(project):
            if not state_io.commerce_project(project):
                _version_gaps(folder, tasks, gaps, _cache)
    return expected, state, gaps, bad


def _version_gaps(folder, tasks, gaps, cache):
    info = versions.inspect(folder, tasks=tasks, cache=cache, require_pass=True)
    failures = []
    for entry in info["history"]:
        if not entry.get("reason"):
            continue
        sid = f"{entry['unit']}/{entry['shot']}"
        if not any(item["shot"] == sid for item in gaps):
            gap = {"shot": sid, "why": entry["reason"]}
            gaps.append(gap)
            failures.append(gap)
    return failures


def cmd_status(args):
    project = Path(args.project)
    if not project.is_dir():
        print(f"项目目录不存在：{project}", file=sys.stderr)
        return 2
    try:
        if state_io.commerce_project(project):
            result = gate(project)
            print(f"带货时段审阅进度：{result['reviewed']}/{result['expected']}")
            for item in result["findings"]:
                print(item["msg"])
            return 0
        expected, state, gaps, bad = analyze(project)
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if not expected:
        print("无法枚举应审阅的镜头（找不到 _manifest.json 或 视频段/ 目录）")
        print(f"已登记 {len(state)} 镜：{', '.join(sorted(state)) or '（无）'}")
        if bad:
            print(f"账本有 {bad} 行无法解析")
        return 0

    done = len(expected) - len(gaps)
    print(f"审阅进度：{done}/{len(expected)}")
    print(f"{'镜头':<24}{'判定':<12}{'时间':<21}说明")
    for sid in expected:
        e = state.get(sid)
        if e is None:
            print(f"{sid:<24}{'—':<12}{'':<21}未审阅")
        else:
            verdict = e.get("verdict", "")
            if verdict == "pass" and any(g["shot"] == sid for g in gaps):
                verdict = "已失效"
            print(f"{sid:<24}{verdict:<12}"
                  f"{e.get('ts', ''):<21}{e.get('note', '')}")
    if gaps:
        print()
        print(f"缺口 {len(gaps)} 项：")
        for g in gaps:
            extra = f"（{g['note']}）" if g.get("note") else ""
            print(f"  {g['shot']}: {g['why']}{extra}")
    if bad:
        print(f"\n注意：账本有 {bad} 行无法解析，已跳过")
    return 0


def gate(project: Path, *, allow_empty=False):
    """按同一批任务对照审片和成片。只读，不独占写锁，也不沿用上次审核结果。"""
    project = Path(project)
    if state_io.commerce_project(project):
        if __package__:
            from . import commerce
        else:
            import commerce
        return commerce.review_gate(project)
    review_before = file_revision(ledger_path(project))
    tasks = task_ledger.snapshot(project)
    hashes = {}
    expected, _, gaps, bad = _analyze(project, tasks, verify_files=False, _cache=hashes)
    findings = []

    def fail(rule, message, fix):
        findings.append({"level": "FAIL", "rule": rule, "file": ledger_path(project).relative_to(project).as_posix(), "line": 0,
                         "msg": message, "fix": fix})

    if not expected and not allow_empty:
        fail("R01", "无法枚举应审阅的镜头，门禁不放行",
             "检查清单或视频段目录。确认确实无可审内容时才可使用 --allow-empty")
    for gap in gaps:
        # 审核者和私有备注仅留在 status 与原账本，不进入可转交的机检结果。
        fail("R02", f"{gap['shot']}：{gap['why']}", "实际审阅后使用 mark 登记，已追踪的镜头须带 --attempt N")
    if bad:
        fail("R03", f"账本有 {bad} 行损坏或冲突", "核对原始任务和审片记录后再验收")
    for folder in versions.units(project):
        try:
            for gap in _version_gaps(folder, tasks, gaps, hashes):
                fail("R05", f"{gap['shot']} · {gap['why']}", "核对当前版本清单、生成回执和审核记录")
        except (ValueError, OSError, RecursionError) as exc:
            fail("R05", f"{folder.name} · 版本无法核对，{exc}", "检查送审快照及文件位置")
    if not findings and tasks.latest:
        # 只核对一次最新产物。生成输入、文件摘要和清单继续由原检查器负责。
        result = generation_trace.verify(project, _snapshot=tasks, _cache=hashes)
        findings.extend(result["findings"])
    elif not findings and generation_trace.files_changed(hashes):
        fail("G09", "核对期间清单发生变化", "请等待文件稳定后重新核对")
    if (review_before != file_revision(ledger_path(project)) or tasks.changed()) and not any(
            f["rule"] == "G08" for f in findings):
        fail("R04", "验收期间任务或审片账本发生变化，本次结果已失效", "等待登记结束后重新验收")
    failures = sum(f["level"] == "FAIL" for f in findings)
    return {"ok": failures == 0, "expected": len(expected), "reviewed": max(0, len(expected) - len(gaps)),
            "bad_lines": bad, "findings": findings,
            "summary": {"total": len(findings), "fail": failures, "warn": len(findings) - failures}}


def cmd_gate(args):
    project = Path(args.project)
    if not project.is_dir():
        print(f"项目目录不存在：{project}", file=sys.stderr)
        return 2
    try:
        result = gate(project, allow_empty=args.allow_empty)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except OSError:
        print("任务或审片记录无法复核，请检查项目目录和文件权限", file=sys.stderr)
        return 4
    if getattr(args, "json", False):
        print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
    else:
        for finding in result["findings"]:
            print(f"[{finding['level']} {finding['rule']}] {finding['msg']}。{finding['fix']}")
        if not result["expected"] and result["ok"]:
            print("无法枚举应审阅的镜头，按 --allow-empty 放行")
        else:
            verdict = "通过" if result["ok"] else "未通过"
            print(f"视觉验收{verdict}：{result['reviewed']}/{result['expected']} 已审阅")
    return 0 if result["ok"] else 1


def selftest():
    import shutil
    import tempfile
    tmp = Path(tempfile.mkdtemp(prefix="rl_st_"))
    try:
        proj = tmp / "p"
        (proj / "第1集" / "视频段").mkdir(parents=True)
        for i in (1, 2, 3):
            (proj / "第1集" / "视频段" / f"段{i:02d}.mp4").write_bytes(b"x")

        from types import SimpleNamespace
        import io
        import contextlib

        def run(fn, **kw):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = fn(SimpleNamespace(project=str(proj), **kw))
            return rc, buf.getvalue()

        # 用例 1：无账本时 gate 必须拦住（3 镜全未审）
        rc, out = run(cmd_gate, allow_empty=False)
        assert rc == 1, f"空账本应 gate 失败，实得 {rc}"
        assert "3/3" in out or "未通过" in out, out
        print("用例1 PASS  空账本 gate 拦住")

        # 用例 2：登记一镜后仍拦住（还缺 2 镜）
        rc, _ = run(cmd_mark, shot="第1集/段01",
                    file="第1集/视频段/段01.mp4", verdict="pass",
                    note="动作连贯", reviewer="t")
        assert rc == 0
        rc, out = run(cmd_gate, allow_empty=False)
        assert rc == 1 and "2" in out, f"缺 2 镜应仍拦住，实得 {rc}"
        print("用例2 PASS  登记一镜后仍拦住")

        # 用例 3：fail 判定必须写 note（机检拦截）
        rc, _ = run(cmd_mark, shot="第1集/段02",
                    file="第1集/视频段/段02.mp4", verdict="fail",
                    note="", reviewer="t")
        assert rc == 2, f"fail 无 note 应 exit 2，实得 {rc}"
        print("用例3 PASS  fail 无 note 被拦")

        # 用例 4：fail 后该镜算缺口
        rc, _ = run(cmd_mark, shot="第1集/段02",
                    file="第1集/视频段/段02.mp4", verdict="fail",
                    note="第三秒手部穿模", reviewer="t")
        assert rc == 0
        _, _, gaps, _ = analyze(proj)
        assert any(g["shot"] == "第1集/段02" for g in gaps), gaps
        print("用例4 PASS  fail 计入缺口")

        # 用例 5：同一镜 fail 后 pass 覆盖，缺口消失
        rc, _ = run(cmd_mark, shot="第1集/段02",
                    file="第1集/视频段/段02.mp4", verdict="pass",
                    note="已重出，确认修复", reviewer="t")
        assert rc == 0
        _, _, gaps, _ = analyze(proj)
        assert not any(g["shot"] == "第1集/段02" for g in gaps), gaps
        print("用例5 PASS  复检 pass 覆盖 fail")

        # 用例 6：全部登记后 gate 放行
        rc, _ = run(cmd_mark, shot="第1集/段03",
                    file="第1集/视频段/段03.mp4", verdict="pass",
                    note="花型比例正确", reviewer="t")
        assert rc == 0
        rc, out = run(cmd_gate, allow_empty=False)
        assert rc == 0, f"全登记后应放行，实得 {rc}\n{out}"
        assert "通过" in out
        print("用例6 PASS  全登记后 gate 放行")

        # 用例 7：provisional 也算缺口（证据不足不放行）
        proj2 = tmp / "p2"
        (proj2 / "第1集" / "视频段").mkdir(parents=True)
        (proj2 / "第1集" / "视频段" / "段01.mp4").write_bytes(b"x")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cmd_mark(SimpleNamespace(project=str(proj2),
                                          shot="第1集/段01",
                                          file="第1集/视频段/段01.mp4",
                                          verdict="provisional",
                                          note="只看了一帧", reviewer="t"))
        assert rc == 0, f"provisional 登记应成功，实得 {rc}"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cmd_gate(SimpleNamespace(project=str(proj2), allow_empty=False))
        assert rc == 1, f"provisional 应拦住，实得 {rc}"
        assert "证据不足" in buf.getvalue(), \
            f"应说明证据不足，实得：{buf.getvalue()}"
        print("用例7 PASS  provisional 算缺口")

        # 用例 8：坏行不影响整本账
        with open(proj / LEDGER_NAME, "a", encoding="utf-8") as f:
            f.write("{坏行\n")
        events, bad = load_events(proj)
        assert bad == 1 and events, "坏行应被跳过且计数"
        _, _, gaps, bad2 = analyze(proj)
        assert bad2 == 1 and not gaps, "坏行不应影响状态判定"
        print("用例8 PASS  坏行跳过并计数，不影响判定")

        print("selftest PASS（8 项：空账拦/部分拦/fail必填/fail计缺口/复检覆盖/"
              "全登记放行/provisional拦/坏行容错）")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    if "--selftest" in sys.argv[1:]:
        selftest()
        return
    ap = argparse.ArgumentParser(description="视觉验收账本")
    sub = ap.add_subparsers(dest="cmd")

    p1 = sub.add_parser("mark", help="登记一次审阅")
    p1.add_argument("project")
    p1.add_argument("--shot", required=True, help="镜头标识，如 第1集/S001")
    p1.add_argument("--file", default="", help="看了哪个文件（相对项目目录）")
    p1.add_argument("--verdict", required=True, choices=VERDICTS)
    p1.add_argument("--note", default="")
    p1.add_argument("--reviewer", default="")
    p1.add_argument("--attempt", type=int, help="关联 task_ledger 的某次成功回执")
    p1.add_argument("--symptom", choices=SYMPTOMS, action="append", default=[], help="观察到的症状，可重复")
    p1.add_argument("--checked", choices=SYMPTOMS, action="append", default=[], help="实际检查过的症状，可重复")
    p1.add_argument("--line", choices=("general", "walk"), help="本次评测使用的提示词口径")
    p1.add_argument("--usable-seconds", type=float, help="实看通过且最终可用的时长，单位秒")

    p2 = sub.add_parser("status", help="查看审阅进度")
    p2.add_argument("project")

    p3 = sub.add_parser("gate", help="定稿门禁")
    p3.add_argument("project")
    p3.add_argument("--json", action="store_true", help="输出机检结论和逐镜缺口，不输出审片备注")
    p3.add_argument("--allow-empty", action="store_true",
                    help="无法枚举镜头时放行（确认确实无可审内容）")

    sub.add_parser("selftest", help="自检")
    args = ap.parse_args()
    if args.cmd == "selftest":
        sys.exit(selftest())
    if args.cmd == "mark":
        sys.exit(cmd_mark(args))
    elif args.cmd == "status":
        sys.exit(cmd_status(args))
    elif args.cmd == "gate":
        sys.exit(cmd_gate(args))
    else:
        ap.print_help()
        sys.exit(2)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
