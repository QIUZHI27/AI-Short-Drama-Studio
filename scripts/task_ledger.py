# -*- coding: utf-8 -*-
"""生成任务台账与成本记账（ai-short-drama-studio 技能）。

用途：把 SKILL.md 的「估算 → 确认 → 记账」三步里的记账变成可查的文件。
跨会话后仍能对账：这批花了多少、失败重抽浪费多少、哪些镜还没回执。

数据文件：短视频 02_项目/_tasks.jsonl，短剧 02_项目文档/_tasks.jsonl，兼容根目录旧账本。一行一个事件，追加写不覆盖。

用法：
  python scripts/task_ledger.py submit <项目> --unit 第1集 --shot 组01 --prompt-sha a1b2c3d4e5f6 --model seedance-2.5 [--est-credits 130] [--force]
  python scripts/task_ledger.py submit <项目> --unit 第1集 --shot 组01 --input-spec 生成参数.json [--job-id job-01]
  python scripts/task_ledger.py result <项目> --unit 第1集 --shot 组01 --status success --actual-credits 130 [--artifact 第1集/分镜/视频段/段01.mp4] [--note "重抽第2次"]
  python scripts/task_ledger.py cancel <项目> --unit 第1集 --shot 组01 [--note 内容审核]
  python scripts/task_ledger.py settle <项目> --unit 第1集 --shot 组01 --attempt 1 --status failed --actual-credits 3
  python scripts/task_ledger.py recover <项目> [--unit 第1集] [--json]    # 只读：列已提交未回执
  python scripts/task_ledger.py report <项目> [--json]
  python scripts/task_ledger.py selftest

口径：
  - 已花（spent）只统计 status=success 的 actual_credits。
  - 浪费（wasted）统计 status=failed 的 actual_credits——失败那次也算钱，这正是要暴露的。
  - 取消实耗（cancelled_credits）单列。取消时已扣费请用 result --status cancelled
    --actual-credits 实耗积分，未扣费可直接用 cancel。三项之和为 total_credits。
  - pending 只指当前尝试。被强制重提替换的在途任务单列，查明实耗后 settle 核销，不改变选片。
  - submit 遇到已有 pending 的同镜直接拒绝，除非 --force（防重复提交重复计费）。
  - 每次登记可用独立的 --request-id 和 --json。原请求重放只返回原序号，不重复写账。
    请求号在同一作品内唯一，与平台的 --job-id 分开。它不能保证远端生成只执行一次。
  - --input-spec 捕捉输入快照。此类任务回执必须带 --attempt N，成功还须带 --artifact。
    无输入快照、请求号和在途替换记录的旧任务可省略 --attempt。输入规格和产物路径均相对项目根目录。
  - recover 纯只读，不写盘、不触发任何生成——这是「只查不重生成」的落地。
"""
import argparse
import json
import math
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from functools import wraps
from pathlib import Path

if __package__:
    from . import generation_trace, repair_catalog
    from .manifest import prompt_hash
    from .state_io import (
        append_jsonl,
        project_path,
        commerce_project,
        file_revision,
        read_jsonl,
        write_lock,
    )
else:
    import generation_trace
    import repair_catalog
    from manifest import prompt_hash
    from state_io import (
        append_jsonl,
        project_path,
        commerce_project,
        file_revision,
        read_jsonl,
        write_lock,
    )

