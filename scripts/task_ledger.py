# -*- coding: utf-8 -*-
"""生成任务台账与成本记账（ai-short-drama-studio 技能）。

用途：把 SKILL.md 的「估算 → 确认 → 记账」三步里的记账变成可查的文件。
跨会话后仍能对账：这批花了多少、失败重抽浪费多少、哪些镜还没回执。

数据文件：<项目>/_tasks.jsonl，一行一个事件，追加写不覆盖（事件溯源，不是状态快照）。

用法：
  python scripts/task_ledger.py submit <项目> --unit 第1集 --shot 组01 --prompt-sha a1b2c3d4e5f6 --model seedance-2.5 [--est-credits 130] [--force]
  python scripts/task_ledger.py result <项目> --unit 第1集 --shot 组01 --status success --actual-credits 130 [--artifact 第1集/分镜/视频段/段01.mp4] [--note "重抽第2次"]
  python scripts/task_ledger.py cancel <项目> --unit 第1集 --shot 组01 [--note 内容审核]
  python scripts/task_ledger.py recover <项目> [--unit 第1集] [--json]    # 只读：列已提交未回执
  python scripts/task_ledger.py report <项目> [--json]
  python scripts/task_ledger.py selftest

口径：
  - 已花（spent）只统计 status=success 的 actual_credits。
  - 浪费（wasted）统计 status=failed 的 actual_credits——失败那次也算钱，这正是要暴露的。
  - pending＝有 submit 无 result/cancel；attempts＝同一 (unit, shot) 的 submit 次数。
  - submit 遇到已有 pending 的同镜直接拒绝，除非 --force（防重复提交重复计费）。
  - result/cancel 可带 submit 返回的 --attempt N，防止旧回执误关新一轮任务。
  - recover 纯只读，不写盘、不触发任何生成——这是「只查不重生成」的落地。
"""
import argparse
import json
import math
from functools import wraps
import sys
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

if __package__:
    from .state_io import append_jsonl, read_jsonl, write_lock
else:
    from state_io import append_jsonl, read_jsonl, write_lock

LEDGER_NAME = "_tasks.jsonl"
STATUSES = ("success", "failed", "cancelled")


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ledger_path(root: Path) -> Path:
    return root / LEDGER_NAME


def valid_credits(value):
    try:
        return not isinstance(value, bool) and math.isfinite(float(value)) and float(value) >= 0
    except (TypeError, ValueError, OverflowError):
        return False


def _valid_event(ev):
    if not all(isinstance(ev.get(k), str) and ev[k].strip() for k in ("unit", "shot")):
        return False
    if "attempt" in ev and (type(ev["attempt"]) is not int or ev["attempt"] < 1):
        return False
    if ev.get("event") == "result":
        return ev.get("status") in STATUSES and valid_credits(ev.get("actual_credits", 0))
    if ev.get("event") == "submit":
        return ev.get("est_credits") is None or valid_credits(ev["est_credits"])
    return ev.get("event") == "cancel"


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
            with write_lock(ledger_path(root)):
                state, bad = load_state(root)
                if bad:
                    print(f"注意：台账有 {bad} 行格式异常或状态冲突，已跳过", file=sys.stderr)
                return command(args, root, state)
        except OSError as exc:
            print(f"台账写入失败，请先核对记录：{exc}", file=sys.stderr)
            return 4
    return run


def load_state(root: Path):
    """非法格式和冲突事件均计入 bad_lines，保留原始 JSONL 供人工核对。"""
    (state, conflicts), bad = load_events(root, _replay)
    return state, bad + conflicts


def fold_state(events):
    return _replay(events)[0]


def _replay(events):
    """旧提交按出现顺序分配序号。仅当前 pending 接受一次终态。"""
    state = {}
    conflicts = 0
    for ev in events:
        key = (ev["unit"], ev["shot"])
        s = state.get(key)
        kind = ev["event"]
        if kind == "submit":
            previous = s["attempts"] if s else 0
            attempt = ev.get("attempt", previous + 1)
            if attempt <= previous:
                conflicts += 1
                continue
            if s is None:
                s = state[key] = {"unit": key[0], "shot": key[1], "spent": 0.0,
                                  "wasted": 0.0, "est": 0.0}
            s.update(attempts=attempt, status="pending", error="", artifact="",
                     prompt_sha256=ev.get("prompt_sha256") or "")
            s["est"] += float(ev.get("est_credits") or 0)
        elif (s is None or s["status"] != "pending"
              or ev.get("attempt", s["attempts"]) != s["attempts"]):
            conflicts += 1
            continue
        elif kind == "result":
            st = ev.get("status") or ""
            credits = float(ev.get("actual_credits") or 0)
            s["status"] = st
            if st == "success":
                s["spent"] += credits
                if ev.get("artifact"):
                    s["artifact"] = ev["artifact"]
            elif st == "failed":
                s["wasted"] += credits
                s["error"] = ev.get("note") or "失败（未记原因）"
            else:
                s["status"] = "cancelled"
                s["error"] = ev.get("note") or "取消"
        elif kind == "cancel":
            s["status"] = "cancelled"
            s["error"] = ev.get("note") or "取消"
        s["last"] = ev.get("ts", "")
    return state, conflicts


