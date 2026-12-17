"""提示词离线回归。对照完整标注检查规则，每稿每条规则只计一次。

python scripts/prompt_eval.py run examples/prompt-craft/eval-cases.json --json
python scripts/prompt_eval.py report <作品目录> --json

run 只检查合成文本。0 全部符合标注，1 出现误报或漏报，2 用法或样本错误。
"""
import argparse
import hashlib
import json
import sys
import unicodedata
from pathlib import Path

if __package__:
    from . import lint_prompt
else:
    import lint_prompt

RULES = {
    "L00": "画面缺失或占位", "L01": "空词", "L02": "推近方式不明",
    "L03": "摇镜轴向或长镜头歧义", "L04": "运镜过多", "L05": "走秀缺步态约束",
    "L06": "运镜参数不全", "L07": "转身或返程缺完成态", "L08": "负面约束过多",
    "L09": "走秀机位稳定性", "L10": "固定与移动冲突", "L11": "连续镜状态不一致",
}
SPLITS = ("develop", "holdout")
VERSIONS = ("before", "after")
SCOPE = "合成样本只验证文字规则与标注的一致性，未评估真实视频。"


def rules_sha256():
    """按规范换行后的实际检查器源码标识规则版本，兼容 CRLF 与 LF。"""
    source = Path(lint_prompt.__file__).read_text(encoding="utf-8-sig")
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def confusion(tp, fp, fn, tn):
    """分母为零时对应指标无定义，在 JSON 中为 null。"""
    if any(type(n) is not int or n < 0 for n in (tp, fp, fn, tn)):
        raise ValueError("混淆矩阵计数须为非负整数")
    return {"tp": tp, "fp": fp, "fn": fn, "tn": tn,
            "precision": tp / (tp + fp) if tp + fp else None,
            "recall": tp / (tp + fn) if tp + fn else None}


def rule_hits(text, *, walk=False, label="镜头", handoff=""):
    """复用实际检查器，保留 FAIL 和 WARN。相同规则多次命中只返回一个编号。"""
    if type(walk) is not bool or not all(isinstance(v, str) for v in (text, label, handoff)):
        raise ValueError("text、label、handoff 须为字符串，walk 须为布尔值")
    prompt = lint_prompt.Prompt(label, text, handoff=handoff)
    hits = {f["rule"] for f in lint_prompt.diagnose(prompt, walk)}
    if not hits.issubset(RULES):
        raise ValueError(f"存在未登记的提示词规则 {sorted(hits.difference(RULES))}")
    return sorted(hits)


def _unique_object(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"JSON 字段重复 {key!r}")
        out[key] = value
    return out


def _fields(obj, required, where):
    if not isinstance(obj, dict) or set(obj) != set(required):
        raise ValueError(f"{where} 仅接受且必须填写 {', '.join(required)}")


def _key(text):
    # JSON 可包含孤立代理码。先拒绝，避免写出 UTF-8 报告时意外崩溃。
    text.encode("utf-8")
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _variant(item, where, walk, label):
    field = "table" if isinstance(item, dict) and "table" in item else "text"
    _fields(item, (field, "expected"), where)
    expected = item["expected"]
    if (not isinstance(expected, list)
            or not all(isinstance(code, str) and code in RULES for code in expected)
            or len(set(expected)) != len(expected)):
        raise ValueError(f"{where}.expected 须为不重复的 L00–L11 列表，已确认无命中写 []")
    text = item[field]
    if not isinstance(text, str) or not text.strip():
        raise ValueError(f"{where}.{field} 须为非空文本")
    handoff = ""
    if field == "table":
        # 取真实前镜作上下文，避免直接传入预期命中的 L11 提示。
        prompts = lint_prompt.extract_from_table(text)
        if len(prompts) != 2:
            raise ValueError(f"{where}.table 须有两镜，前镜提供衔接上下文，后镜接受评测")
        text, handoff = prompts[1].text, prompts[1].handoff
    actual = rule_hits(text, walk=walk, label=label, handoff=handoff)
    return {"expected": sorted(expected), "actual": actual,
            "missing": sorted(set(expected) - set(actual)),
            "unexpected": sorted(set(actual) - set(expected))}, _key(text)


def _metrics(rows):
    """对完整标注逐规则作二分类统计。每条规则的分母均为该分组的稿件数。"""
    results = {}
    for code, name in RULES.items():
        tp = fp = fn = tn = 0
        for row in rows:
            if code in row["missing"]:
                fn += 1
            elif code in row["unexpected"]:
                fp += 1
            elif code in row["actual"]:
                tp += 1
            else:
                tn += 1
        results[code] = {"label": name, **confusion(tp, fp, fn, tn)}
    return results


