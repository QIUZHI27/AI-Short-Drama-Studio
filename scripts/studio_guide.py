"""根据工作室已扫描的产物给出接力建议。只描述下一步，不执行生成、审批或发布。"""
import os
import re
import shlex
import sys
from pathlib import Path

if __package__:
    from .state_io import project_path
else:
    from state_io import project_path


def command(root, operation="status", *flags, script="studio"):
    return [sys.executable, str(Path(__file__).resolve().with_name(script + ".py")),
            operation, str(Path(root).absolute()), *map(str, flags)]


def display(argv):
    """CLI 用实际路径，Windows 用 PowerShell 的字面量参数，避免带空格和 $ 的路径失效。"""
    if os.name == "nt":
        return "& " + " ".join("'" + s.replace("'", "''") + "'" for s in argv)
    return shlex.join(argv)


def _step(stage, title, reason, target, kind="work"):
    return {"stage": stage, "title": title, "reason": reason, "target": target, "kind": kind}


def episode_step(info, ep, unit, paths, first, needs_assets):
    """逐集按已出现的最下游证据接力。目录与文件名来自扫描所用布局。"""
    root = Path(info["project"])
    short = info["form"] == "short"

    def rel(path):
        return path.relative_to(root).as_posix()

    originals = ep.get("originals", {})
    script = rel(unit["script"])
    assets = rel(paths["assets"])
    material_hint = "按稿件中的 @名称 放入角色、场景和道具参考图。"
    if info["layout"] == "v3" and paths["assets"].name in ("01_资产", "05_资产"):
        material_hint = (f"参考图按用途放入 {assets}/角色、{assets}/场景 或 {assets}/道具，"
                         f"实拍原片放入 {rel(paths['inbox'])}/实拍视频。已有素材沿用原位。")

    if ep.get("version_issue"):
        return _step("video", "核对当前送审版", ep["version_issue"], rel(unit["sbd"]), "review")
    if ep["final"]:
        if short and info.get("delivery_required") and not ep.get("delivery"):
            return _step("post", "核对整片候选", f"核对整片和逐段审核。通过后用 versions.py deliver 移交唯一完整版至 {rel(paths['final'])}/。",
                         ep["final_dir"], "review")
        if short and not info["publish_files"]:
            return _step("post", "补齐发布包", "已有成片，补封面、文案、标签和评论引导。",
                         rel(paths["publish"]))
        return _step("post", "核对成片与逐镜验收", "已找到成片。文件存在不能证明审核通过，定稿前核对回执与实审记录。",
                     ep["final_dir"], "review")
    if ep["segments"]:
        return _step("post", "核对片段再剪辑", f"已找到 {ep['segments']} 段视频，先核对缺镜和审核状态，再做接缝。",
                     ep["segment_dir"], "review")
    if ep["storyboard"]:
        return _step("video", "出片前检查分镜", "已有分镜，先检查引用、提示词和镜头覆盖。"
                     + (material_hint if needs_assets else "确认后再提交生成。"),
                     Path(ep["storyboard"][0]).as_posix(), "check")
    if not ep["script"] and "script" in originals:
        folders = " 和 ".join(f"{originals[k]}/" for k in ("script", "board") if k in originals)
        return _step("script", "核对原稿并整理工作稿",
                     f"已收到 {folders} 的资料。核对内容与适用范围，保留原件，工作稿写入 {script}。",
                     script)
    unfinished = ep.get("unfinished_boards")
    if "board" in originals:
        target = (Path(unfinished[0]).as_posix() if unfinished else
                  script if short else rel(unit["sbd"] / "sb.json"))
        return _step("storyboard", "核对已有分镜",
                     f"原件留在 {originals['board']}/。按镜号核对画面与时长，工作分镜写入 {target}。", target)
    if unfinished:
        return _step("storyboard", "核对分镜内容", "分镜文件尚无可识别的镜头正文，检查格式并补齐镜头与提示词。",
                     Path(unfinished[0]).as_posix(), "check")
    if ep["script"] or ep["acting"] or ep["prompts"] or ep["plates"]:
        if not ep["prompts"] and not ep["plates"] and needs_assets:
            return _step("assets", "准备引用素材", material_hint, assets)
        return _step("storyboard", "补分镜表" if short else "编排分镜",
                     "在脚本中补镜号、时间和画面。" if short else "按已有稿件拆镜，写清动作与引用素材。",
                     rel(unit["script"] if short else unit["sbd"] / "sb.json"))
    if not ep["treatment"] and not short:
        if "novel" in originals and not info["stages"][0]["done"]:
            return _step("concept", "核对原著与改编范围",
                         f"原著保留在 {originals['novel']}/，先核对版本与改编范围，再整理故事梗概。",
                         rel(paths["story"] / "synopsis.md"))
        if first == "concept":
            brief = project_path(root, "brief.md") if paths["project"].name == "02_项目文档" else paths["project"] / "brief.md"
            return _step(first, "写一句话梗概", f"先在 {rel(brief)} 说明受众和目标，再写主角、目标和阻力。",
                         rel(paths["story"] / "synopsis.md"))
        if first == "characters":
            return _step(first, "确定主要角色", "梗概已就位，补上主要人物的目标与关系。", rel(paths["story"] / "characters.md"))
        if first == "treatment":
            return _step(first, "拆分本集场次", "按场景列出事件、人物和转折。已有剧本可直接沿用。",
                         rel(unit["story"] / "treatment.md"))
    if short:
        secs = info.get("target_seconds")
        if isinstance(secs, (int, float)):
            secs = f"{secs:g}"
        budget = f"按 {secs} 秒" if secs else "按目标时长"
        return _step("script", "写口播与画面", f"{budget}安排开头钩子、正文和收尾，在同一文件里填分镜表。", rel(unit["script"]))
    return _step("script", "补本集剧本", "从本集钩子写到收尾，保留场号和 @素材名。", rel(unit["script"]))