LEDGER_NAME = "_tasks.jsonl"
STATUSES = ("success", "failed", "cancelled")
COST_BY_STATUS = {"success": "spent", "failed": "wasted", "cancelled": "cancelled_credits"}
COST_FIELDS = tuple(COST_BY_STATUS.values())
JOB_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}")
SHA256 = re.compile(r"[0-9a-f]{64}")


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ledger_path(root: Path) -> Path:
    return project_path(root, LEDGER_NAME)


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
    if "request_id" in ev:
        request = ev["request_id"]
        if "attempt" not in ev or not isinstance(request, str) or not JOB_ID.fullmatch(request):
            return False
        generation_trace.check_text(request)
    if "draft_sha256" in ev and (ev["event"] != "submit" or "trace" not in ev
                                 or not isinstance(ev["draft_sha256"], str)
                                 or not SHA256.fullmatch(ev["draft_sha256"])):
        return False
    if "from_quote" in ev and (ev["from_quote"] is not True or ev["event"] != "submit"
                               or "request_id" not in ev or ev.get("est_credits") is None
                               or "trace" not in ev or "job_id" not in ev):
        return False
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
    if ev["event"] == "settle":
        return ("attempt" in ev and not {"artifact", "artifact_sha256", "est_credits"}.intersection(ev)
                and ("input_sha256" not in ev or (isinstance(ev["input_sha256"], str)
                                                 and bool(SHA256.fullmatch(ev["input_sha256"])))))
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
    if ev.get("event") not in ("submit", "result", "cancel", "settle"):
        return False
    if not all(isinstance(ev.get(k), str) and ev[k].strip() for k in ("unit", "shot")):
        return False
    if "attempt" in ev and (type(ev["attempt"]) is not int or ev["attempt"] < 1):
        return False
    if any(ev.get(k) is not None and not isinstance(ev[k], str)
           for k in ("prompt_sha256", "model", "artifact", "ts", "note")):
        return False
    try:
        if not _valid_binding(ev):
            return False
    except (ValueError, RecursionError):
        return False
    if ev["event"] == "settle":
        return ev.get("status") in STATUSES and valid_credits(ev.get("actual_credits"))
    if ev.get("event") == "result":
        return ev.get("status") in STATUSES and valid_credits(ev.get("actual_credits", 0))
    if ev.get("event") == "submit":
        return ev.get("est_credits") is None or valid_credits(ev["est_credits"])
    return ev.get("event") == "cancel" and (
        ev.get("actual_credits") is None or valid_credits(ev["actual_credits"]))


def load_events(root: Path, consume=list):
    return read_jsonl(ledger_path(root), _valid_event, consume)


@dataclass
class _Replay:
    """普通查询只保留每镜状态。重试只额外保留命中的那一条原始事件。"""
    state: dict = field(default_factory=dict)
    bad_lines: int = 0
    tracked: bool = False
    total: float = 0.0
    matched: dict | None = None


@dataclass
class TaskSnapshot:
    """单次核对使用。保留最新输入与历史文件名，不缓存到磁盘或跨调用复用。"""
    path: Path
    revision: tuple | None
    latest: dict = field(default_factory=dict)
    artifacts: set = field(default_factory=set)
    bad_lines: int = 0
    total: float = 0.0
    unsettled_superseded: int = 0

    def changed(self):
        return self.revision != file_revision(self.path)


class _Rejected(Exception):
    """只用不含私有输入的诊断构建 CLI 回执。"""
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _append(root, ledger, event):
    """追加前和回放时都检查累加范围，不能写出下一次读取会跳过的金额。"""
    if not math.isfinite(ledger.total + float(event.get("actual_credits") or 0)):
        raise _Rejected(2, "累计实耗超出范围")
    if event.get("est_credits"):
        previous = ledger.state.get((event["unit"], event["shot"]), {})
        if not math.isfinite(previous.get("est", 0.0) + float(event["est_credits"])):
            raise _Rejected(2, "累计预估超出范围")
    append_jsonl(ledger_path(root), event)


def _read_state(root, rows=None, *, request_id=None, current=None):
    """校验前识别跟踪字段，避免损坏的提交被跳过后误按旧台账继续记账。"""
    tracked = False

    def valid(ev):
        nonlocal tracked
        tracked = (tracked or "trace" in ev or "input_sha256" in ev or "artifact_sha256" in ev
                   or "job_id" in ev or "strategy" in ev or "request_id" in ev or ev.get("event") == "settle")
        return _valid_event(ev)

    def unreadable(raw):
        nonlocal tracked
        # 截断、重复键及损坏的 UTF-8 进不了 valid。含事件标记或转义键时不能假设是旧账杂行。
        if any(key in raw for key in (b'"event"', b'"attempt"', b'"request_id"', b'"trace"',
                                      b'"job_id"', b'"input_sha256"', b'"artifact_sha256"', b'\\u')):
            tracked = True

    ledger, bad = read_jsonl(ledger_path(root), valid, lambda events: _replay(events, rows, request_id, current),
                             on_decode_error=unreadable)
    ledger.bad_lines += bad
    ledger.tracked = tracked or (bool(ledger.bad_lines) and any("superseded" in s for s in ledger.state.values()))
    return ledger


def load_state(root: Path):
    """非法格式和冲突事件均计入 bad_lines，保留原始 JSONL 供人工核对。"""
    ledger = _read_state(root)
    return ledger.state, ledger.bad_lines


