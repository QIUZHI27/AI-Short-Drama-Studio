"""作品文件盘点和有限归类。只有 studio.py files --apply 会移动文件。"""
import html
import json
import os
import re
import stat
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote

if __package__:
    from . import history_index, project_references, state_io, studio_intake
    from .archive_history import sha256_file
    from .check_refs import ASSET_EXTS
else:
    import history_index
    import project_references
    import state_io
    import studio_intake
    from archive_history import sha256_file
    from check_refs import ASSET_EXTS

SUBTITLES = {".srt", ".vtt", ".ass"}
TEXT = {".md", ".txt", ".html", ".htm", ".json", ".jsonl", ".csv", ".xml",
        ".js", ".css", ".yaml", ".yml", ".m3u8", ".srt", ".vtt", ".ass"}
CONTROL = {"brief.md", "project-status.md", "routing.md"}
RECORDS = state_io.PROJECT_RECORDS
PAGES = {"播放成片.html", "播放页.html", "成片播放.html"}
PRIVATE = {".studio", "_eval", "_reviews", "_inputs", "_novel", "_refs", "commerce", "审核"}
SKIP = (state_io.EXCLUDED_DIRS - PRIVATE) | {"_cleanup_held", ".venv", "node_modules"}
EPISODE = re.compile(r"第[1-9]\d*集")
PROMPT = re.compile(r"提示词|复制稿|(?:^|[_ -])prompts?(?:$|[_ -])", re.I)


def _link(p):
    return p.is_symlink() or getattr(p, "is_junction", lambda: False)()


def _walk(root, conflicts, *, include_discarded=False, audit=False):
    """先剪枝再取文件属性。跳过历史、密钥及特殊文件，不进入其他作品。"""
    def fail(exc):
        raise exc

    skip = set(SKIP)
    if include_discarded or audit:
        skip -= {"废弃", "历史版本"}
    if audit:
        skip -= {"history", "_pruned", "归档", ".cache", ".tmp", "历史", "备份", "_archive"}
    for path, dirs, files in os.walk(root, onerror=fail):
        folder = Path(path)
        management = folder.parent == root and folder.name in state_io.PROJECT_FOLDERS.values()
        if folder != root and not management and "history" not in folder.relative_to(root).parts and (
                "studio.json" in files or set(dirs).intersection(state_io.PROJECT_FOLDERS.values())
                or {"03_脚本", "04_分镜"}.issubset(dirs) or {"04_剧本", "07_分镜"}.issubset(dirs)):
            conflicts.append(f"嵌套作品未进入：{folder.relative_to(root).as_posix()}")
            dirs.clear()
            continue
        keep = []
        for name in sorted(dirs):
            if name.casefold() in skip or name.casefold().endswith("云端ai key"):
                continue
            d = folder / name
            if _link(d):
                conflicts.append(f"目录链接未进入：{d.relative_to(root).as_posix()}")
            else:
                keep.append(name)
        dirs[:] = keep
        for name in sorted(files):
            if name.casefold().startswith(("api_key", ".env")) or name.endswith((".lock", ".tmp")):
                continue
            p = folder / name
            meta = p.lstat()
            if _link(p) or not stat.S_ISREG(meta.st_mode):
                conflicts.append(f"链接或特殊文件未读取：{p.relative_to(root).as_posix()}")
                continue
            yield p.relative_to(root), meta