def _commerce_step(business, paths, ep, needs_assets):
    publish = paths["publish"].name
    if not business.get("script_ready"):
        reason = "先核实商品和授权，再核对同目录的 plan.json 与镜头绑定。"
        if needs_assets:
            reason += "商品画面可放在 01_资产/商品原图 或 01_资产/实拍视频。"
        originals = ep.get("originals", {})
        if originals:
            reason += ("原件留在 " + "、".join(originals.values())
                       + "。按证据整理工作稿 03_脚本/脚本.md 与 04_分镜/sb.json。")
        return _step("script", "核对商品与脚本证据", reason, "02_项目/commerce/product.json", "check")
    if not business.get("artifact_sha256"):
        return _step("video", "核对成片和剪辑单", "脚本证据已核对，继续核对当前成片、生成回执和实审结果。", "04_分镜/成片", "check")
    if not business.get("ok"):
        return _step("post", "核对带货发布包", "按当前成片核对包装、证据与审核版本。", publish, "check")
    if business.get("delivery_issue"):
        return _step("post", "核对最终成片", business["delivery_issue"] + "，按核准发布包复核唯一主片。",
                     paths["final"].name, "review")
    if not business.get("publication_authorized"):
        return _step("post", "等待发布授权", "内部交付已核对。对外发布仍须单独授权。", publish, "review")
    return _step("post", "核对已授权版本", "发布前再核对授权与版本，本次未执行外发。", publish, "review")


def prepare(info, units, paths):
    """项目默认先接续在做的集，再开新集。已交付的集不把其他集拉到后期。"""
    stages = {s["key"]: s for s in info["stages"]}
    first = info["next"]["key"] if info["next"] else None
    business = info.get("commerce")
    episodes = info["episodes_detail"]
    # 剧集并行时，总进度中后段可能全是“进行中”。已有集级稿件就不再倒推上游空白。
    if any(s["done"] for s in info["stages"][3:]):
        first = "script"
    needs_assets = not stages["assets"]["done"]
    for ep, unit in zip(episodes, units, strict=True):
        started = any(ep[key] for key in ("treatment", "script", "acting", "prompts", "plates", "storyboard", "segments"))
        ep["state"] = "final" if ep["final"] else "started" if started else "empty"
        if info.get("awaiting_materials"):
            ep["step"] = _step("concept", "核对素材投放",
                               "尚未正式建档。按投放清单核对已有文件，暂无素材也可以说明。",
                               ".", "intake")
        else:
            ep["step"] = (_commerce_step(business, paths, ep, needs_assets) if business else
                          episode_step(info, ep, unit, paths, first, needs_assets))
    if episodes:
        priority = {"started": 0, "empty": 1, "final": 2}
        def order(item):
            supplied = item["state"] == "empty" and any(k in item.get("originals", {}) for k in ("script", "board"))
            return priority[item["state"]], not supplied, item["num"]

        ep = min(episodes, key=order)
        step = ep["step"]
        info["next"] = None if stages[step["stage"]]["status"] == "done" else stages[step["stage"]]
        info["guide"] = guide(info, ep)
    else:
        info["guide"] = dict(_step("script", "核对作品目录", "没有识别到集目录，先确认所选作品与已有文件的位置。",
                                   ".", "locate"), argv=command(info["project"]))
    return info


