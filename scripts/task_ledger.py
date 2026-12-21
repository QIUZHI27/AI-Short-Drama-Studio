# -*- coding: utf-8 -*-
"""生成任务台账与成本记账（ai-short-drama-studio 技能）。

用途：把 SKILL.md 的「估算 → 确认 → 记账」三步里的记账变成可查的文件。
跨会话后仍能对账：这批花了多少、失败重抽浪费多少、哪些镜还没回执。

数据文件：<项目>/_tasks.jsonl，一行一个事件，追加写不覆盖（事件溯源，不是状态快照）。

用法：
  python scripts/task_ledger.py submit <项目> --unit 第1集 --shot 组01 --prompt-sha a1b2c3d4e5f6 --model seedance-2.5 [--est-credits 130] [--force]
  python scripts/task_ledger.py submit <项目> --unit 第1集 --shot 组01 --input-spec 生成参数.json [--job-id job-01]
  python scripts/task_ledger.py result <项目> --unit 第1集 --shot 组01 --status success --actual-credits 130 [--artifact 第1集/分镜/视频段/段01.mp4] [--note "重抽第2次"]
  python scripts/task_ledger.py cancel <项目> --unit 第1集 --shot 组01 [--note 内容审核]
  python scripts/task_ledger.py recover <项目> [--unit 第1集] [--json]    # 只读：列已提交未回执
  python scripts/task_ledger.py report <项目> [--json]
  python scripts/task_ledger.py selftest

口径：
  - 已花（spent）只统计 status=success 的 actual_credits。
  - 浪费（wasted）统计 status=failed 的 actual_credits——失败那次也算钱，这正是要暴露的。
  - 取消实耗（cancelled_credits）单列。取消时已扣费请用 result --status cancelled
    --actual-credits 实耗积分，未扣费可直接用 cancel。三项之和为 total_credits。
  - pending＝有 submit 无 result/cancel；attempts＝同一 (unit, shot) 的 submit 次数。
  - submit 遇到已有 pending 的同镜直接拒绝，除非 --force（防重复提交重复计费）。
  - --input-spec 捕捉输入快照。此类任务回执必须带 --attempt N，成功还须带 --artifact。
    旧任务仍可省略 --attempt。输入规格和产物路径均相对项目根目录。
  - recover 纯只读，不写盘、不触发任何生成——这是「只查不重生成」的落地。
"""
import argparse
import json
import math
import re
import shutil
import sys
import tempfile
from datetime import datetime
from functools import wraps
from pathlib import Path

if __package__:
    from . import generation_trace, repair_catalog
    from .manifest import prompt_hash
    from .state_io import append_jsonl, commerce_project, read_jsonl, write_lock
else:
    import generation_trace
    import repair_catalog
    from manifest import prompt_hash
    from state_io import append_jsonl, commerce_project, read_jsonl, write_lock

LEDGER_NAME = "_tasks.jsonl"
STATUSES = ("success", "failed", "cancelled")
COST_FIELDS = ("spent", "wasted", "cancelled_credits")
JOB_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}")
SHA256 = re.compile(r"[0-9a-f]{64}")


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ledger_path(root: Path) -> Path:
    return root / LEDGER_NAME


def valid_credits(value):
    try:
        return not isinstance(value, bool) and math.isfinite(float(value)) and float(value) >= 0
    except (TypeError, ValueError, OverflowError):
        return False


def _unambiguous(unit, shot):
    """审阅记录使用 集号/镜号 关联，两个字段内不能再含分隔符。"""
    return not any(c in unit or c in shot for c in "/\\")