def _suggest(rel, form, names):
    """仅匹配有明确归属的文档。集号来自所属集目录或文件名前缀，绝不按时间选版。"""
    parts, name, ext = rel.parts, rel.name, rel.suffix.lower()
    top = parts[0] if len(parts) > 1 else ""
    short = form == "short"
    if top in (names["assets"], names["inbox"], names["publish"], names.get("final"), names["plates"]):
        return None
    if top and top not in set(names.values()):
        return None
    unit = None
    if not short:
        unit = parts[1] if len(parts) > 2 and EPISODE.fullmatch(parts[1]) else None
        prefix = EPISODE.match(name)
        if prefix and unit and unit != prefix[0]:
            return None
        unit = unit or (prefix[0] if prefix else None)
    # 只管根、阶段直属文件、已知的分镜工作层。保留工作包内部相对位置。
    parent = parts[1:-1]
    if not short and parent and parent[0] == unit:
        parent = parent[1:]
    if parent and parent not in (("视频段",), ("成片",), ("提示词",)):
        return None
    if name in CONTROL | RECORDS | PAGES:
        return Path(names["project"]) / name
    if name in {"synopsis.md", "characters.md", "worldbuilding.md"}:
        return Path(names["story"]) / name
    if not short and not unit:
        return None
    base = Path(unit) if unit else Path()
    if name == ("脚本.md" if short else "剧本.md") or ext in SUBTITLES:
        return Path(names["script"]) / base / name
    if ext in {".txt", ".md", ".html", ".htm"} and PROMPT.search(rel.stem):
        return Path(names["prompts"]) / base / name
    if not short and name == "treatment.md":
        return Path(names["story"]) / base / name
    if name in {"尾帧.md", "sb.json"}:
        return Path(names["shots"]) / base / name
    if name.startswith("_qa底账") or name == "双轨审核.html":
        return Path(names["shots"]) / base / "审核" / name
    if name in {"发布文案.md", "发布文案.txt", "封面.png", "封面.jpg"}:
        return Path(names["publish"]) / base / name
    return None


def _material_review(root, rel, kind, names, categories):
    """返回 (原因、建议位置、是否明确错投)。不向自动移动计划添加素材。"""
    top = rel.parts[0]
    media = studio_intake.media_type(rel)
    if top in (names["assets"], names["inbox"]):
        source = Path(*rel.parts[:2])
        known = len(rel.parts) > 2 and source in categories
        actual = studio_intake.media_header(root / rel) if known and (media or rel.suffix.lower() in TEXT) else None
        if actual and actual != media and not (actual == "音视频" and media in ("音频", "视频")):
            target, note = studio_intake.recommend(rel, kind, names, actual)
            if source.name not in studio_intake.WRONG_FOLDER.get(actual, ()) and actual != "音视频":
                target, note = rel, ""
            return f"文件头显示为{actual}，与扩展名不符，请先核实原件和格式，再确认投放位置{note}", target, True
        if known and source.name not in studio_intake.WRONG_FOLDER.get(media, ()):
            return None
        target, note = studio_intake.recommend(rel, kind, names)
        if known:
            return f"{source.name}目录中放入了{media}文件{note}", target, True
        return f"素材未按用途分类，旧工程可保留原位，调整前请核对引用{note}", target, False
    if (rel.name in {"_ledger.json", "_manifest.json", "_inputs.json", "当前版本清单.json"}
            and top not in (names["publish"], names.get("final"))):
        unit = Path(names["shots"])
        if kind == "drama":
            if len(rel.parts) < 3 or not EPISODE.fullmatch(rel.parts[1]):
                return "分镜记录缺少集号，请先核对所属集及内部引用", unit, False
            unit /= rel.parts[1]
        if rel.parent == unit or (rel.name == "_manifest.json" and rel.parent == unit / "视频段"):
            return None
        return "分镜记录需与对应分镜同级，请核对旧工程引用", unit / rel.name, False
    if len(rel.parts) == 1 or top not in names.values():
        if not media and re.search("说明|备忘|项目记录", rel.stem):
            return "散放的项目说明，请核对归属", Path(names["project"]) / rel.name, False
        target, note = studio_intake.recommend(rel, kind, names)
        reason = "根目录散件" if len(rel.parts) == 1 else "非标准目录"
        return f"{reason}，若是原件请按用途投放{note}", target, False
    if top == names["shots"]:
        parts = rel.parts[1:-1]
        unit = Path(top)
        if kind == "drama":
            if not parts or not EPISODE.fullmatch(parts[0]):
                target, note = studio_intake.recommend(rel, kind, names)
                return f"分镜工作文件需按集存放，若是原件请按用途投放{note}", target, False
            unit /= parts[0]
            parts = parts[1:]
        group = parts[0] if parts else ""
        if media == "音频" and group != "音频":
            return "分镜音轨应归入本单元音频目录，原始录音放资产区音频目录", unit / "音频" / rel.name, False
        if media == "视频":
            if group in ("视频段", "成片"):
                if len(parts) == 1:
                    return None
                return "只统计目录直属视频，核对是否为当前版本", unit / group / rel.name, False
            return "按用途核对视频段或成片，不能直接选为主片", unit / "视频段" / rel.name, False
        if media == "图片" and (group == "音频" or not group and "首帧" in rel.stem):
            return "核对是否为本单元首帧，分镜图可随分镜稿保存", unit / "首帧" / rel.name, False
    if (top in (names["project"], names["script"], names["prompts"], names["story"],
                names["performance"], names["plates"])
            and media in ("音频", "视频", "图片")):
        if media == "图片" and top == names["plates"]:
            return None
        unit_file = len(rel.parts) == 3 and EPISODE.fullmatch(rel.parts[1])
        if len(rel.parts) > 2 and not (unit_file or rel.parent == Path(names["prompts"])
                                      or media == "视频" and top in (names["script"], names["prompts"])):
            return None  # 不拆开嵌套的工作包。
        target, note = studio_intake.recommend(rel, kind, names)
        return f"制作目录散放{media}，若是原件请按用途投放，整理前请核对引用{note}", target, False
    return None