def guide(info, ep):
    """一条主要建议。发现异常台账时先查回执，避免重复计费。"""
    root = info["project"]
    cost = info.get("cost") or {}
    step = ep["step"]
    if step["kind"] == "intake":
        flags = ("--profile", "commerce") if info.get("profile") == "commerce" else ()
        return dict(step, argv=command(root, "prepare", "--form", info["form"], *flags))
    shared = step["stage"] in ("concept", "characters") and not info.get("focus_episode")
    scope = {"episode": ep["num"]} if info["form"] == "drama" and not shared else {}
    bad, pending, prior = (cost.get(k, 0) for k in ("bad_lines", "pending", "unsettled_superseded"))
    if bad or pending or prior:
        reason = "、".join(label for n, label in (
            (bad, f"{bad} 条记录异常"), (pending, f"{pending} 镜待回执"), (prior, f"{prior} 次旧任务待核销")) if n)
        action = _step("video", "核对项目任务台账" if bad else "先查项目回执",
                       f"{reason}。核对原记录后再决定是否重试。",
                       project_path(root, "_tasks.jsonl").relative_to(root).as_posix(), "recover")
        return dict(action, argv=command(root, "recover", script="task_ledger"))
    if info.get("commerce"):
        stage = "release" if info["commerce"].get("script_ready") else "script"
        argv = command(root, "check", "--stage", stage, script="commerce")
    elif step["kind"] == "review":
        argv = command(root, "check", "--require-review")
    elif step["kind"] == "check":
        flags = ("--episode", ep["num"]) if scope and info["episodes"] > 1 else ()
        argv = command(root, "check", *flags)
    else:
        flags = ("--episode", ep["num"]) if scope else ()
        argv = command(root, "status", "--brief", *flags)
    return dict(step, **scope, argv=argv)


def replica_guide(info, targets):
    """七步只提示当前需要人做的事。发起作业和确认操作留给外部执行器。"""
    key = info["next"]["key"] if info["next"] else "delivery"
    label, reason = {
        "cuts": ("审核切片", "先看切点预览，等用户明确确认后才能继续。") if info["segments"] else
                ("核对源片与切点", "定位原片和替换参考，切镜后把预览交给用户确认。"),
        "prompts": ("按段登记提示词", "先确认参考图与人物的对应关系，再逐段登记六段式英文提示词。"),
        "pass1": ("核对一采片段", "逐段核对任务记录与已有片段，避免重复提交。"),
        "assemble1": ("把一采接成整片", "检查段数、帧数与原音轨，保留整片和逐片审核入口。"),
        "dualtrack": ("等待双轨审核", "整片检查接缝，逐片检查人物与动作。两轨均经用户认可后再进入二采。"),
        "pass2": ("核对二采片段", "只处理一采已审通过的片段，按段核对结果。"),
        "assemble2": ("把二采接成整片", "逐段齐备后完成第二次接缝，核对画面、时长和音轨。"),
        "delivery": ("复核最终交付", "七步均有记录，仍须人工确认最终质量。"),
    }[key]
    target = targets[key]
    kind = "review" if key in ("dualtrack", "delivery") or (key == "cuts" and info["segments"]) else "work"
    return dict(_step(key, label, reason, target, kind), argv=command(info["project"], "status", "--brief"))


# 与执行顺序独立。先处理源材料，再处理由它们生成的文件；同一优先级保留原顺序。
_CHECKS = {
    "commerce": ("商品资料与授权", "核对商品、报价和授权是否仍适用于当前版本。"),
    "check_script": ("剧本结构", "核对集号，补齐剧本并清除模板占位。"),
    "short_plan": ("口播预算", "核对开头钩子、分镜起止和目标秒数。"),
    "check_refs": ("素材引用", "核对 @名称 与素材文件名，补齐缺少的参考图。"),
    "check_scene_plates": ("场景板", "核对配置中的场景板路径与场景清单。"),
    "validate_storyboard": ("分镜内容", "检查分镜格式、镜号、场号和提示词。"),
    "lint_prompt": ("提示词", "按提示词规则核对动作、镜头和引用。"),
    "continuity": ("跨镜连续性", "对照相邻镜头的出场与入场状态。"),
    "manifest": ("文件清单", "核对当前文件与登记的清单版本。"),
    "generation_trace": ("生成回执", "核对任务回执与实际输入，先查在途任务。"),
    "media_qc": ("实片报告", "核对报告与本次回执和片段的对应关系。"),
    "review_ledger": ("逐镜验收", "定位漏审、退回或版本不一致的镜头，实审后登记。"),
}