def _valid_binding(ev):
    """仅复核事件自身，不依赖当前磁盘上的规格、参考图或视频。跨行关联由 _replay 复核。"""
    if "strategy" in ev and (ev.get("event") != "submit" or "trace" not in ev
                             or not isinstance(ev["strategy"], str)
                             or ev["strategy"] not in repair_catalog.STRATEGIES):
        return False
    if ev.get("event") == "submit":
        if "input_sha256" in ev or "artifact_sha256" in ev:
            return False
        if "job_id" in ev:
            if not isinstance(ev["job_id"], str) or not JOB_ID.fullmatch(ev["job_id"]):
                return False
            generation_trace.check_text(ev["job_id"])
        if "trace" not in ev:
            return True
        trace = ev["trace"]
        if "attempt" not in ev or not isinstance(trace, dict) or not _unambiguous(ev["unit"], ev["shot"]):
            return False
        generation_trace.validate(trace)
        return (generation_trace.matches_shot(trace, ev["unit"], ev["shot"])
                and ev.get("model") == trace["model"] and ev.get("prompt_sha256") == prompt_hash(trace["prompt"]))

    if "trace" in ev or "job_id" in ev:
        return False
    if "input_sha256" not in ev:
        return "artifact_sha256" not in ev
    if ("attempt" not in ev or not isinstance(ev["input_sha256"], str)
            or not SHA256.fullmatch(ev["input_sha256"])):
        return False
    if ev["event"] == "result" and "actual_credits" not in ev:
        return False
    if "artifact" not in ev:
        return "artifact_sha256" not in ev and ev.get("status") != "success"
    digest = ev.get("artifact_sha256")
    return (ev["event"] == "result" and isinstance(digest, str) and bool(SHA256.fullmatch(digest))
            and generation_trace.relative_path(ev["artifact"]) == ev["artifact"])


def _valid_event(ev):
    if ev.get("event") not in ("submit", "result", "cancel"):
        return False
    if not all(isinstance(ev.get(k), str) and ev[k].strip() for k in ("unit", "shot")):
        return False
    if "attempt" in ev and (type(ev["attempt"]) is not int or ev["attempt"] < 1):
        return False
    if any(ev.get(k) is not None and not isinstance(ev[k], str)
           for k in ("prompt_sha256", "model", "artifact")):
        return False
    try:
        if not _valid_binding(ev):
            return False
    except (ValueError, RecursionError):
        return False
    if ev.get("event") == "result":
        return ev.get("status") in STATUSES and valid_credits(ev.get("actual_credits", 0))
    if ev.get("event") == "submit":
        return ev.get("est_credits") is None or valid_credits(ev["est_credits"])
    return ev.get("event") == "cancel" and (
        ev.get("actual_credits") is None or valid_credits(ev["actual_credits"]))


def load_events(root: Path, consume=list):
    return read_jsonl(ledger_path(root), _valid_event, consume)


def _transaction(command):
    """查重、判断当前状态与追加须共用一把锁，读命令不创建锁文件。"""
    @wraps(command)
    def run(args):
        root = Path(args.root)
        if not root.is_dir():
            print(f"项目目录不存在：{root}", file=sys.stderr)
            return 2
        if not args.unit.strip() or not args.shot.strip():
            print("集号和镜号不能为空", file=sys.stderr)
            return 2
        for name in ("est_credits", "actual_credits"):
            value = getattr(args, name, None)
            if value is not None and not valid_credits(value):
                print("积分必须是非负有限数", file=sys.stderr)
                return 2
        try:
            for key in ("unit", "shot", "note", "artifact", "prompt_sha", "model", "job_id", "input_spec"):
                if value := getattr(args, key, None):
                    generation_trace.check_text(value)
            with write_lock(ledger_path(root)):
                state, bad, tracked = _read_state(root)
                if bad:
                    if tracked or any(getattr(args, k, None) is not None for k in ("input_spec", "job_id")):
                        print(f"台账含 {bad} 行损坏或冲突，无法确认提交序号，先核对原始记录", file=sys.stderr)
                        return 3
                    print(f"注意：台账有 {bad} 行格式异常或状态冲突，已跳过", file=sys.stderr)
                return command(args, root, state)
        except (ValueError, RecursionError):
            print("登记失败，请核对任务字段、输入规格及项目相对路径，勿写入凭据", file=sys.stderr)
            return 2
        except OSError:
            print("台账或生成文件读写失败，请核对文件、权限及已有记录", file=sys.stderr)
            return 4
    return run