def _protected(root, files, candidates, shots):
    """检查活动文本中的文件名，包括网址转义和 JSON 的中文转义。报告只返回路径。"""
    protected = {}
    if not candidates:
        return protected
    players = {(p.parent, p.stem.casefold()) for p in files
               if p.suffix.lower() in {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}}
    for src in candidates:
        if src.suffix.lower() in SUBTITLES and any(
                p == src.parent and (src.stem.casefold() + ".").startswith(name + ".") for p, name in players):
            protected[src] = "与同目录视频配套的外挂字幕"
    tokens = {s: (s.name.casefold(), json.dumps(s.name)[1:-1].casefold()) for s in candidates}
    for rel in files:
        if rel.suffix.lower() not in TEXT:
            continue
        try:
            with (root / rel).open(encoding="utf-8-sig") as stream:
                for line in stream:
                    line = html.unescape(unquote(line)).casefold()
                    for src, (name, escaped) in tokens.items():
                        if src == rel:
                            if rel.parent == shots and rel.suffix.lower() == ".md" and "|" in line:
                                protected[src] = "分镜目录内含表格的稿件"
                            elif re.search(r"\]\s*\(|\]\s*:|(?:src|href)\s*=|(?:\.\.?[/\\])", line):
                                protected[src] = "文件中含相对引用"
                        elif src not in protected and (name in line or escaped in line
                                or "@" + src.stem.casefold() in line
                                or "@" + json.dumps(src.stem)[1:-1].casefold() in line):
                            protected[src] = "可能被引用于 " + rel.as_posix()
        except UnicodeError:
            return {p: "存在未能检查编码的文件 " + rel.as_posix() for p in candidates}
    return protected


def _role(rel, names):
    parts = set(rel.parts[:-1])
    if parts & {"history", "历史版本", "废弃", "历史", "备份", "_archive", "_pruned", "归档"}:
        return "历史快照"
    if parts & {".studio", ".tmp", "_eval", ".cache"}:
        return "临时缓存"
    if rel.parts[0] in (names.get("final"), names["publish"]):
        return "交付件"
    return "工作文件"


def _duplicate(paths, names, sha, size):
    roles = [_role(p, names) for p in paths]
    if roles.count("工作文件") > 1 or roles.count("交付件") > 1:
        kind = "疑似误重复"
    elif "交付件" in roles and "工作文件" in roles:
        kind = "交付副本"
    elif "历史快照" in roles:
        kind = "历史快照"
    else:
        kind = "临时缓存"
    return {"sha256": sha, "size": size, "paths": [p.as_posix() for p in paths],
            "roles": roles, "kind": kind}


