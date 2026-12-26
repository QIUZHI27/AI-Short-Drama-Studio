"""只读项目评测，由 prompt_eval.py report 调用。审片记录和文字规则分别统计。"""
import difflib
import json
import math
import sys
from collections import Counter
from pathlib import Path

if __package__:
    from . import generation_trace, manifest, prompt_eval, review_ledger, task_ledger
else:
    import generation_trace
    import manifest
    import prompt_eval
    import review_ledger
    import task_ledger

# 可检验的风险假设，不表示生成缺陷一定由文字造成。F07 只在走秀口径评测。
RISK_RULES = {"F05": ("L07",), "F07": ("L05",), "F09": ("L09", "L10"), "F10": ("L04",)}


def _rate(n, d):
    return n / d if d else None


def symptom_stats(cases):
    result = {}
    for code in review_ledger.SYMPTOMS:
        subset = [c for c in cases if code in c["checked"]]
        result[code] = {"checked": len(subset), "observed": sum(code in c["symptoms"] for c in subset)}
        if code not in RISK_RULES:
            continue
        rules = RISK_RULES[code]
        counts = Counter()
        for c in subset:
            if code == "F07" and c["line"] != "walk":
                continue
            flag = bool(set(c["rules"]).intersection(rules))
            seen = code in c["symptoms"]
            counts["tp" if flag and seen else "fp" if flag else "fn" if seen else "tn"] += 1
        result[code]["risk"] = {
            "rules": list(rules), "n": sum(counts.values()),
            **prompt_eval.confusion(*(counts[k] for k in ("tp", "fp", "fn", "tn"))),
            "false_alarm_rate": _rate(counts["fp"], counts["fp"] + counts["tn"]),
            "miss_rate": _rate(counts["fn"], counts["fn"] + counts["tp"]),
        }
    return result


def _revision(old, new, previous, current, show_diff):
    fields = generation_trace.diff_fields(old, new)
    both = all(c["verdict"] in ("pass", "fail") for c in (previous, current))
    # 已知种子且仅改动正文才可作为同条件对照，仍须人工解释。
    comparable = (both and current["line"] == previous["line"] and new["seed"] is not None
                  and fields == ["prompt"])
    result = {
        "shot": current["shot"], "from": previous["attempt"], "to": current["attempt"],
        "changed": fields, "prompt_only_pair": comparable,
        "before": previous["verdict"], "after": current["verdict"],
        "rules_added": sorted(set(current["rules"]) - set(previous["rules"])),
        "rules_removed": sorted(set(previous["rules"]) - set(current["rules"])),
    }
    if both:
        common = set(previous["checked"]) & set(current["checked"])
        result["symptoms_resolved"] = sorted(common & set(previous["symptoms"]) - set(current["symptoms"]))
        result["symptoms_new"] = sorted(common & set(current["symptoms"]) - set(previous["symptoms"]))
    if show_diff and "prompt" in fields:
        result["prompt_diff"] = list(difflib.unified_diff(
            old["prompt"].splitlines(keepends=True), new["prompt"].splitlines(keepends=True),
            fromfile="before", tofile="after", lineterm=""))
    return result


def report(root, *, show_diff=False):
    return evaluate_history(root, *task_ledger.history(root), show_diff=show_diff)