def _read_state(root, rows=None):
    """校验前识别跟踪字段，避免损坏的提交被跳过后误按旧台账继续记账。"""
    tracked = False

    def valid(ev):
        nonlocal tracked
        tracked = (tracked or "trace" in ev or "input_sha256" in ev or "artifact_sha256" in ev
                   or "job_id" in ev or "strategy" in ev)
        return _valid_event(ev)

    (state, conflicts), bad = read_jsonl(ledger_path(root), valid, lambda events: _replay(events, rows))
    return state, bad + conflicts, tracked


def load_state(root: Path):
    """非法格式和冲突事件均计入 bad_lines，保留原始 JSONL 供人工核对。"""
    state, bad, _ = _read_state(root)
    return state, bad


def history(root: Path):
    """按提交顺序返回所有有效尝试及异常数。仅供内部核对，trace 含提示词正文。"""
    rows = []
    _, bad, _ = _read_state(root, rows)
    return rows, bad


def fold_state(events):
    return _replay(ev for ev in events if isinstance(ev, dict) and _valid_event(ev))[0]


def _replay(events, rows=None):
    """仅当前 pending 接受一次终态。汇总路径不保留原始快照或逐次尝试。"""
    state = {}
    active = {}
    conflicts = 0
    for ev in events:
        key = (ev["unit"], ev["shot"])
        s = state.get(key)
        kind = ev["event"]
        if kind == "submit":
            previous = s["attempts"] if s else 0
            attempt = ev.get("attempt", previous + 1)
            if (attempt <= previous or (s and s["input_sha256"] and "trace" not in ev)
                    or ("strategy" in ev and (attempt != previous + 1 or not s
                                              or not s["input_sha256"] or s["status"] != "success"))):
                conflicts += 1
                continue
            if s is None:
                s = state[key] = {"unit": key[0], "shot": key[1], "est": 0.0,
                                  **dict.fromkeys(COST_FIELDS, 0.0)}
            trace = ev.get("trace")
            s.update(attempts=attempt, status="pending", error="", artifact="",
                     prompt_sha256=ev.get("prompt_sha256") or "", job_id=ev.get("job_id", ""),
                     input_sha256=trace["sha256"] if trace else "")
            s["est"] += float(ev.get("est_credits") or 0)
            if rows is not None:
                if key in active:
                    active[key]["status"] = "superseded"
                active[key] = {"unit": key[0], "shot": key[1], "attempt": attempt, "status": "pending",
                               "trace": trace, "model": ev.get("model") or "", "job_id": s["job_id"],
                               "prompt_sha256": s["prompt_sha256"], "actual_credits": 0.0,
                               "artifact": "", "artifact_sha256": ""}
                if s["job_id"] and "est_credits" in ev:
                    active[key]["est_credits"] = ev["est_credits"]
                if "strategy" in ev:
                    active[key]["strategy"] = ev["strategy"]
                rows.append(active[key])
        elif (s is None or s["status"] != "pending"
              or ev.get("attempt", s["attempts"]) != s["attempts"]
              or ev.get("input_sha256", "") != s["input_sha256"]):
            conflicts += 1
            continue
        elif kind in ("result", "cancel"):
            st = "cancelled" if kind == "cancel" else ev["status"]
            credits = float(ev.get("actual_credits") or 0)
            s["status"] = st
            if rows is not None:
                active.pop(key).update(status=st, actual_credits=credits, artifact=ev.get("artifact") or "",
                                       artifact_sha256=ev.get("artifact_sha256", ""))
            if st == "success":
                s["spent"] += credits
                if ev.get("artifact"):
                    s["artifact"] = ev["artifact"]
            elif st == "failed":
                s["wasted"] += credits
                s["error"] = ev.get("note") or "失败（未记原因）"
            elif st == "cancelled":
                s["cancelled_credits"] += credits
                s["error"] = ev.get("note") or "取消"
        s["last"] = ev.get("ts", "")
    return state, conflicts