def inspect(root, form, names, *, refs=False):
    conflicts, review, moves, duplicates, misplaced = [], [], [], [], []
    files = dict(_walk(root, conflicts))
    by_size, assets, proposed = defaultdict(list), defaultdict(list), defaultdict(list)
    digests = {}
    project = names["project"]
    commerce = form == "short" and state_io.commerce_project(root)
    kind = "commerce" if commerce else form
    categories = {Path(rel) for rel, _ in studio_intake.inputs(kind, names)}

    def digest(rel):
        if rel not in digests:
            digests[rel] = sha256_file(root / rel)
        return digests[rel]

    def hold(rel, reason, dst=None, wrong=False):
        item = {"path": rel.as_posix(), "reason": reason, "target": dst.as_posix() if dst else ""}
        review.append(item)
        if wrong:
            misplaced.append(item)

    for sub in sorted(PRIVATE | {"history", "_cleanup_held"}):
        if (root / sub).is_dir():
            target = Path(project) / sub
            if sub == "_cleanup_held":
                target = Path(project) / "history" / sub
            if sub in {".studio", "_eval", "_novel", "_reviews", "_refs"} and (root / target).exists():
                conflicts.append(f"同名目录并存：{sub} 与 {target.as_posix()}")
            hold(Path(sub), "旧位置，需核对内部链接与历史记录", target)
    for rel, meta in files.items():
        if set(rel.parts[:-1]) & PRIVATE:
            continue
        if rel.parts[0] in {names["assets"], names["inbox"]} and not studio_intake.material_file(rel, meta):
            continue
        ext = rel.suffix.lower()
        if meta.st_size and rel.name not in RECORDS and meta.st_nlink == 1:
            by_size[meta.st_size].append(rel)
        if rel.parts[0] == names["assets"] and ext in ASSET_EXTS:
            assets[rel.stem.casefold()].append(rel)
        dst = _suggest(rel, form, names)
        if dst == rel:
            continue
        if dst:
            if rel.name in RECORDS or ext not in {".txt", ".md", *SUBTITLES} or meta.st_nlink != 1:
                if os.path.lexists(root / dst):
                    conflicts.append(f"需核对双份记录：{rel.as_posix()} 与 {dst.as_posix()}")
                hold(rel, "配置、回执、页面、链接或媒体须手动核对", dst)
            elif form == "drama" and EPISODE.fullmatch(dst.parent.name) and not (root / dst.parent).is_dir():
                hold(rel, "未确认目标集，保留原位", dst)
            else:
                proposed[dst].append(rel)
        elif finding := _material_review(root, rel, kind, names, categories):
            hold(rel, *finding)
        elif (rel.parts[0] in {names["project"], names["shots"], names["script"], names["prompts"]}
              and (ext in SUBTITLES or ext in {".txt", ".md"} and PROMPT.search(rel.stem))):
            hold(rel, "核对所属集和工作包内部引用")
        elif form == "drama" and rel.parts[0] in (names["script"], names["prompts"], names["shots"],
                                                   names["performance"]) and len(rel.parts) == 2:
            hold(rel, "未归入第N集")
    if form == "short":
        try:
            state_io.short_master(root)
        except ValueError as exc:
            conflicts.append(str(exc))
    for group in assets.values():
        if len(group) > 1 and len({digest(p) for p in group}) > 1:
            conflicts.append("同一素材名对应不同内容：" + "、".join(p.as_posix() for p in group))
    for size, group in by_size.items():
        if len(group) < 2:
            continue
        same = defaultdict(list)
        for rel in group:
            same[digest(rel)].append(rel)
        for sha, paths in same.items():
            if len(paths) > 1:
                duplicates.append(_duplicate(paths, names, sha, size))

    protected = _protected(root, files, [src for group in proposed.values() for src in group], Path(names["shots"]))
    for dst, sources in proposed.items():
        if len(sources) != 1:
            conflicts.append(f"多份稿件指向 {dst.as_posix()}：" + "、".join(p.as_posix() for p in sources))
            continue
        src = sources[0]
        exists = os.path.lexists(root / dst)
        if exists and (dst not in files or digest(dst) != digest(src)):
            conflicts.append(f"同名冲突：{src.as_posix()} 与 {dst.as_posix()}")
        elif src in protected:
            hold(src, protected[src], dst)
        elif not files[src].st_size or commerce:
            hold(src, "空文件或带货工程，需核对用途", dst)
        else:
            moves.append({"source": src.as_posix(), "target": dst.as_posix(), "sha256": digest(src),
                          "action": "archive" if exists else "move"})
    details = {}
    if refs:
        complete = dict(_walk(root, conflicts, audit=True))
        audit = project_references.inspect(root, complete, names)
        conflicts.extend(audit["errors"])
        all_sizes = defaultdict(list)
        for rel, meta in complete.items():
            if meta.st_size and meta.st_nlink == 1 and rel.name not in RECORDS:
                all_sizes[meta.st_size].append(rel)
        inventory = []
        for size, group in all_sizes.items():
            if len(group) < 2:
                continue
            same = defaultdict(list)
            for rel in group:
                same[digest(rel)].append(rel)
            inventory.extend(_duplicate(paths, names, sha, size) for sha, paths in same.items() if len(paths) > 1)
        details.update(references=audit, duplicate_inventory=inventory)
    return {**details, "ok": not conflicts, "form": form, "scanned": len(files), "moves": moves, "review": review,
            "misplaced": misplaced, "duplicates": duplicates, "conflicts": conflicts, "applied": False}


