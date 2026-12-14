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
  python scripts/review_ledger.py gate <项目目录>

数据落 <项目目录>/_review_ledger.jsonl（追加写、事件溯源，不覆盖历史）。

退出码：
  0  通过
  1  有缺口（未审阅的镜 / 有 fail 未复检）
  2  用法或路径错误
"""
import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

if __package__:
    from .state_io import append_jsonl, read_jsonl, source_files, write_lock
else:
    from state_io import append_jsonl, read_jsonl, source_files, write_lock

LEDGER_NAME = "_review_ledger.jsonl"
VERDICTS = ("pass", "fail", "provisional")


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ledger_path(project: Path) -> Path:
    return project / LEDGER_NAME


def _valid_event(ev):
    return (isinstance(ev.get("shot"), str) and bool(ev["shot"].strip())
            and ev.get("verdict") in VERDICTS and isinstance(ev.get("ts", ""), str))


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

    # 文件存在性只作提示，不作拦截——审阅对象可能是截图或外部分析材料
    fpath = project / args.file if args.file else None
    file_exists = bool(fpath and fpath.exists())

    ev = {
        "ts": now(),
        "shot": args.shot,
        "file": args.file or "",
        "file_exists": file_exists,
        "verdict": args.verdict,
        "note": (args.note or "").strip(),
        "reviewer": args.reviewer or "",
    }
    lp = ledger_path(project)
    try:
        with write_lock(lp):
            append_jsonl(lp, ev)
    except OSError as exc:
        print(f"审核记录写入失败，请先核对账本：{exc}", file=sys.stderr)
        return 4

    print(f"已登记 {args.shot}  {args.verdict}")
    if args.file and not file_exists:
        print(f"  注意：{args.file} 在项目目录下不存在，已按原文记录")
    print(f"  账本：{lp}")
    return 0


def _unit(folder: Path):
    if folder.name == "分镜" and folder.parent.name.startswith("第") and folder.parent.name.endswith("集"):
        return folder.parent.name
    return folder.name


def expected_shots(project: Path):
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
            data = json.loads(manifest.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"无法读取审阅清单 {manifest}：{exc}") from exc
        folder = manifest.parent
        if folder.name == "视频段":
            folder = folder.parent
        if not isinstance(data, dict):
            raise ValueError(f"审阅清单格式无效：{manifest}")
        for key in ("segments", "shots", "clips"):
            items = data.get(key, [])
            if not isinstance(items, list):
                raise ValueError(f"审阅清单 {key} 格式无效：{manifest}")
            for item in items:
                if not isinstance(item, dict):
                    raise ValueError(f"审阅清单条目格式无效：{manifest}")
                sid = item.get("id") or item.get("shot") or item.get("name")
                if not sid:
                    raise ValueError(f"审阅清单缺镜号：{manifest}")
                shots.add(f"{_unit(folder)}/{sid}")
                covered.add(folder)
    # 按集回退，避免一集有清单时漏掉其他集的视频。
    for f in clips:
        folder = f.parent.parent
        if folder not in covered:
            shots.add(f"{_unit(folder)}/{f.stem}")
    return sorted(shots)


def analyze(project: Path):
    """返回 (expected, state, gaps)。gaps = 未审阅 或 最后判定为 fail。"""
    state, bad = load_events(project, fold)
    expected = expected_shots(project)
    gaps = []
    for sid in expected:
        e = state.get(sid)
        if e is None:
            gaps.append({"shot": sid, "why": "未审阅"})
        elif e.get("verdict") == "fail":
            gaps.append({"shot": sid, "why": "判定 fail 未复检",
                         "note": e.get("note", "")})
        elif e.get("verdict") == "provisional":
            gaps.append({"shot": sid, "why": "暂定，证据不足",
                         "note": e.get("note", "")})
    return expected, state, gaps, bad


def cmd_status(args):
    project = Path(args.project)
    if not project.is_dir():
        print(f"项目目录不存在：{project}", file=sys.stderr)
        return 2
    try:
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
            print(f"{sid:<24}{e.get('verdict', ''):<12}"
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


def cmd_gate(args):
    project = Path(args.project)
    if not project.is_dir():
        print(f"项目目录不存在：{project}", file=sys.stderr)
        return 2
    try:
        expected, state, gaps, bad = analyze(project)
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if not expected:
        if args.allow_empty and not bad:
            print("无法枚举应审阅的镜头，按 --allow-empty 放行")
            return 0
        print("无法枚举应审阅的镜头，门禁不放行")
        print("  需要 _manifest.json（scripts/manifest.py 生成）或 视频段/ 目录")
        print("  确认确实无可审内容时加 --allow-empty")
        return 1

    if gaps:
        print(f"视觉验收未通过：{len(expected) - len(gaps)}/{len(expected)} 已审阅")
        for g in gaps:
            extra = f"（{g['note']}）" if g.get("note") else ""
            print(f"  {g['shot']}: {g['why']}{extra}")
        print()
        print("登记方式：python scripts/review_ledger.py mark <项目> "
              "--shot <上列镜头> --file <看了的文件> --verdict pass")
        return 1

    if bad:
        print(f"账本有 {bad} 行无法解析，请核对后再验收")
        return 1
    print(f"视觉验收通过：{len(expected)}/{len(expected)} 已审阅")
    return 0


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

    p2 = sub.add_parser("status", help="查看审阅进度")
    p2.add_argument("project")

    p3 = sub.add_parser("gate", help="定稿门禁")
    p3.add_argument("project")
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