def evaluate_history(root, rows, bad_tasks, *, show_diff=False):
    """共用同一批任务和审片回执，避免校准时重复回放任务账本。"""
    events, bad_reviews = review_ledger.load_events(root)
    problems = []

    def issue(level, rule, msg):
        problems.append({"level": level, "rule": rule, "msg": msg, "line": 0,
                         "fix": "核对提交、回执和审片账本，保留原记录"})

    if bad_tasks or bad_reviews:
        issue("FAIL", "Q01", f"任务异常 {bad_tasks} 行，审片异常 {bad_reviews} 行")
    lookup = {(review_ledger.shot_id(r), r["attempt"]): r for r in rows}
    if len(lookup) != len(rows):
        issue("FAIL", "Q01", "集号与镜号拼接后有歧义，无法关联审片记录")
    reviews = {}
    legacy_reviews = 0
    for e in events:
        if "attempt" not in e:
            legacy_reviews += 1
            continue
        key = e["shot"], e["attempt"]
        if not review_ledger.matches(lookup.get(key), e):
            issue("FAIL", "Q02", f"{e['shot']} 第 {e['attempt']} 次审片无法匹配成功回执")
        else:
            reviews[key] = e
    latest = {review_ledger.shot_id(r): r for r in rows}
    current_outputs = [r for r in latest.values() if r["trace"] and r["status"] == "success"]
    if current_outputs:
        for message in manifest.trace_issues(root, current_outputs):
            issue("FAIL", "Q04", message)
    tracked = [r for r in rows if r["trace"]]
    if not tracked:
        issue("WARN", "Q03", "尚无带输入快照的任务，无法估计真实出片质量")
    legacy = len(rows) - len(tracked)
    if legacy or legacy_reviews:
        issue("WARN", "Q03", f"未关联的旧提交 {legacy} 次、旧审片 {legacy_reviews} 条不参与评测")
    cases, revisions = [], []
    previous = {}
    for row in tracked:
        sid, n, trace = review_ledger.shot_id(row), row["attempt"], row["trace"]
        current = row is latest[sid]
        review = reviews.get((sid, n), {})
        if current and row["status"] == "success" and not review_ledger.artifact_matches(root, row):
            issue("FAIL", "Q04", f"{sid} 第 {n} 次成片缺失或与回执不符")
        line = review.get("line", "general")
        case = {
            "shot": sid, "attempt": n, "current": current, "status": row["status"],
            "model": trace["model"], "model_version": trace["model_version"],
            "input_sha256": trace["sha256"], "artifact_sha256": row["artifact_sha256"],
            "credits": row["actual_credits"], "line": line,
            "rules": prompt_eval.rule_hits(trace["prompt"], walk=line == "walk"),
            "verdict": review.get("verdict"), "symptoms": review.get("symptoms", []),
            "checked": review.get("checked", []), "usable_seconds": review.get("usable_seconds"),
        }
        if "settled_status" in row:
            case["settled_status"] = row["settled_status"]
        cases.append(case)
        if sid in previous:
            prior, prior_case = previous[sid]
            if prior_case["attempt"] + 1 == n:
                revisions.append(_revision(prior, trace, prior_case, case, show_diff))
        previous[sid] = trace, case

    judged = [c for c in cases if c["verdict"] in ("pass", "fail")]
    successes = sum(c["status"] == "success" for c in cases)
    unreviewed = successes - len(judged)
    if unreviewed:
        issue("WARN", "Q05", f"还有 {unreviewed} 次成功生成未审或暂定，不计为可用")
    fail = sum(p["level"] == "FAIL" for p in problems)
    summary = {"tracked": len(cases), "legacy": legacy, "legacy_reviews": legacy_reviews,
               "successful": successes, "reviewed": len(judged), "unreviewed": unreviewed,
               "fail": fail, "warn": len(problems) - fail}
    result = {"ok": not fail, "summary": summary, "findings": problems,
              "rules_sha256": prompt_eval.rules_sha256(), "metrics": None,
              "by_symptom": {}, "attempts": cases, "revisions": revisions}
    if fail:
        return result

    # 首次明确失败的任务也进分母。取消、未回执、未审和暂定没有可用性结论。
    first = [c for c in cases if c["attempt"] == 1 and
             (c["verdict"] in ("pass", "fail") or c["status"] == "failed")]
    first_pass = sum(c["verdict"] == "pass" for c in first)
    approved = [c for c in judged if c["current"] and c["verdict"] == "pass"]
    timed = [c["usable_seconds"] for c in approved if c["usable_seconds"] is not None]
    seconds = math.fsum(timed)
    credits = math.fsum(c["credits"] for c in cases)
    unsettled = sum(task_ledger.unsettled(c) for c in cases)
    incomplete = unsettled or len(timed) != len(approved) or any(
        c["current"] and c["status"] == "success" and c["verdict"] not in ("pass", "fail")
        for c in cases)
    shots = {c["shot"] for c in cases}
    retries = sum(latest[s]["attempt"] > 1 for s in shots)
    partial = {review_ledger.shot_id(r) for r in rows if not r["trace"]} & shots
    incomplete = incomplete or partial
    result["metrics"] = {
        "shots": len(shots), "retry_shots": retries, "retry_rate": _rate(retries, len(shots)),
        "partial_history_shots": sorted(partial),
        "first_known": len(first), "first_usable": first_pass,
        "first_usable_rate": _rate(first_pass, len(first)),
        "review_coverage": _rate(len(judged), successes),
        "approved_current": len(approved), "timed_current": len(timed),
        "measured_usable_seconds": seconds, "tracked_credits": credits, "unsettled": unsettled,
        "credits_per_usable_second": None if incomplete else _rate(credits, seconds),
        "prompt_only_pairs": sum(p["prompt_only_pair"] for p in revisions),
    }
    result["by_symptom"] = symptom_stats(judged)
    return result


def cmd_report(args):
    root = Path(args.root)
    if not root.is_dir():
        print("项目目录不存在", file=sys.stderr)
        return 2
    try:
        data = report(root, show_diff=args.show_diff)
        if args.json:
            print(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2))
        else:
            s, m = data["summary"], data["metrics"]
            print(f"可追踪 {s['tracked']} 次，成功 {s['successful']} 次，已审 {s['reviewed']} 次")
            for f in data["findings"]:
                print(f"[{f['level']} {f['rule']}] {f['msg']}")
            if m is not None:
                def number(key):
                    return "暂无" if m[key] is None else f"{m[key]:.4g}"
                print(f"首轮可用 {m['first_usable']}/{m['first_known']}，"
                      f"重抽镜头 {m['retry_shots']}/{m['shots']}，"
                      f"每可用秒积分 {number('credits_per_usable_second')}")
                for code, stats in data["by_symptom"].items():
                    if stats["checked"]:
                        print(f"{code} 实见 {stats['observed']}/{stats['checked']}")
            for rev in data["revisions"]:
                print(f"{rev['shot']} #{rev['from']} → #{rev['to']}  "
                      f"{', '.join(rev['changed']) or '输入一致'}")
                for line in rev.get("prompt_diff", []):
                    print(line.rstrip("\r\n"))
    except (OSError, ValueError, OverflowError):
        print("无法读取或汇总评测记录，请核对文件和数值范围", file=sys.stderr)
        return 4
    return 0 if data["ok"] else 1