def check_duplicate(state, unit: str, shot: str):
    """返回该镜是否已有 pending。"""
    s = state.get((unit, shot))
    return bool(s and s["status"] == "pending")


def _add_totals(cost):
    """分集和全局共用同一消耗口径。"""
    total = sum(cost[key] for key in COST_FIELDS)
    cost["total_credits"] = total
    cost["waste_share"] = round(cost["wasted"] / total, 4) if total else 0.0


def summarize(state, bad_lines=0):
    by_unit, pending = {}, []
    for r in state.values():
        if r["unit"] not in by_unit:
            by_unit[r["unit"]] = {"shots": 0, "retried": 0, **dict.fromkeys(COST_FIELDS, 0.0)}
        u = by_unit[r["unit"]]
        for key in COST_FIELDS:
            u[key] += r.get(key, 0.0)
        u["shots"] += 1
        u["retried"] += int(r["attempts"] > 1)
        if r["status"] == "pending":
            pending.append(f"{r['unit']}/{r['shot']}")
    over = []
    for name, u in by_unit.items():
        _add_totals(u)
        u["retry_ratio"] = round(u["retried"] / u["shots"], 4)
        if u["retried"] * 10 > u["shots"]:
            over.append(name)
    costs = {key: sum(u[key] for u in by_unit.values()) for key in COST_FIELDS}
    _add_totals(costs)
    return {
        **costs,
        # 保留旧接口的失败/成功比值。展示失败积分占总消耗的比例时用 waste_share。
        "waste_ratio": round(costs["wasted"] / costs["spent"], 3) if costs["spent"] else 0.0,
        "over_budget_units": over,
        "pending": len(pending), "pending_shots": pending,
        "units": len(by_unit), "shots": len(state),
        "by_unit": by_unit, "bad_lines": bad_lines,
    }


def format_cost(summary):
    """保留小数积分，避免把不足半分的实耗显示为零。"""
    return (f"合计 {summary['total_credits']:.12g} 分 · 成功 {summary['spent']:.12g} 分 · "
            f"失败重抽 {summary['wasted']:.12g} 分（占 {summary['waste_share']*100:.1f}%） · "
            f"取消实耗 {summary['cancelled_credits']:.12g} 分")


def budget_warning(summary):
    over = summary["over_budget_units"]
    if not over:
        return ""
    return "警告：" + "、".join(over) + " 重提镜头比例超过 10% 重生预算，先查素材与提示词"