def history(root: Path):
    """按提交顺序返回所有有效尝试及异常数。仅供内部核对，trace 含提示词正文。"""
    rows = []
    ledger = _read_state(root, rows)
    return rows, ledger.bad_lines


def snapshot(root: Path):
    """全量校验每一行，只保留每镜最新尝试。长时间核对的调用方在放行前检查 changed()。"""
    path = ledger_path(root)
    current = TaskSnapshot(path, file_revision(path))
    ledger = _read_state(root, current=current)
    current.bad_lines = ledger.bad_lines
    current.total = ledger.total
    current.unsettled_superseded = sum(len(s.get("superseded", {})) for s in ledger.state.values())
    return current


def fold_state(events):
    return _replay(ev for ev in events if isinstance(ev, dict) and _valid_event(ev)).state


def _replay(events, rows=None, request_id=None, current=None):
    """终态只更新当前尝试。旧在途尝试只能单独结算，不能改变当前状态和产物。"""
    ledger = _Replay()
    state = ledger.state
    active = {}
    old_rows = {}
    seen = set()
    for ev in events:
        request = ev.get("request_id")
        if request and request in seen:
            ledger.bad_lines += 1
            continue
        key = (ev["unit"], ev["shot"])
        s = state.get(key)
        kind = ev["event"]
        if kind == "submit":
            previous = s["attempts"] if s else 0
            attempt = ev.get("attempt", previous + 1)
            estimate = (s["est"] if s else 0.0) + float(ev.get("est_credits") or 0)
            if (not math.isfinite(estimate) or attempt <= previous
                    or (s and s["input_sha256"] and "trace" not in ev)
                    or ("strategy" in ev and (attempt != previous + 1 or not s
                                              or not s["input_sha256"] or s["status"] != "success"))):
                ledger.bad_lines += 1
                continue
            if s is None:
                s = state[key] = {"unit": key[0], "shot": key[1], "est": 0.0,
                                  **dict.fromkeys(COST_FIELDS, 0.0)}
            elif s["status"] == "pending":
                prior = {k: s[k] for k in ("unit", "shot", "job_id", "input_sha256", "last", "request_id")
                         if k in s}
                prior["attempt"] = previous
                s.setdefault("superseded", {})[previous] = prior
                if rows is not None:
                    old_rows[key, previous] = active[key]
                    active[key]["status"] = "superseded"
            trace = ev.get("trace")
            s.update(attempts=attempt, status="pending", error="", artifact="",
                     prompt_sha256=ev.get("prompt_sha256") or "", job_id=ev.get("job_id", ""),
                     input_sha256=trace["sha256"] if trace else "")
            s["est"] = estimate
            if request:
                s["request_id"] = request
            else:
                s.pop("request_id", None)
            if rows is not None or current is not None:
                active[key] = {"unit": key[0], "shot": key[1], "attempt": attempt, "status": "pending",
                               "trace": trace, "model": ev.get("model") or "", "job_id": s["job_id"],
                               "prompt_sha256": s["prompt_sha256"], "actual_credits": 0.0,
                               "artifact": "", "artifact_sha256": ""}
                if s["job_id"] and "est_credits" in ev:
                    active[key]["est_credits"] = ev["est_credits"]
                if "draft_sha256" in ev:
                    active[key]["draft_sha256"] = ev["draft_sha256"]
                if "strategy" in ev:
                    active[key]["strategy"] = ev["strategy"]
                if current is not None:
                    current.latest[key] = active[key]
                if rows is not None:
                    rows.append(active[key])
        else:
            settling = kind == "settle"
            if settling:
                target = s and s.get("superseded", {}).get(ev["attempt"])
            else:
                target = s if (s and s["status"] == "pending"
                               and ("attempt" in ev or not _needs_attempt(s))
                               and ev.get("attempt", s["attempts"]) == s["attempts"]) else None
            st = "cancelled" if kind == "cancel" else ev["status"]
            credits = float(ev.get("actual_credits") or 0)
            if (not target or ev.get("input_sha256", "") != target["input_sha256"]
                    or not math.isfinite(ledger.total + credits)):
                ledger.bad_lines += 1
                continue
            ledger.total += credits
            s[COST_BY_STATUS[st]] += credits
            if settling:
                del s["superseded"][ev["attempt"]]
                if rows is not None:
                    old_rows.pop((key, ev["attempt"])).update(settled_status=st, actual_credits=credits)
            else:
                s["status"] = st
                if current is not None and s["input_sha256"] and ev.get("artifact"):
                    current.artifacts.add(ev["artifact"])
                if rows is not None or current is not None:
                    active.pop(key).update(status=st, actual_credits=credits, artifact=ev.get("artifact") or "",
                                           artifact_sha256=ev.get("artifact_sha256", ""))
                if st == "success" and ev.get("artifact"):
                    s["artifact"] = ev["artifact"]
                elif st in ("failed", "cancelled"):
                    s["error"] = ev.get("note") or ("失败（未记原因）" if st == "failed" else "取消")
        if kind != "settle":
            s["last"] = ev.get("ts", "")
        if request:
            seen.add(request)
            if request == request_id:
                ledger.matched = ev
    return ledger