_HINTS = {
    ("check_script", "S2"): "将正文集号与所在集目录对齐，避免排错集。",
    ("check_script", "S3"): "把模板中的说明和占位文字替换为实际剧情、人物动作与台词。",
    ("check_script", "S4"): "检查是否漏写 @素材名，纯文字稿可保留说明。",
    ("check_script", "S5"): "核对开场是否写出了具体动作或冲突。",
    ("check_script", "S6"): "核对结尾是否有具体的转折或悬念。",
    ("validate_storyboard", "C2"): "核对分镜结构和镜头列表，确保有实际镜头。",
    ("validate_storyboard", "C11"): "逐镜填写对应的 scene_id，再与本集剧本对照场次。",
    ("review_ledger", "R01"): "尚未找到可审核的镜头，请先核对清单和视频段目录。",
    ("review_ledger", "R02"): "检查漏审或退回镜头，实审后登记当前版本。",
    ("review_ledger", "R03"): "先核对任务与审片账本中的损坏或冲突记录。",
    ("review_ledger", "R04"): "检查期间账本有更新，等登记结束后重新验收。",
}


def _target(root, tool, name, cmd, finding, defaults):
    """文件级检查按实际调用参数定位，项目级检查用结构化位置，不解析诊断正文。"""
    if cmd and tool in ("check_script", "validate_storyboard", "check_scene_plates"):
        value = cmd[2]
    elif cmd and tool in ("lint_prompt", "short_plan"):
        value = cmd[3]
    elif cmd and tool == "manifest":
        value = Path(cmd[3]) / "_manifest.json"
    elif tool == "check_script" and "（缺 " in name:
        value = name.partition(" ")[2].split("（缺 ")[0]
    else:
        value = defaults.get(tool, ".")
        if tool in ("check_refs", "review_ledger", "commerce") and isinstance(finding.get("file"), str):
            value = finding["file"] or value
    path = Path(value)
    if path.is_absolute():
        if not path.is_relative_to(root):
            return "studio.json" if tool == "check_scene_plates" else "."
        path = path.relative_to(root)
    return "." if ".." in path.parts else path.as_posix()


def repair_plan(root, checks, results, paths, units, require_review, media_reports):
    """每个失败检查一条定位，警告另列。保留原 results 全量诊断，分享视图不回显原文。"""
    def local(name):
        return project_path(root, name).relative_to(root).as_posix()

    defaults = {
        "check_refs": paths["assets"], "check_scene_plates": local("studio.json"),
        "short_plan": units[0]["script"] if units else "脚本.md",
        "continuity": local("_continuity.json"), "review_ledger": local("_review_ledger.jsonl"),
        "generation_trace": local("_tasks.jsonl"), "commerce": "02_项目/commerce", "media_qc": local("_eval") + "/media",
    }
    items, warning_count = [], 0
    for index, ((name, cmd), result) in enumerate(zip(checks, results, strict=True)):
        tool = name.partition(" ")[0]
        title, fix = _CHECKS.get(tool, ("检查未完成", "查看本地检查明细并重试。"))
        warning_count += sum(f.get("level") == "WARN" for f in result["findings"])
        level = "WARN" if result["ok"] else "FAIL"
        matching = [f for f in result["findings"] if f.get("level") == level]
        if not matching and result["ok"]:
            continue
        first = matching[0] if matching else {}
        if cmd is None:
            fix = "未找到必需的文件或目录，先核对作品位置并补齐输入。"
        elif result["exit"] not in (0, 1):
            fix = "检查未正常完成，查看本地检查输出再重试。"
        rules = list(dict.fromkeys(f["rule"] for f in matching
                                   if isinstance(f.get("rule"), str) and re.fullmatch(r"[\w.-]{1,48}", f["rule"])))
        rule = rules[0] if rules else ""
        if matching:
            hints = [_HINTS[(tool, code)] for code in rules if (tool, code) in _HINTS]
            if tool == "validate_storyboard" and level == "WARN" and "C3" in rules:
                hints.insert(0, "核对提示词长度，中文提示词不适用英文词数规则。")
            fix = "".join(hints) or fix
        line = first.get("line")
        target = _target(root, tool, name, cmd, first, defaults)
        items.append({"index": index, "tool": tool, "level": level, "title": title,
                      "rule": rule, "rules": rules, "target": target,
                      "line": line if type(line) is int and line > 0 else 0,
                      "count": max(1, len(matching)), "fix": fix})
    order = {name: i for i, name in enumerate(_CHECKS)}
    items.sort(key=lambda x: (x["level"] != "FAIL", order.get(x["tool"], len(order))))
    flags = ["--require-review"] if require_review else []
    for report in dict.fromkeys(media_reports):
        flags.extend(["--media-report", report])
    return {"items": items, "warning_count": warning_count, "require_review": require_review,
            "argv": command(root, "check", *flags)}


def location(item):
    return item["target"] + (f" · 第 {item['line']} 行" if item["line"] else "")