def check_duplicate(state, unit: str, shot: str):
    """返回该镜是否已有 pending。"""
    s = state.get((unit, shot))
    return bool(s and s["status"] == "pending")


def summarize(state, bad_lines=0):
    by_unit, pending = {}, []
    for r in state.values():
        u = by_unit.setdefault(r["unit"], {"spent": 0.0, "wasted": 0.0, "shots": 0, "retried": 0})
        u["spent"] += r["spent"]
        u["wasted"] += r["wasted"]
        u["shots"] += 1
        u["retried"] += int(r["attempts"] > 1)
        if r["status"] == "pending":
            pending.append(f"{r['unit']}/{r['shot']}")
    over = []
    for name, u in by_unit.items():
        u["retry_ratio"] = round(u["retried"] / u["shots"], 4)
        if u["retried"] * 10 > u["shots"]:
            over.append(name)
    spent = sum(u["spent"] for u in by_unit.values())
    wasted = sum(u["wasted"] for u in by_unit.values())
    total = spent + wasted
    return {
        "spent": spent, "wasted": wasted, "total_credits": total,
        # 保留旧接口的失败/成功比值。展示失败积分占总消耗的比例时用 waste_share。
        "waste_ratio": round(wasted / spent, 3) if spent else 0.0,
        "waste_share": round(wasted / total, 4) if total else 0.0,
        "over_budget_units": over,
        "pending": len(pending), "pending_shots": pending,
        "units": len(by_unit), "shots": len(state),
        "by_unit": by_unit, "bad_lines": bad_lines,
    }


def budget_warning(summary):
    over = summary["over_budget_units"]
    if not over:
        return ""
    return "警告：" + "、".join(over) + " 重提镜头比例超过 10% 重生预算，先查素材与提示词"


@_transaction
def cmd_submit(args, root, state):
    if check_duplicate(state, args.unit, args.shot) and not args.force:
        print(f"已有运行中任务：{args.unit}/{args.shot}——先 result 或 cancel 再提交；"
              f"确需重提加 --force（注意可能重复计费）")
        return 3
    attempt = state.get((args.unit, args.shot), {}).get("attempts", 0) + 1
    ev = {"ts": now(), "event": "submit", "unit": args.unit, "shot": args.shot, "attempt": attempt,
          "prompt_sha256": args.prompt_sha, "model": args.model}
    if args.est_credits is not None:
        ev["est_credits"] = args.est_credits
    if args.note:
        ev["note"] = args.note
    append_jsonl(ledger_path(root), ev)
    est = f"，预估 {args.est_credits} 分" if args.est_credits is not None else ""
    print(f"已提交 {args.unit}/{args.shot}（{args.model}{est}），回执参数 --attempt {attempt}")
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
    return 0


@_transaction
def cmd_result(args, root, state):
    if args.status not in STATUSES:
        print(f"--status 只能是 {'/'.join(STATUSES)}")
        return 2
    if error := _require_pending(state, args):
        return error
    attempt = state[(args.unit, args.shot)]["attempts"]
    ev = {"ts": now(), "event": "result", "unit": args.unit, "shot": args.shot,
          "attempt": attempt, "status": args.status, "actual_credits": args.actual_credits}
    if args.artifact:
        ev["artifact"] = args.artifact
    if args.note:
        ev["note"] = args.note
    append_jsonl(ledger_path(root), ev)
    tag = {"success": "成功", "failed": "失败", "cancelled": "取消"}[args.status]
    print(f"已登记 {args.unit}/{args.shot}：{tag}，实耗 {args.actual_credits} 分")
    s = state[(args.unit, args.shot)]
    if s["attempts"] > 1:
        wasted = s["wasted"] + (args.actual_credits if args.status == "failed" else 0)
        print(f"该镜已重抽 {s['attempts'] - 1} 次，累计浪费 {wasted:.0f} 分")
    return 0


@_transaction
def cmd_cancel(args, root, state):
    if error := _require_pending(state, args):
        return error
    attempt = state[(args.unit, args.shot)]["attempts"]
    ev = {"ts": now(), "event": "cancel", "unit": args.unit, "shot": args.shot, "attempt": attempt}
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
    print(f"镜头 {res['shots']} 个 · 合计 {res['total_credits']:.0f} 分 · 成功 {res['spent']:.0f} 分 · "
          f"失败重抽浪费 {res['wasted']:.0f} 分（占 {res['waste_share']*100:.1f}%）"
          f" · 待回执 {res['pending']} 镜")
    if res["pending_shots"]:
        print("待回执：" + "、".join(res["pending_shots"][:10]))
    if len(res["by_unit"]) > 1:
        print("\n分集：")
        for u, v in sorted(res["by_unit"].items()):
            print(f"  {u}: 已花 {v['spent']:.0f} · 浪费 {v['wasted']:.0f} · {v['shots']} 镜")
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
        sys.exit(handler[args.cmd](args))
    else:
        ap.print_help()
        sys.exit(2)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