@_transaction
def cmd_submit(args, root, state):
    expected = getattr(args, "expect_input_sha", None)
    if expected is not None and (not getattr(args, "input_spec", None) or not SHA256.fullmatch(expected)):
        print("--expect-input-sha 须与 --input-spec 一起使用，传预检返回的完整 SHA-256", file=sys.stderr)
        return 2
    previous = state.get((args.unit, args.shot), {})
    spec = getattr(args, "input_spec", None)
    strategy = getattr(args, "strategy", None)
    if strategy is not None:
        if isinstance(strategy, list) and len(strategy) == 1:
            strategy = strategy[0]
        if spec is None or not isinstance(strategy, str) or strategy not in repair_catalog.STRATEGIES:
            print("--strategy 需要 --input-spec 和 prompt_eval.py catalog 中的一项编号", file=sys.stderr)
            return 2
        if not previous.get("input_sha256") or previous["status"] != "success":
            print("登记修订策略前，同镜上一次尝试须有输入快照和成功回执", file=sys.stderr)
            return 3
    if previous.get("input_sha256") and spec is None:
        print("该镜已有输入快照，重提时请继续提供 --input-spec", file=sys.stderr)
        return 3
    if check_duplicate(state, args.unit, args.shot) and not args.force:
        print(f"已有运行中任务：{args.unit}/{args.shot}——先 result 或 cancel 再提交；"
              f"确需重提加 --force（注意可能重复计费）")
        return 3
    attempt = previous.get("attempts", 0) + 1
    ev = {"ts": now(), "event": "submit", "unit": args.unit, "shot": args.shot, "attempt": attempt,
          "prompt_sha256": args.prompt_sha, "model": args.model}
    if strategy is not None:
        ev["strategy"] = strategy
    job_id = getattr(args, "job_id", None)
    if job_id is not None:
        if not JOB_ID.fullmatch(job_id):
            print("--job-id 须为 1 至 64 位英文或数字开头的短编号，可含 . _ -", file=sys.stderr)
            return 2
        ev["job_id"] = job_id
    if spec is not None:
        if not _unambiguous(args.unit, args.shot):
            print("使用 --input-spec 时，集号和镜号内不能包含 / 或反斜杠", file=sys.stderr)
            return 2
        trace = generation_trace.capture(root, spec)
        if not generation_trace.matches_shot(trace, args.unit, args.shot):
            print("编译时绑定的连续性集号或镜号与本次提交不符，未登记", file=sys.stderr)
            return 3
        if expected is not None and trace["sha256"] != expected:
            print("本次输入与预检快照不一致，未登记。请复核实际送出的版本，勿自动重提", file=sys.stderr)
            return 3
        digest = prompt_hash(trace["prompt"])
        if (args.model and args.model != trace["model"]) or (args.prompt_sha and args.prompt_sha != digest):
            print("--model 或 --prompt-sha 与实际输入规格冲突，请核对版本", file=sys.stderr)
            return 2
        ev.update(trace=trace, model=trace["model"], prompt_sha256=digest)
    if args.est_credits is not None:
        ev["est_credits"] = args.est_credits
    if commerce_project(root):
        if __package__:
            from .commerce import guard_submit
        else:
            from commerce import guard_submit
        try:
            ev["est_credits"] = guard_submit(root, args, ev.get("trace", {}).get("sha256"))
        except ValueError as exc:
            print(f"带货任务未登记：{exc}", file=sys.stderr)
            return 3
    if args.note:
        ev["note"] = args.note
    append_jsonl(ledger_path(root), ev)
    est = f"，预估 {args.est_credits} 分" if args.est_credits is not None else ""
    print(f"已提交 {args.unit}/{args.shot}（{ev['model']}{est}），回执参数 --attempt {attempt}")
    return 0


def _require_pending(state, args):
    if (args.unit, args.shot) not in state:
        print(f"未见 submit 记录：{args.unit}/{args.shot}（先 submit 再登记结果）")
        return 2
    attempt = getattr(args, "attempt", None)
    current = state[(args.unit, args.shot)]["attempts"]
    if attempt is not None and attempt != current:
        print(f"回执对应第 {attempt} 次提交，当前为第 {current} 次，拒绝登记")
        return 3
    if not check_duplicate(state, args.unit, args.shot):
        print(f"任务已结束，拒绝重复登记：{args.unit}/{args.shot}")
        return 3
    if state[(args.unit, args.shot)]["input_sha256"] and attempt is None:
        print("已记录输入快照，请传入本次提交返回的 --attempt N", file=sys.stderr)
        return 2
    return 0


@_transaction
def cmd_result(args, root, state):
    if args.status not in STATUSES:
        print(f"--status 只能是 {'/'.join(STATUSES)}")
        return 2
    if error := _require_pending(state, args):
        return error
    s = state[(args.unit, args.shot)]
    ev = {"ts": now(), "event": "result", "unit": args.unit, "shot": args.shot,
          "attempt": s["attempts"], "status": args.status, "actual_credits": args.actual_credits}
    if args.artifact:
        ev["artifact"] = args.artifact
    if s["input_sha256"]:
        ev["input_sha256"] = s["input_sha256"]
        if args.status == "success" and not args.artifact:
            print("已记录输入快照，成功回执须用 --artifact 指定项目相对路径", file=sys.stderr)
            return 2
        if args.artifact:
            ev["artifact"] = generation_trace.relative_path(args.artifact)
            ev["artifact_sha256"] = generation_trace.hash_file(root, ev["artifact"])
    if args.note:
        ev["note"] = args.note
    append_jsonl(ledger_path(root), ev)
    tag = {"success": "成功", "failed": "失败", "cancelled": "取消"}[args.status]
    print(f"已登记 {args.unit}/{args.shot}：{tag}，实耗 {args.actual_credits} 分")
    if s["attempts"] > 1:
        wasted = s["wasted"] + (args.actual_credits if args.status == "failed" else 0)
        cancelled = s["cancelled_credits"] + (args.actual_credits if args.status == "cancelled" else 0)
        print(f"该镜已重抽 {s['attempts'] - 1} 次，累计失败消耗 {wasted:.12g} 分，取消实耗 {cancelled:.12g} 分")
    return 0