def _summary(rows):
    fail = sum(bool(r["missing"] or r["unexpected"]) for r in rows)
    return {"total": len(rows), "pass": len(rows) - fail, "fail": fail, "warn": 0}


def evaluate(data):
    """同一镜头的原稿和改稿不可拆分。未标注数据直接拒绝，避免被计作阴性。"""
    _fields(data, ("schema", "source", "groups"), "样本文件")
    if type(data["schema"]) is not int or data["schema"] != 1 or data["source"] != "synthetic":
        raise ValueError("仅支持 schema=1 且 source=synthetic 的离线标注")
    if not isinstance(data["groups"], list) or not data["groups"]:
        raise ValueError("groups 须为非空数组")
    shots, seen, groups, findings = set(), {}, [], []
    rows = {split: [] for split in SPLITS}
    for i, group in enumerate(data["groups"], 1):
        _fields(group, ("shot", "split", "line", *VERSIONS), f"第 {i} 组")
        shot, split, line = group["shot"], group["split"], group["line"]
        if not isinstance(shot, str) or not _key(shot) or _key(shot) in shots:
            raise ValueError(f"第 {i} 组 shot 为空或重复，同镜只能归入一组")
        shots.add(_key(shot))
        if split not in SPLITS or line not in ("general", "walk"):
            raise ValueError(f"{shot} 的 split 限 develop/holdout，line 限 general/walk")
        result = {"shot": shot, "split": split, "line": line}
        for version in VERSIONS:
            where = f"{shot}.{version}"
            row, key = _variant(group[version], where, line == "walk", shot)
            if key and seen.setdefault(key, split) != split:
                raise ValueError(f"{where} 的正文同时出现在 develop 和 holdout")
            result[version] = row
            rows[split].append(row)
            if row["missing"] or row["unexpected"]:
                findings.append({"level": "FAIL", "rule": "E01", "line": 0,
                                 "msg": f"{where} 漏报 {row['missing']}，误报 {row['unexpected']}",
                                 "fix": "核对稿件、预期标签与实际检查规则"})
        for field in ("text", "table"):
            if field in group["before"] and group["before"][field] == group["after"].get(field):
                raise ValueError(f"{shot} 原稿与改稿完全相同，请提供实际改写")
        before, after = (set(result[v]["actual"]) for v in VERSIONS)
        result.update(removed=sorted(before - after), added=sorted(after - before))
        groups.append(result)
    all_rows = [r for part in rows.values() for r in part]
    return {"ok": not findings, "source": "synthetic", "scope": SCOPE, "rules_sha256": rules_sha256(),
            "summary": {"groups": len(groups), **_summary(all_rows)},
            "by_rule": _metrics(all_rows),
            "by_split": {s: {"groups": len(part) // 2, **_summary(part), "by_rule": _metrics(part)}
                         for s, part in rows.items()},
            "groups": groups, "findings": findings}


def cmd_run(args):
    try:
        data = json.loads(Path(args.casefile).read_text(encoding="utf-8-sig"),
                          object_pairs_hook=_unique_object)
        report = evaluate(data)
        status = 0 if report["ok"] else 1
    except (ValueError, OSError, RecursionError) as exc:
        report = {"ok": False, "summary": {"total": 1, "fail": 1, "warn": 0, "pass": 0, "groups": 0},
                  "findings": [{"level": "FAIL", "rule": "E00", "line": 0, "msg": str(exc),
                                "fix": "检查文件路径、UTF-8 编码、分组及标注"}]}
        status = 2
    for item in report["findings"]:
        item["file"] = Path(args.casefile).name
    if args.json:
        print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
    else:
        if status != 2:
            print(SCOPE)
            for name, info in report["by_split"].items():
                print(f"{name} {info['groups']} 镜，{info['pass']}/{info['total']} 稿命中与标注一致")
            print("规则  TP FP FN TN  精确率 召回率  症状")
            for rule, m in report["by_rule"].items():
                values = ["—" if m[k] is None else f"{m[k]:.1%}" for k in ("precision", "recall")]
                print(rule, m["tp"], m["fp"], m["fn"], m["tn"], *values, m["label"])
        for item in report["findings"]:
            print(item["rule"], item["msg"])
    return status


def selftest():
    # 安装版不含 examples 目录，自检不依赖仓库样本。
    sample = {"schema": 1, "source": "synthetic", "groups": [
        {"shot": "窗下", "split": "develop", "line": "general",
         "before": {"text": "电影感，8K。", "expected": ["L01"]},
         "after": {"text": "窗格的影子落在手背。", "expected": []}}]}
    result = evaluate(sample)
    assert result["ok"] and result["by_rule"]["L01"]["tp"] == 1
    assert result["by_rule"]["L02"]["recall"] is None
    sample["groups"][0]["after"]["expected"] = ["L02"]
    assert evaluate(sample)["by_rule"]["L02"]["fn"] == 1
    print("prompt_eval selftest PASS（合成样例、同规则去重、无分母、漏报）")
    return 0


def _strategies(args):
    if __package__:
        from . import repair_evidence
    else:
        import repair_evidence
    try:
        root = Path(args.root)
        if not root.is_dir() or any(not u.strip() for u in args.holdout_unit):
            raise ValueError("请核对作品目录和留出集号")
        data = repair_evidence.evaluate(root, args.holdout_unit)
        if args.json:
            print(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2))
        else:
            s = data["summary"]
            print(f"已标策略 {s['labelled']} 次，可比 {s['included']} 次，"
                  f"排除 {s['excluded']} 次，候选 {s['candidates']} 组")
            for f in data["findings"]:
                print(f"[{f['level']} {f['rule']}] {f['msg']}。{f['fix']}")
            for g in data["strategies"]:
                label = "候选" if g["candidate"] else "观察"
                print(f"[{g['split']} {label}] {g['strategy']}  {g['provider']} {g['model']} "
                      f"{g['model_version']} {g['mode']} {g['line']}  镜头 {g['independent_shots']}，"
                      f"不同原始输入 {g['distinct_baselines']}，"
                      f"有效 {g['effective']}/{g['eligible']}，反例 {g['counterexamples']}，"
                      f"重试耗费 {g['added_credits']} 积分，偏好 {g['votes']}")
    except (ValueError, OSError, OverflowError):
        print("无法读取策略证据，请核对项目、权限和留出集号", file=sys.stderr)
        return 2
    return 0 if data["ok"] else 1


