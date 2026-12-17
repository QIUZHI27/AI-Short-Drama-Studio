"""从项目台账生成可复查的审片样本索引。入口为 prompt_eval.py calibrate。"""
import hashlib
import json
import sys
import unicodedata
from collections import defaultdict
from pathlib import Path

if __package__:
    from . import quality_report, review_ledger, task_ledger
else:
    import quality_report
    import review_ledger
    import task_ledger


def _labels(c):
    """只标注已实际检查且存在文字预警假设的症状。"""
    predicted, missed, false_alarm = [], [], []
    for code, rules in quality_report.RISK_RULES.items():
        if code not in c["checked"] or (code == "F07" and c["line"] != "walk"):
            continue
        if set(rules).intersection(c["rules"]):
            predicted.append(code)
            if code not in c["symptoms"]:
                false_alarm.append(code)
        elif code in c["symptoms"]:
            missed.append(code)
    return {"predicted": predicted, "missed": missed, "false_alarms": false_alarm}


def _describe(cases):
    first = [c for c in cases if c["attempt"] == 1]
    passed = sum(c["verdict"] == "pass" for c in cases)
    return {
        "attempts": len(cases), "shots": len({c["shot"] for c in cases}),
        "passed": passed, "rejected": len(cases) - passed,
        "pass_rate_reviewed": passed / len(cases) if cases else None,
        "first_reviewed": len(first),
        "first_passed": sum(c["verdict"] == "pass" for c in first),
        "by_symptom": quality_report.symptom_stats(cases),
    }


def _partition(cases):
    models = defaultdict(list)
    for c in cases:
        models[(c["provider"], c["model"], c["model_version"])].append(c)
    return {**_describe(cases), "by_model": [
        {"provider": provider, "model": model, "model_version": version, **_describe(items)}
        for (provider, model, version), items in sorted(models.items())]}


def _text_id(text):
    normalized = " ".join(unicodedata.normalize("NFKC", text).casefold().split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def calibrate(root, holdout_units=()):
    """按整集留出，任一跨组泄露都会停发分组指标。只读取历史，不复制片段。"""
    root = Path(root)
    reserved = set(holdout_units)
    if not root.is_dir() or any(not u.strip() for u in reserved):
        raise ValueError("请核对作品目录和留出集号")
    rows, bad = task_ledger.history(root)
    data = quality_report.evaluate_history(root, rows, bad)
    issues = list(data["findings"])
    result = {"ok": False, "source": "review_ledger", "rules_sha256": data["rules_sha256"],
              "findings": issues, "holdout_units": sorted(reserved), "by_split": {},
              "failures": [], "cases": [], "summary": {}}

    def issue(rule, msg, fix, level="FAIL"):
        issues.append({"level": level, "rule": rule, "msg": msg, "line": 0, "fix": fix})

    tasks = {(review_ledger.shot_id(r), r["attempt"]): r for r in rows if r["trace"]}
    partitions = {"develop": [], "holdout": []} if reserved else {"observed": []}
    seen_outputs, seen_text = {}, {}
    eligible = set()
    archived_unavailable = 0
    failures = []
    if data["ok"]:
        for case in data["attempts"]:
            if case["verdict"] not in ("pass", "fail"):
                continue
            identity = case["shot"], case["attempt"]
            row = tasks[identity]
            trace = row["trace"]
            where = f"{case['shot']} #{case['attempt']}"
            # 最新原片已经在 evaluate_history 中检查过。旧片缺失时不挪用最新文件。
            if not case["current"] and not review_ledger.artifact_matches(root, row):
                archived_unavailable += 1
                issue("KQ1", f"{where} 历史成片缺失或内容已换，排除该次",
                      "按原回执恢复原片再校准", "WARN")
                continue
            split = ("holdout" if row["unit"] in reserved else "develop") if reserved else "observed"
            output = case["artifact_sha256"]
            if output in seen_outputs:
                issue("KQ2", f"{where} 与 {seen_outputs[output]} 的成片字节完全相同",
                      "核对回执与导出文件，不能把相同成片当成两个独立样本")
            seen_outputs[output] = where
            if reserved:
                text_id = _text_id(trace["prompt"])
                if seen_text.setdefault(text_id, split) != split:
                    issue("KQ3", f"{where} 的正文同时出现在开发组和留出组",
                          "将复用相同稿件的集划到同一侧，或另选留出集")
            eligible.add(row["unit"])
            sample = {**case, "provider": trace.get("provider", ""), "split": split,
                      "artifact": row["artifact"], **_labels(case)}
            partitions[split].append(sample)
            result["cases"].append(sample)
            if case["verdict"] == "fail":
                failures.append(sample)
        if not result["cases"]:
            issue("KQ4", "没有可复核的正式审片样本",
                  "用 mark --attempt 登记真实成片的明确结论，盲评偏好不替代审片")
        if reserved and (reserved - eligible or not partitions["develop"]):
            issue("KQ5", "留出集没有符合条件的样本，或已选中全部有样本的集",
                  "核对 --holdout-unit，每个指定集和开发组均须有可复核记录")
        if result["cases"] and not any(c["checked"] for c in result["cases"]):
            issue("KQ6", "只有总体结论，尚未标注具体检查维度",
                  "实际检查相应症状后再登记 --checked 或 --symptom", "WARN")

    errors = sum(i["level"] == "FAIL" for i in issues)
    result["ok"] = not errors
    result["summary"] = {
        "tracked": data["summary"]["tracked"], "reviewed": data["summary"]["reviewed"],
        "unreviewed": data["summary"]["unreviewed"], "legacy": data["summary"]["legacy"],
        "archived_unavailable": archived_unavailable, "included": len(result["cases"]) if not errors else 0,
        "rejected": len(failures) if not errors else None, "fail": errors, "warn": len(issues) - errors,
    }
    if not errors:
        result["by_split"] = {k: _partition(v) for k, v in partitions.items()}
        result["failures"] = [
            {k: c[k] for k in ("shot", "attempt", "artifact", "artifact_sha256", "split", "symptoms",
                               "model", "model_version", "missed")} for c in failures]
    else:
        result["cases"] = []
    return result


def cmd_calibrate(args):
    try:
        data = calibrate(args.root, args.holdout_unit)
        if args.json:
            print(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2))
        else:
            s = data["summary"]
            print(f"已审 {s['reviewed']} 次，纳入 {s['included']} 次，历史原片不可用 {s['archived_unavailable']} 次")
            for issue in data["findings"]:
                print(f"[{issue['level']} {issue['rule']}] {issue['msg']}。{issue['fix']}")
            for split, part in data["by_split"].items():
                print(f"{split} 共 {part['shots']} 镜，实审通过 {part['passed']}/{part['attempts']}")
                for model in part["by_model"]:
                    print(f"  {model['provider']} {model['model']} {model['model_version']} "
                          f"通过 {model['passed']}/{model['attempts']}")
            for case in data["failures"]:
                print(f"{case['shot']} #{case['attempt']}  {','.join(case['symptoms']) or '未分类'}  "
                      f"{case['artifact']}")
    except (OSError, ValueError, OverflowError):
        print("无法读取校准数据，请核对项目、权限和留出集号", file=sys.stderr)
        return 2
    return 0 if data["ok"] else 1