def _move(src, dst):
    """同卷、目标独占，拒绝 rename 在 POSIX 上覆盖已有文件。"""
    if os.name == "nt":
        src.rename(dst)
    else:
        os.link(src, dst, follow_symlinks=False)
        src.unlink()


def _ordinary(root, path):
    current = root
    for name in path.relative_to(root).parts:
        current /= name
        if _link(current):
            raise ValueError(f"路径包含链接，停止整理：{current}")


def organize(root, names, report):
    """内部计划即时执行，不导入外部计划。先写回执，失败时反向归还本批已移动的原件。"""
    if not report["ok"] or not report["moves"]:
        return
    batch = root / names["project"] / "history" / ("文件整理-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
    _ordinary(root, batch)
    actions = []
    for item in report["moves"]:
        src, target = root / item["source"], root / item["target"]
        _ordinary(root, src)
        _ordinary(root, target)
        dst = target
        if item["action"] == "archive":
            dst = batch / "重复" / item["source"]
            if sha256_file(target) != item["sha256"]:
                raise ValueError(f"目标内容已变：{target}")
        if os.path.lexists(dst) or src.stat().st_nlink != 1 or sha256_file(src) != item["sha256"]:
            raise ValueError(f"源或目标已变：{src}")
        actions.append((src, dst, item["sha256"]))
    batch.mkdir(parents=True, exist_ok=False)
    receipt = batch / "移动记录.json"
    log = {"state": "planned", "moves": [{"source": s.relative_to(root).as_posix(),
           "target": d.relative_to(root).as_posix(), "sha256": sha} for s, d, sha in actions]}
    state_io.write_json(receipt, log)
    done = []
    try:
        for src, dst, sha in actions:
            dst.parent.mkdir(parents=True, exist_ok=True)
            _move(src, dst)
            done.append((src, dst, sha))
            if sha256_file(dst) != sha:
                raise ValueError(f"整理后校验失败：{dst}")
        state_io.write_json(receipt, dict(log, state="verified"))
        history_index.record_moves(root, actions, batch=batch.name, action="organize")
    except (OSError, ValueError) as exc:
        for src, dst, sha in reversed(done):
            if not os.path.lexists(src) and dst.is_file() and sha256_file(dst) == sha:
                _move(dst, src)
        state_io.write_json(receipt, dict(log, state="rolled_back"))
        raise ValueError(f"整理中断，请按记录核对：{receipt}，{exc}") from exc
    report.update(applied=True, receipt=receipt.relative_to(root).as_posix())


def summary(report):
    result = [f"盘点 {report['scanned']} 件，归类 {len(report['moves'])} 件，内容相同 {len(report['duplicates'])} 组，"
              f"待核对 {len(report['review'])} 件，冲突 {len(report['conflicts'])} 项"]
    for row in report["moves"]:
        action = "重复件移入历史，保留" if row["action"] == "archive" else "归类"
        result.append(f"[{action}] {row['source']} → {row['target']}")
    for row in report.get("duplicate_inventory", report["duplicates"]):
        result.append(f"[{row['kind']}] " + "、".join(row["paths"]))
    if audit := report.get("references"):
        result.append(f"引用检查 {audit['checked']} 处，历史定位 {len(audit['resolved'])} 处，"
                      f"异常 {len(audit['errors'])} 处")
    for row in report["review"]:
        target = " → " + row["target"] if row["target"] else ""
        result.append(f"[待核对] {row['path']}{target}（{row['reason']}）")
    result.extend("[冲突] " + message for message in report["conflicts"])
    if report["applied"]:
        result.append("已核对移动前后 SHA-256，记录见 " + report["receipt"])
    elif not report["ok"]:
        result.append("有冲突，未移动任何文件。")
    else:
        result.append("未移动文件。核对计划并关闭写入程序后，可用 --apply 执行归类项。")
    return "\n".join(result)