def main(argv=None):
    if __package__:
        from .repair_catalog import STRATEGIES
    else:
        from repair_catalog import STRATEGIES
    ap = argparse.ArgumentParser(description="离线核对提示词规则及实际审片记录")
    ap.add_argument("--selftest", action="store_true")
    sub = ap.add_subparsers(dest="cmd")
    run = sub.add_parser("run", help="评测合成样本")
    run.add_argument("casefile")
    run.add_argument("--json", action="store_true")
    report = sub.add_parser("report", help="汇总项目审片记录")
    report.add_argument("root")
    report.add_argument("--json", action="store_true")
    report.add_argument("--show-diff", action="store_true",
                        help="显式显示相邻已追踪提交的正文差异，可能包含私有内容")
    calibration = sub.add_parser("calibrate", help="从有成功回执的实审记录建立失败索引，分组核对症状")
    calibration.add_argument("root")
    calibration.add_argument("--holdout-unit", action="append", default=[],
                             help="整集作为独立留出组，可重复指定。未指定时只做描述统计")
    calibration.add_argument("--json", action="store_true")
    catalog = sub.add_parser("catalog", help="按症状查看改词方法和复核动作")
    catalog.add_argument("--symptom", choices=sorted({s["symptom"] for s in STRATEGIES.values()}))
    catalog.add_argument("--json", action="store_true")
    strategies = sub.add_parser("strategies", help="比较同镜相邻尝试，汇总改词效果、费用与盲评")
    strategies.add_argument("root")
    strategies.add_argument("--holdout-unit", action="append", default=[], help="整集留出，仅用于复核，可重复")
    strategies.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.selftest and not args.cmd:
        return selftest()
    if args.selftest or not args.cmd:
        ap.error("请选择 run、report、calibrate、catalog、strategies 或 --selftest")
    if args.cmd == "catalog":
        entries = [dict(strategy=k, **v) for k, v in STRATEGIES.items()
                   if args.symptom is None or args.symptom == v["symptom"]]
        if args.json:
            print(json.dumps({"strategies": entries}, ensure_ascii=False, indent=2))
        else:
            for item in entries:
                print(f"{item['strategy']}  {item['title']}\n  {item['action']}\n  {item['check']}")
        return 0
    if args.cmd == "strategies":
        return _strategies(args)
    if args.cmd == "run":
        return cmd_run(args)
    if args.cmd == "calibrate":
        if __package__:
            from . import calibration as cal
        else:
            import calibration as cal
        return cal.cmd_calibrate(args)
    if __package__:
        from . import quality_report
    else:
        import quality_report
    return quality_report.cmd_report(args)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