@_transaction
def cmd_cancel(args, root, state):
    if error := _require_pending(state, args):
        return error
    s = state[(args.unit, args.shot)]
    ev = {"ts": now(), "event": "cancel", "unit": args.unit, "shot": args.shot, "attempt": s["attempts"]}
    if s["input_sha256"]:
        ev["input_sha256"] = s["input_sha256"]
    if args.note:
        ev["note"] = args.note
    append_jsonl(ledger_path(root), ev)
    print(f"已取消 {args.unit}/{args.shot}" + (f"（{args.note}）" if args.note else ""))
    return 0


def cmd_recover(args):
    """只读：列出已提交未回执的镜。绝不写盘、不生成。"""
    root = Path(args.root)
    if not root.is_dir():
        print(f"项目目录不存在：{root}", file=sys.stderr)
        return 2
    state, bad = load_state(root)
    pending = [r for r in state.values() if r["status"] == "pending"]
    if args.unit:
        pending = [r for r in pending if r["unit"] == args.unit]
    if getattr(args, "json", False):
        print(json.dumps({"pending": len(pending), "bad_lines": bad,
                          "pending_shots": [f"{r['unit']}/{r['shot']}" for r in pending],
                          "tasks": pending}, ensure_ascii=False, indent=2))
        return 0
    if bad:
        print(f"注意：台账有 {bad} 行格式异常或状态冲突，已跳过")
    if not ledger_path(root).is_file():
        print(f"无台账：{ledger_path(root)}（本项目还没记过账）")
        return 0
    if not pending:
        print("无待回执任务")
        return 0
    print(f"待回执 {len(pending)} 镜（只读查询，未触发任何生成）：")
    for r in pending:
        print(f"  {r['unit']}/{r['shot']}  提交于 {r['last']}  "
              f"提交次数 {r['attempts']}  提示词 {r['prompt_sha256'] or '-'}")
    print("\n下一步：到生成平台核对实际结果，再按 result 或 cancel 登记；不要盲目重提")
    return 0


def cmd_report(args):
    root = Path(args.root)
    if not root.is_dir():
        print(f"项目目录不存在：{root}", file=sys.stderr)
        return 2
    state, bad = load_state(root)
    res = summarize(state, bad)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if not state:
        if bad:
            print(f"台账无有效记录，{bad} 行格式异常或状态冲突")
        else:
            print(f"台账为空：{ledger_path(root)}")
        return 0
    print(f"镜头 {res['shots']} 个 · {format_cost(res)} · 待回执 {res['pending']} 镜")
    if res["pending_shots"]:
        print("待回执：" + "、".join(res["pending_shots"][:10]))
    if len(res["by_unit"]) > 1:
        print("\n分集：")
        for u, v in sorted(res["by_unit"].items()):
            print(f"  {u} · {format_cost(v)} · {v['shots']} 镜")
    if warning := budget_warning(res):
        print(warning)
    if bad:
        print(f"\n注意：台账有 {bad} 行格式异常或状态冲突，已跳过")
    return 0


