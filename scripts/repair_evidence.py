"""只读评估预先登记的改词策略。正式审片给出结论，盲评只记录偏好。"""
import hashlib
import math
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

if __package__:
    from . import (
        blind_review,
        calibration,
        generation_trace,
        model_profiles,
        repair_catalog,
        review_ledger,
        task_ledger,
    )
else:
    import blind_review
    import calibration
    import generation_trace
    import model_profiles
    import repair_catalog
    import review_ledger
    import task_ledger


GROUP = ("strategy", "symptom", "provider", "model", "model_version", "mode", "split", "line")
VOTES = ("newer", "older", "tie", "both_bad", "unvoted")


def identifier(value):
    """只展示模型、集号、镜号等短标识，路径形式的内容改为稳定摘要。"""
    if re.fullmatch(r"[\w .@+-]{0,120}", value) or re.fullmatch(
            r"(?:Wan-Video/Wan2\.1|Lightricks/LTX-Video)@[a-f0-9]{7,40}", value):
        return value
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()


def _canonical(value):
    return unicodedata.normalize("NFKC", value).casefold().strip()


def _stamp(root):
    # 校准和盲评各自读取历史，期间发生登记时丢弃本次结果。
    stamps = []
    for path in (task_ledger.ledger_path(root), review_ledger.ledger_path(root)):
        try:
            stat = path.stat()
            stamps.append((stat.st_mtime_ns, stat.st_size))
        except FileNotFoundError:
            stamps.append(None)
    return stamps


def _review(case):
    if not case:
        return None
    return {k: case[k] for k in ("verdict", "checked", "symptoms", "line", "input_sha256", "artifact_sha256")}


def _exclusion(prior, row, before, after, code, mode):
    if not prior or prior["attempt"] + 1 != row["attempt"]:
        return "missing_predecessor"
    if not prior["trace"] or not row["trace"]:
        return "untracked"
    if prior["status"] != "success" or row["status"] != "success":
        return "generation_not_successful"
    if not before or not after:
        return "review_or_artifact_unavailable"
    if code not in before["checked"] or code not in after["checked"]:
        return "unchecked"
    if code not in before["symptoms"]:
        return "absent_before"
    if before["line"] != after["line"]:
        return "line_changed"
    if code == "F07" and before["line"] != "walk":
        return "walk_required"
    if mode == "unknown":
        return "mode_unknown"
    old, new = prior["trace"], row["trace"]
    if not old.get("provider") or not new.get("provider"):
        return "provider_unknown"
    if old["seed"] is None or new["seed"] is None:
        return "seed_unknown"
    if generation_trace.diff_fields(old, new) != ["prompt"]:
        return "mixed_or_unchanged"
    if calibration._text_id(old["prompt"]) == calibration._text_id(new["prompt"]):
        return "no_substantive_change"
    return None


def _comparison(prior, row, cases, votes, reserved):
    sid, n = review_ledger.shot_id(row), row["attempt"]
    before, after = cases.get((sid, n - 1)), cases.get((sid, n))
    strategy = row["strategy"]
    code = repair_catalog.STRATEGIES[strategy]["symptom"]
    trace = row["trace"]
    mode = model_profiles.diagnose(trace)["mode"]
    reason = _exclusion(prior, row, before, after, code, mode)
    item = {
        "strategy": strategy, "symptom": code, "split": "holdout" if row["unit"] in reserved else "develop",
        "provider": identifier(trace.get("provider", "")), "model": identifier(trace["model"]),
        "model_version": identifier(trace["model_version"]), "mode": mode,
        "line": (after or before or {}).get("line", "unknown"),
        "shot": f"{identifier(row['unit'])}/{identifier(row['shot'])}",
        "from": n - 1, "to": n, "before": _review(before), "after": _review(after),
        "vote": votes.get((row["unit"], row["shot"], n - 1, n), "unvoted"),
        "added_credits": row["actual_credits"] if row["status"] not in ("pending", "superseded") else None,
        "status": row["status"], "eligible": reason is None, "excluded_reason": reason,
        "resolved": None, "effective": None, "symptoms_new": [], "newly_observed": [],
    }
    if not reason:
        resolved = code not in after["symptoms"]
        additions = set(after["symptoms"]) - set(before["symptoms"])
        # 未在旧片核对过的症状只能说本次观察到了，无法确认由改稿引入。
        item.update(resolved=resolved, effective=resolved and after["verdict"] == "pass",
                    symptoms_new=sorted(additions.intersection(before["checked"])),
                    newly_observed=sorted(additions.difference(before["checked"])))
    return item


def _group(items, unknown_line_pairs, baselines):
    group = {k: items[0][k] for k in GROUP}
    included = [x for x in items if x["eligible"]]
    independent = {tuple(map(_canonical, x["shot"].split("/"))) for x in included}
    distinct = {baselines[x["before"]["input_sha256"]] for x in included}
    effective = sum(x["effective"] for x in included)
    excluded = len(items) - len(included)
    votes = Counter(x["vote"] for x in included)
    credits = math.fsum(x["added_credits"] for x in items if x["added_credits"] is not None)
    # 两侧都无实审时，不能另归 unknown 就让对应模型、策略的已审组升格。
    complete = not excluded and not unknown_line_pairs
    candidate = (group["split"] == "develop" and len(independent) >= 2 and len(distinct) >= 2 and complete
                 and effective == len(included) and not votes["older"] and not votes["both_bad"])
    group.update(pairs=len(items), eligible=len(included), excluded=excluded,
                 independent_shots=len(independent), distinct_baselines=len(distinct), effective=effective,
                 resolved=sum(x["resolved"] for x in included),
                 counterexamples=len(included) - effective,
                 new_symptom_pairs=sum(bool(x["symptoms_new"]) for x in included),
                 votes={v: votes[v] for v in VOTES}, candidate=candidate,
                 added_credits=credits, unsettled=sum(x["added_credits"] is None for x in items),
                 unknown_line_pairs=unknown_line_pairs,
                 credits_per_effective=credits / effective if effective and complete else None)
    return group