def check_duplicate(state, unit: str, shot: str):
    """返回该镜是否已有 pending。"""
    s = state.get((unit, shot))
    return bool(s and s["status"] == "pending")


def unsettled(row):
    """适用于 history 的逐次记录与评测项。核销旧任务只补费用。"""
    return row["status"] == "pending" or (row["status"] == "superseded" and "settled_status" not in row)


def _add_totals(cost):
    """分集和全局共用同一消耗口径。"""
    total = sum(cost[key] for key in COST_FIELDS)
    cost["total_credits"] = total
    cost["waste_share"] = round(cost["wasted"] / total, 4) if total else 0.0


def summarize(state, bad_lines=0):
    by_unit, pending = {}, []
    for r in state.values():
        if r["unit"] not in by_unit:
            by_unit[r["unit"]] = {"shots": 0, "retried": 0, "unsettled_superseded": 0,
                                  **dict.fromkeys(COST_FIELDS, 0.0)}
        u = by_unit[r["unit"]]
        for key in COST_FIELDS:
            u[key] += r.get(key, 0.0)
        u["shots"] += 1
        u["unsettled_superseded"] += len(r.get("superseded", {}))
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
    ratio = costs["wasted"] / costs["spent"] if costs["spent"] else 0.0
    return {
        **costs,
        # 保留旧接口的失败/成功比值。展示失败积分占总消耗的比例时用 waste_share。
        "waste_ratio": round(ratio, 3) if math.isfinite(ratio) else None,
        "over_budget_units": over,
        "unsettled_superseded": sum(u["unsettled_superseded"] for u in by_unit.values()),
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
    messages = []
    if prior := summary.get("unsettled_superseded"):
        messages.append(f"有 {prior} 次被替换的旧任务待核销，合计仅含已知实耗，请用 recover 核对")
    if over:
        messages.append("、".join(over) + " 重提镜头比例超过 10% 重生预算，先查素材与提示词")
    return "警告：" + "。".join(messages) if messages else ""


def _write_event(args, kind, build):
    """同一把锁内查请求号、核对原事件或创建新事件、刷盘。"""
    root = Path(args.root)
    if not root.is_dir():
        raise _Rejected(2, "项目目录不存在")
    if not args.unit.strip() or not args.shot.strip():
        raise _Rejected(2, "集号和镜号不能为空")
    for name in ("est_credits", "actual_credits"):
        value = getattr(args, name, None)
        if value is not None and not valid_credits(value):
            raise _Rejected(2, "积分必须是非负有限数")
    for key in ("unit", "shot", "note", "artifact", "prompt_sha", "model", "job_id", "input_spec", "request_id"):
        if value := getattr(args, key, None):
            generation_trace.check_text(value)
    request = getattr(args, "request_id", None)
    if request is not None and not JOB_ID.fullmatch(request):
        raise _Rejected(2, "--request-id 须为 1 至 64 位英文或数字开头的短编号，可含 . _ -")
    if request and kind != "submit" and getattr(args, "attempt", None) is None:
        raise _Rejected(2, "带请求号的回执须指定 --attempt N")
    with write_lock(ledger_path(root)):
        ledger = _read_state(root, request_id=request)
        if ledger.bad_lines:
            if (ledger.tracked or request or kind == "settle"
                    or any(getattr(args, k, None) is not None for k in ("input_spec", "job_id"))):
                raise _Rejected(3, f"台账含 {ledger.bad_lines} 行损坏或冲突，无法确认提交序号，先核对原始记录")
            print(f"注意：台账有 {ledger.bad_lines} 行格式异常或状态冲突，已跳过", file=sys.stderr)
        original = ledger.matched
        event = {"event": kind, "unit": args.unit, "shot": args.shot}
        if original and any(original[k] != v for k, v in event.items()):
            raise _Rejected(3, "请求号已用于其他操作或镜头")
        if request:
            event["request_id"] = request
        if args.note:
            event["note"] = args.note
        current = ledger.state.get((args.unit, args.shot), {})
        build(args, root, current, original, event)
        if original:
            # 同一条登记不会重新分配序号。核对规范化的全部业务字段，包括输入和文件摘要。
            if event != {k: v for k, v in original.items() if k != "ts"}:
                raise _Rejected(3, "请求号已登记且内容不同，请核对原始记录")
            return original, current, True
        if kind == "submit":
            if __package__:
                from . import project_archive
            else:
                import project_archive
            if project_archive.active(root):
                raise _Rejected(2, "项目已原位封存，可继续审片。请恢复项目后再提交新任务")
        event["ts"] = now()
        _append(root, ledger, event)
        return event, current, False


def _print_receipt(event, current, replayed, as_json):
    kind, n = event["event"], event["attempt"]
    if as_json:
        fields = ("event", "unit", "shot", "attempt", "request_id", "job_id", "est_credits",
                  "status", "actual_credits", "input_sha256", "artifact_sha256")
        receipt = {k: event[k] for k in fields if k in event}
        if "trace" in event:
            receipt["input_sha256"] = event["trace"]["sha256"]
        print(json.dumps({"ok": True, "appended": not replayed, "replayed": replayed, **receipt},
                         ensure_ascii=False, allow_nan=False))
        return
    label = f"{event['unit']}/{event['shot']}"
    if replayed:
        print(f"请求已登记，沿用 {label} 的 {kind} 回执 --attempt {n}，未重复写入")
    elif kind == "submit":
        est = f"，预估 {event['est_credits']} 分" if "est_credits" in event else ""
        print(f"已提交 {label}（{event['model']}{est}），回执参数 --attempt {n}")
    elif kind == "cancel":
        print(f"已取消 {label}" + (f"（{event['note']}）" if event.get("note") else ""))
    elif kind == "settle":
        print(f"已核销 {label} 第 {n} 次实耗 {event['actual_credits']} 分，当前任务和选片不变")
    else:
        status, credits = event["status"], event["actual_credits"]
        tag = {"success": "成功", "failed": "失败", "cancelled": "取消"}[status]
        print(f"已登记 {label}：{tag}，实耗 {credits} 分")
        if n > 1:
            wasted = current["wasted"] + (credits if status == "failed" else 0)
            cancelled = current["cancelled_credits"] + (credits if status == "cancelled" else 0)
            print(f"该镜已重抽 {n - 1} 次，累计失败消耗 {wasted:.12g} 分，取消实耗 {cancelled:.12g} 分")


def _transaction(kind):
    def decorate(build):
        @wraps(build)
        def run(args):
            as_json = getattr(args, "json", False)
            try:
                event, current, replayed = _write_event(args, kind, build)
            except _Rejected as exc:
                code, message = exc.code, str(exc)
            except (ValueError, RecursionError, OverflowError):
                code, message = 2, "登记失败，请核对任务字段、输入规格及项目相对路径，勿写入凭据"
            except OSError:
                code, message = 4, "台账或生成文件读写失败，请核对文件、权限及已有记录"
            else:
                if kind == "submit" and not replayed:
                    # 新任务登记即使原回执失效。写账成功后，独立刷新受影响的本地页面。
                    try:
                        if __package__:
                            from . import dual_review, versions
                        else:
                            import dual_review
                            import versions
                        root = Path(args.root)
                        for folder in versions.units(root):
                            if not commerce_project(root) and (folder.name == "04_分镜" or folder.name == args.unit):
                                dual_review.refresh_unit(folder)
                    except (OSError, ValueError, RecursionError) as exc:
                        print(f"任务已登记，双轨页需单独重建：{exc}", file=sys.stderr)
                _print_receipt(event, current, replayed, as_json)
                return 0
            if as_json:
                print(json.dumps({"ok": False, "exit": code, "event": kind, "error": message,
                                  "appended": None if code == 4 else False}, ensure_ascii=False))
            else:
                print(message, file=sys.stderr)
            return code
        return run
    return decorate


@_transaction("submit")
def cmd_submit(args, root, current, original, event):
    expected = getattr(args, "expect_input_sha", None)
    spec = getattr(args, "input_spec", None)
    if expected is not None and (not spec or not SHA256.fullmatch(expected)):
        raise _Rejected(2, "--expect-input-sha 须与 --input-spec 一起使用，传预检返回的完整 SHA-256")
    strategy = getattr(args, "strategy", None)
    if strategy is not None:
        if isinstance(strategy, list) and len(strategy) == 1:
            strategy = strategy[0]
        if spec is None or not isinstance(strategy, str) or strategy not in repair_catalog.STRATEGIES:
            raise _Rejected(2, "--strategy 需要 --input-spec 和 prompt_eval.py catalog 中的一项编号")
        if not original and (not current.get("input_sha256") or current["status"] != "success"):
            raise _Rejected(3, "登记修订策略前，同镜上一次尝试须有输入快照和成功回执")
        event["strategy"] = strategy
    if not original and current.get("input_sha256") and spec is None:
        raise _Rejected(3, "该镜已有输入快照，重提时请继续提供 --input-spec")
    if not original and current.get("status") == "pending" and not args.force:
        raise _Rejected(3, "已有运行中任务，先 result 或 cancel 再提交。确需重提加 --force，注意可能重复计费")
    attempt = original["attempt"] if original else current.get("attempts", 0) + 1
    event.update(attempt=attempt, prompt_sha256=args.prompt_sha, model=args.model)
    job_id = getattr(args, "job_id", None)
    if job_id is not None:
        if not JOB_ID.fullmatch(job_id):
            raise _Rejected(2, "--job-id 须为 1 至 64 位英文或数字开头的短编号，可含 . _ -")
        event["job_id"] = job_id
    if spec is not None:
        if not _unambiguous(args.unit, args.shot):
            raise _Rejected(2, "使用 --input-spec 时，集号和镜号内不能包含 / 或反斜杠")
        trace = generation_trace.capture(root, spec)
        if not generation_trace.matches_shot(trace, args.unit, args.shot):
            raise _Rejected(3, "编译时绑定的连续性集号或镜号与本次提交不符，未登记")
        if expected is not None and trace["sha256"] != expected:
            raise _Rejected(3, "本次输入与预检快照不一致，未登记。请复核实际送出的版本，勿自动重提")
        digest = prompt_hash(trace["prompt"])
        if (args.model and args.model != trace["model"]) or (args.prompt_sha and args.prompt_sha != digest):
            raise _Rejected(2, "--model 或 --prompt-sha 与实际输入规格冲突，请核对版本")
        event.update(trace=trace, model=trace["model"], prompt_sha256=digest)
        if __package__:
            from . import versions
        else:
            import versions
        draft = original.get("draft_sha256") if original else versions.draft_digest(root, args.unit, args.shot)
        if draft:
            event["draft_sha256"] = draft
    if args.est_credits is not None:
        event["est_credits"] = args.est_credits
    if original:
        # 只回放原先由带货计划核准的报价。所有新请求仍须重新核对计划与预算。
        if original.get("from_quote"):
            event["from_quote"] = True
            event.setdefault("est_credits", original["est_credits"])
    elif commerce_project(root):
        if __package__:
            from .commerce import guard_submit
        else:
            from commerce import guard_submit
        try:
            event["est_credits"] = guard_submit(root, args, event.get("trace", {}).get("sha256"))
            if "request_id" in event and args.est_credits is None:
                event["from_quote"] = True
        except ValueError as exc:
            raise _Rejected(3, f"带货任务未登记：{exc}") from exc


def _needs_attempt(current):
    return bool(current["input_sha256"] or "request_id" in current or "superseded" in current)


def _receipt(args, current, original, event):
    attempt = getattr(args, "attempt", None)
    if not current:
        raise _Rejected(2, "未见 submit 记录，先 submit 再登记结果")
    target = original["attempt"] if original else current["attempts"]
    if attempt is not None and attempt != target:
        raise _Rejected(3, f"回执对应第 {attempt} 次提交，与目标第 {target} 次不一致，拒绝登记")
    if not original and current["status"] != "pending":
        raise _Rejected(3, "任务已结束，拒绝重复登记")
    if attempt is None and _needs_attempt(current):
        raise _Rejected(2, "请传入本次提交返回的 --attempt N")
    event["attempt"] = target
    digest = original.get("input_sha256") if original else current["input_sha256"]
    if digest:
        event["input_sha256"] = digest


@_transaction("result")
def cmd_result(args, root, current, original, event):
    if args.status not in STATUSES:
        raise _Rejected(2, f"--status 只能是 {'/'.join(STATUSES)}")
    _receipt(args, current, original, event)
    event.update(status=args.status, actual_credits=args.actual_credits)
    if args.artifact:
        event["artifact"] = args.artifact
    if "input_sha256" in event:
        if args.status == "success" and not args.artifact:
            raise _Rejected(2, "已记录输入快照，成功回执须用 --artifact 指定项目相对路径")
        if args.artifact:
            event["artifact"] = generation_trace.relative_path(args.artifact)
            event["artifact_sha256"] = generation_trace.hash_file(root, event["artifact"])


@_transaction("cancel")
def cmd_cancel(args, root, current, original, event):
    _receipt(args, current, original, event)


@_transaction("settle")
def cmd_settle(args, root, current, original, event):
    """只补曾在途、后被替换的旧尝试实耗。不能把旧片登记为当前成功回执。"""
    if args.status not in STATUSES or args.attempt < 1 or not valid_credits(args.actual_credits):
        raise _Rejected(2, "请核对旧任务序号、状态和实耗")
    prior = original or current.get("superseded", {}).get(args.attempt)
    if not prior or prior["attempt"] != args.attempt:
        raise _Rejected(3, "未找到该次待核销的旧任务，请用 recover 核对。当前任务须用 result 或 cancel")
    event.update(attempt=args.attempt, status=args.status, actual_credits=args.actual_credits)
    if prior.get("input_sha256"):
        event["input_sha256"] = prior["input_sha256"]


def cmd_recover(args):
    """只读：列出已提交未回执的镜。绝不写盘、不生成。"""
    root = Path(args.root)
    if not root.is_dir():
        print(f"项目目录不存在：{root}", file=sys.stderr)
        return 2
    state, bad = load_state(root)
    selected = [r for r in state.values() if not args.unit or r["unit"] == args.unit]
    pending = [{k: v for k, v in r.items() if k != "superseded"} for r in selected if r["status"] == "pending"]
    prior = [item for r in selected for item in r.get("superseded", {}).values()]
    if getattr(args, "json", False):
        print(json.dumps({"pending": len(pending), "bad_lines": bad,
                          "pending_shots": [f"{r['unit']}/{r['shot']}" for r in pending],
                          "tasks": pending, "superseded": prior}, ensure_ascii=False, allow_nan=False, indent=2))
        return 0
    if bad:
        print(f"注意：台账有 {bad} 行格式异常或状态冲突，已跳过")
    if not ledger_path(root).is_file():
        print(f"无台账：{ledger_path(root)}（本项目还没记过账）")
        return 0
    if prior:
        print(f"另有 {len(prior)} 次旧任务被替换，按平台实耗逐次 settle 核销：")
        for r in prior:
            print(f"  {r['unit']}/{r['shot']}  --attempt {r['attempt']}  平台编号 {r['job_id'] or '-'}")
    if not pending:
        print("当前无待回执任务" if prior else "无待回执任务")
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
        print(json.dumps(res, ensure_ascii=False, allow_nan=False, indent=2))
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
        import contextlib
        import io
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

    settle = sub.add_parser("settle", help="仅核销强制重提前未收回执的旧尝试，不改变当前选片")
    settle.add_argument("root")
    settle.add_argument("--unit", required=True)
    settle.add_argument("--shot", required=True)
    settle.add_argument("--attempt", type=int, required=True)
    settle.add_argument("--status", required=True, choices=STATUSES)
    settle.add_argument("--actual-credits", type=float, required=True)
    settle.add_argument("--note", default="")

    for parser in (p1, p2, p3, settle):
        parser.add_argument("--request-id", help="本次登记在项目内的唯一短编号，原请求重放不重复写账")
        parser.add_argument("--json", action="store_true", help="输出登记回执，不包含正文、备注或文件路径")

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
               "settle": cmd_settle, "recover": cmd_recover, "report": cmd_report}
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