def selftest():
    tmp = Path(tempfile.mkdtemp(prefix="tl_st_"))
    try:
        root = tmp / "项目"
        root.mkdir()

        # 1 基本记账
        assert cmd_submit(argparse.Namespace(root=str(root), unit="第1集", shot="组01",
                                            prompt_sha="aaa111bbb222",
                                            model="seedance-2.5", est_credits=130,
                                            note=None, force=False)) == 0
        assert cmd_result(argparse.Namespace(root=str(root), unit="第1集", shot="组01",
                                            status="success", actual_credits=130,
                                            artifact="第1集/分镜/视频段/段01.mp4",
                                            note=None)) == 0
        r = summarize(fold_state(load_events(root)[0]))
        assert r["spent"] == 130 and r["wasted"] == 0 and r["pending"] == 0, r

        # 2 失败重抽：wasted 记失败那次，spent 只算成功
        cmd_submit(argparse.Namespace(root=str(root), unit="第1集", shot="组02",
                                     prompt_sha="ccc", model="m", est_credits=130,
                                     note=None, force=False))
        cmd_result(argparse.Namespace(root=str(root), unit="第1集", shot="组02",
                                     status="failed", actual_credits=130,
                                     artifact=None, note="内容审核"))
        cmd_submit(argparse.Namespace(root=str(root), unit="第1集", shot="组02",
                                     prompt_sha="ccc", model="m", est_credits=130,
                                     note=None, force=False))
        cmd_result(argparse.Namespace(root=str(root), unit="第1集", shot="组02",
                                     status="success", actual_credits=130,
                                     artifact="段02.mp4", note=None))
        state = fold_state(load_events(root)[0])
        s2 = state[("第1集", "组02")]
        assert s2["attempts"] == 2, s2
        assert s2["spent"] == 130 and s2["wasted"] == 130, s2
        r = summarize(state)
        assert r["spent"] == 260 and r["wasted"] == 130, r
        # 不变量：spent == 所有 success 的 actual 之和
        events = load_events(root)[0]
        assert r["spent"] == sum(float(e.get("actual_credits") or 0) for e in events
                                 if e.get("event") == "result"
                                 and e.get("status") == "success"), "spent 口径错误"

        # 3 重复提交拦截
        cmd_submit(argparse.Namespace(root=str(root), unit="第1集", shot="组03",
                                     prompt_sha="ddd", model="m", est_credits=None,
                                     note=None, force=False))
        rc = cmd_submit(argparse.Namespace(root=str(root), unit="第1集", shot="组03",
                                          prompt_sha="ddd", model="m", est_credits=None,
                                          note=None, force=False))
        assert rc == 3, f"重复提交应返回 3，实际 {rc}"
        assert cmd_submit(argparse.Namespace(root=str(root), unit="第1集", shot="组03",
                                            prompt_sha="ddd", model="m", est_credits=None,
                                            note=None, force=True)) == 0, "--force 应放行"

        # 4 只读恢复：pending 被列出，且文件未被修改
        before = ledger_path(root).stat().st_mtime_ns
        size_before = ledger_path(root).stat().st_size
        import contextlib, io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            assert cmd_recover(argparse.Namespace(root=str(root), unit="")) == 0
        assert "组03" in buf.getvalue(), buf.getvalue()
        assert ledger_path(root).stat().st_mtime_ns == before, "recover 不应写盘"
        assert ledger_path(root).stat().st_size == size_before, "recover 不应追加事件"

        # 5 坏行容错
        with ledger_path(root).open("a", encoding="utf-8", newline="\n") as f:
            f.write("这不是 JSON\n")
        events, bad = load_events(root)
        assert bad == 1, f"应识别 1 行坏数据，实际 {bad}"
        r = summarize(fold_state(events), bad)
        assert r["bad_lines"] == 1 and r["spent"] == 260, r

        # 6 老项目兼容：无台账
        empty = tmp / "空项目"
        empty.mkdir()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            assert cmd_report(argparse.Namespace(root=str(empty), json=False)) == 0
        assert not ledger_path(empty).exists(), "report 不应创建台账"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            assert cmd_recover(argparse.Namespace(root=str(empty), unit="")) == 0
        assert "无台账" in buf.getvalue(), buf.getvalue()

        # 7 浪费超预算告警
        big = tmp / "浪费项目"
        big.mkdir()
        cmd_submit(argparse.Namespace(root=str(big), unit="第1集", shot="组01",
                                     prompt_sha="x", model="m", est_credits=100,
                                     note=None, force=False))
        cmd_result(argparse.Namespace(root=str(big), unit="第1集", shot="组01",
                                     status="failed", actual_credits=100,
                                     artifact=None, note="崩"))
        cmd_submit(argparse.Namespace(root=str(big), unit="第1集", shot="组01",
                                     prompt_sha="x", model="m", est_credits=100,
                                     note=None, force=False))
        cmd_result(argparse.Namespace(root=str(big), unit="第1集", shot="组01",
                                     status="success", actual_credits=100,
                                     artifact=None, note=None))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cmd_report(argparse.Namespace(root=str(big), json=False))
        assert "超过 10% 重生预算" in buf.getvalue(), buf.getvalue()

        print("selftest PASS（7 项：基本记账/失败重抽/重复拦截/只读恢复/坏行容错/"
              "老项目兼容/浪费告警）")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    if "--selftest" in sys.argv[1:]:
        selftest()
        return
    ap = argparse.ArgumentParser(description="生成任务台账与成本记账")
    sub = ap.add_subparsers(dest="cmd")

    p1 = sub.add_parser("submit", help="登记提交（预估积分可选）")
    p1.add_argument("root"); p1.add_argument("--unit", required=True)
    p1.add_argument("--shot", required=True)
    p1.add_argument("--prompt-sha", default="", help="提示词 sha256 前12位，与 manifest 同算法")
    p1.add_argument("--model", default="")
    p1.add_argument("--input-spec", help="项目相对路径，捕捉本次实际使用的生成参数和提示词")
    p1.add_argument("--strategy", action="append", help="本次重提交采用的单个改词策略编号，如 F19.contact")
    p1.add_argument("--expect-input-sha", help="核对 generation_trace.py preview 返回的完整输入指纹")
    p1.add_argument("--job-id", help="平台任务短编号，限 ASCII 字母、数字、点、下划线或短横线")
    p1.add_argument("--est-credits", type=float, help="预估积分（estimate_cost.py 产出）")
    p1.add_argument("--note", default="")
    p1.add_argument("--force", action="store_true", help="已有 pending 时强制重提")

    p2 = sub.add_parser("result", help="登记结果")
    p2.add_argument("root"); p2.add_argument("--unit", required=True)
    p2.add_argument("--shot", required=True)
    p2.add_argument("--status", required=True, choices=STATUSES)
    p2.add_argument("--actual-credits", type=float, required=True)
    p2.add_argument("--artifact", default="")
    p2.add_argument("--note", default="")

    p3 = sub.add_parser("cancel", help="登记取消")
    p3.add_argument("root"); p3.add_argument("--unit", required=True)
    p3.add_argument("--shot", required=True); p3.add_argument("--note", default="")

    for parser in (p2, p3):
        parser.add_argument("--attempt", type=int, help="指定 submit 返回的提交次数，拒绝迟到回执")

    p4 = sub.add_parser("recover", help="只读：列已提交未回执")
    p4.add_argument("--json", action="store_true")
    p4.add_argument("root"); p4.add_argument("--unit", default="")

    p5 = sub.add_parser("report", help="汇总")
    p5.add_argument("root"); p5.add_argument("--json", action="store_true")

    sub.add_parser("selftest", help="自检")

    args = ap.parse_args()
    if args.cmd == "selftest":
        sys.exit(selftest())
    handler = {"submit": cmd_submit, "result": cmd_result, "cancel": cmd_cancel,
               "recover": cmd_recover, "report": cmd_report}
    if args.cmd in handler:
        try:
            sys.exit(handler[args.cmd](args))
        except (ValueError, OSError):
            print("读取台账失败，请核对项目文件及访问权限", file=sys.stderr)
            sys.exit(4)
    else:
        ap.print_help()
        sys.exit(2)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