def evaluate(root: Path, holdout_units=()) -> dict:
    """按镜头相邻尝试全量核对。只列候选，不更新目录、审片状态或任何规则。"""
    root = Path(root)
    result = {"ok": False, "summary": {}, "findings": [], "strategies": [], "comparisons": []}
    issues = result["findings"]
    summary = result["summary"]
    summary.update(labelled=0, unlabelled=0, included=0, excluded=0, effective=0, candidates=0, exclusions={})

    def issue(rule, message, level="FAIL"):
        issues.append({"level": level, "rule": rule, "line": 0, "msg": message,
                       "fix": "核对原任务、正式审片与盲评记录，保留失败及未标注尝试"})

    def finish():
        fails = sum(item["level"] == "FAIL" for item in issues)
        result["ok"] = not fails
        summary.update(fail=fails, warn=len(issues) - fails)
        return result

    try:
        if isinstance(holdout_units, str):
            issue("RE04", "请逐项传入留出集号")
            return finish()
        reserved = set(holdout_units)
        if not root.is_dir() or any(not isinstance(unit, str) or not unit.strip() for unit in reserved):
            raise ValueError
        start = _stamp(root)
        rows, bad = task_ledger.history(root)
        if not bad:
            summary["unlabelled"] = sum(row["attempt"] > 1 and "strategy" not in row for row in rows)
        if reserved:
            aliases = {_canonical(unit) for unit in reserved}
            if any(r["unit"] not in reserved and _canonical(r["unit"]) in aliases for r in rows):
                issue("RE08", "留出集与开发集存在仅大小写、全半角或首尾空格不同的集号")
                return finish()
        formal = calibration.calibrate(root, sorted(reserved))
        blind = blind_review.report(root)
        if bad or start != _stamp(root):
            issue("RE01", "评估期间台账发生变化，或任务记录存在冲突")
        # 上游错误可能带磁盘路径。仅回传规则号，诊断细节在原项目核对。
        for f in formal["findings"]:
            issue(f["rule"], "审片校准存在异常，请查看原项目的 calibrate 结果", f["level"])
        if not blind["ok"]:
            issue("RE02", "盲评回执或偏好记录无法核对")
        if bad or not formal["ok"] or not blind["ok"] or any(f["level"] == "FAIL" for f in issues):
            return finish()

        cases = {(c["shot"], c["attempt"]): c for c in formal["cases"]}
        votes = {}
        for pair in blind["pairs"]:
            if pair["status"] == "voted":
                older, newer = pair["candidates"]
                votes[pair["unit"], pair["shot"], older["attempt"], newer["attempt"]] = pair["outcome"]
        previous, items, baselines = {}, [], {}
        for row in rows:
            key = row["unit"], row["shot"]
            prior = previous.get(key)
            previous[key] = row
            if "strategy" not in row:
                continue
            if not row["trace"] or row["strategy"] not in repair_catalog.STRATEGIES:
                issue("RE03", "有未知策略或缺少生成快照，停止汇总")
                return finish()
            item = _comparison(prior, row, cases, votes, reserved)
            items.append(item)
            if item["eligible"]:
                # 改镜号、换随机种子、挪动相同素材不能充作不同的原始情境。
                trace = prior["trace"]
                baselines[trace["sha256"]] = (calibration._text_id(trace["prompt"]),
                                               tuple(r["sha256"] for r in trace["references"]))
        groups = defaultdict(list)
        for item in items:
            groups[tuple(item[k] for k in GROUP)].append(item)
        strategies = []
        for key, group in sorted(groups.items()):
            unknown = len(groups.get((*key[:-1], "unknown"), ())) if key[-1] != "unknown" else 0
            strategies.append(_group(group, unknown, baselines))
    except (OSError, ValueError, OverflowError, RecursionError):
        issue("RE04", "无法核对作品、留出集、台账或积分范围")
        return finish()

    included = [x for x in items if x["eligible"]]
    summary.update(labelled=len(items), included=len(included), excluded=len(items) - len(included),
                   effective=sum(x["effective"] for x in included),
                   candidates=sum(g["candidate"] for g in strategies),
                   exclusions=dict(Counter(x["excluded_reason"] for x in items if not x["eligible"])))
    result.update(strategies=strategies, comparisons=items)
    if summary["unlabelled"]:
        issue("RE05", "有未标注策略的历史重试，未推断其改词方法", "WARN")
    if summary["excluded"]:
        issue("RE06", "部分策略尝试缺少同条件对照，已单列排除原因", "WARN")
    if not included:
        issue("RE07", "没有满足双侧实审及同条件要求的相邻策略对照")
    return finish()
