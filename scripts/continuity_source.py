"""连续性台账与分镜 JSON 的绑定。只读取工作室发现的项目内分镜，绝不按账内路径打开文件。"""
import hashlib
import json
import re
import stat
from pathlib import Path

if __package__:
    from . import generation_trace, state_io, studio
else:
    import generation_trace
    import state_io
    import studio

FILENAME = "_continuity.json"


def _regular(path, *, directory=False):
    """不跟随文件链接、目录联接和硬链接。只有确实不存在时才返回 False。"""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or (not stat.S_ISDIR(info.st_mode) if directory
                else not stat.S_ISREG(info.st_mode) or info.st_nlink != 1)):
        raise ValueError("连续性台账和分镜须在项目内，拒绝链接、联接点和特殊文件")
    return True


def project_file(root, name):
    """项目级文件下移后，父目录也须满足连续性检查的链接限制。"""
    path = state_io.project_path(root, name)
    if path.parent != root:
        _regular(path.parent, directory=True)
    return path


def _boards(root, unit, cfg):
    folders = [unit["sbd"]]
    if cfg["form"] == "short" and studio.detect_layout(root, cfg) == "v2":
        folders.append(root / "07_分镜")
    for folder in folders:
        current = root
        for part in folder.relative_to(root).parts:
            current /= part
            if not _regular(current, directory=True):
                break
        else:
            # storyboard_jsons 过滤了断开的链接，提前发现以免静默漏镜。
            for p in folder.glob("*.json"):
                if p.name not in studio.NON_STORYBOARD_JSON:
                    _regular(p)
            yield from sorted(studio.storyboard_jsons(folder),
                              key=lambda p: [int(t) if t.isdecimal() else t.casefold()
                                             for t in re.split(r"(\d+)", p.name)])


def _source(row):
    if not isinstance(row, dict) or type(row.get("shot_number")) not in (str, int):
        raise ValueError("缺少有效的 shot_number")
    shot = str(row["shot_number"]).strip()
    scene = row.get("scene_id", "")
    generation_trace.check_text(shot)
    generation_trace.check_text(scene)
    if not shot or re.search(r"[/\\\x00-\x1f]", shot) or re.search(r"[\x00-\x1f]", scene):
        raise ValueError("镜号或 scene_id 格式无效")
    fields = {"scene_id": scene, "prompt_text": row.get("prompt_text")}
    if "video_prompt" in row:
        fields["video_prompt"] = row["video_prompt"]
    for key in ("prompt_text", "video_prompt"):
        if key in fields:
            generation_trace.check_text(fields[key])
            if not fields[key].strip():
                raise ValueError(f"{key} 不能为空")
    content = json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return shot, scene.strip(), hashlib.sha256(content.encode("utf-8")).hexdigest()


def _inventory(root):
    """按集号、分镜文件自然序和 shots 数组原顺序建立索引。"""
    _regular(project_file(root, studio.STUDIO_NAME))
    try:
        cfg = studio.load_config(root)
    except studio.ConfigError as exc:
        raise ValueError("无法识别项目配置，请检查 studio.json") from exc
    if cfg["form"] not in ("short", "drama"):
        raise ValueError("连续性台账仅支持短剧和短视频项目")
    if studio.detect_layout(root, cfg) == "v3":
        names = studio.resolve_layout(root, cfg)
        for key in ("script", "shots", "prompts"):
            _regular(root / names[key], directory=True)
    known = {}
    for unit in studio.units(root, cfg):
        label = unit["label"]
        for path in _boards(root, unit, cfg):
            name = path.relative_to(root).as_posix()
            if (generation_trace.relative_path(name) != name or not _regular(path)
                    or not path.resolve(strict=True).is_relative_to(root)):
                raise ValueError("分镜缺失或越界")
            try:
                board = generation_trace._json(path, board=True)
            except ValueError as exc:
                raise ValueError(f"{name} 不是有效分镜 JSON，请核对编码、重复键及数字") from exc
            rows = board.get("shots") if isinstance(board, dict) else None
            if not isinstance(rows, list) or not rows:
                raise ValueError(f"{name} 缺少非空 shots 数组")
            for i, row in enumerate(rows, 1):
                try:
                    shot, scene, digest = _source(row)
                except ValueError as exc:
                    raise ValueError(f"{name} 第 {i} 条分镜无效，核对镜号、场次和提示词") from exc
                if (label, shot) in known:
                    raise ValueError(f"{label} 镜号重复：{shot}，请核对本集所有分镜文件")
                known[label, shot] = {"source": name, "source_sha256": digest, "scene": scene}
    return known


def _finding(rule, msg, fix, *, level="FAIL", file=FILENAME, key=None):
    result = {"level": level, "rule": rule, "file": file, "line": 0, "msg": msg, "fix": fix}
    if key:
        result["shot"] = "/".join(key)
    return result


def _compare(known, data):
    current = {(row["unit"], row["shot"]): row for row in data["shots"]}
    if len(current) != len(data["shots"]):
        return [_finding("CS1", "台账中同集镜号重复", "每一集的每个镜号只能登记一次")]
    if not known and not any("source" in row or "source_sha256" in row for row in current.values()):
        return []  # 纯手工台账，没有可绑定的分镜 JSON。
    findings = []
    for key, source in known.items():
        tag = f"{key[0]} 镜 {key[1]}"
        row = current.get(key)
        if row is None:
            findings.append(_finding("CS2", f"{tag} 为新增分镜，台账未登记",
                                     "按分镜顺序补登记状态，复核该镜后执行 refresh", file=source["source"], key=key))
        elif row.get("source") != source["source"]:
            findings.append(_finding("CS3", f"{tag} 来源缺失或与当前分镜不符",
                                     "对照项目分镜修正来源，复核该镜后执行 refresh", file=source["source"], key=key))
        elif source["scene"] and row["scene"] != source["scene"]:
            findings.append(_finding("CS5", f"{tag} 的场次与 scene_id 不符",
                                     "先复核并修正 scene，再对该镜执行 refresh", file=source["source"], key=key))
        elif row.get("source_sha256") != source["source_sha256"]:
            findings.append(_finding("CS4", f"{tag} 提示词或场次已变化，连续性状态待复核",
                                     "对照当前分镜复核入镜、出镜和状态变化，再对该镜执行 refresh",
                                     file=source["source"], key=key))
    for unit, shot in current:
        if (unit, shot) not in known:
            findings.append(_finding("CS2", f"{unit} 镜 {shot} 已无对应分镜",
                                     "恢复分镜或复核后移除失效登记", key=(unit, shot)))
    if current.keys() == known.keys() and list(current) != list(known):
        findings.append(_finding("CS6", "台账顺序与当前分镜顺序不一致", "按集号、分镜文件自然序及 shots 原顺序复核"))
    return findings


def check_sources(root, data):
    try:
        return _compare(_inventory(Path(root).resolve(strict=True)), data)
    except ValueError as exc:
        return [_finding("CS1", str(exc), "修复项目分镜或配置，再核对连续性台账")]
    except (OSError, RuntimeError):
        return [_finding("CS1", "无法读取项目分镜", "检查文件、链接和读取权限")]


def register_init(subparsers):
    for name, help_text in (("init", "按项目分镜创建连续性模板，已有台账不覆盖"),
                            ("refresh", "人工复核后更新指定镜的来源指纹")):
        parser = subparsers.add_parser(name, help=help_text)
        parser.add_argument("root", type=Path)
        parser.add_argument("--json", action="store_true")
        if name == "refresh":
            parser.add_argument("--unit", required=True, help="如 第1集 或 本片")
            parser.add_argument("--shot", required=True, help="分镜 shot_number")
            parser.add_argument("--reviewed", action="store_true", help="确认已复核本镜状态和相邻镜衔接")


def _target(root):
    root = Path(root).resolve(strict=True)
    path = project_file(root, FILENAME)
    _regular(path)
    _regular(path.with_name(f".{FILENAME}.lock"))
    return root, path


def init(args):
    if __package__:
        from .continuity import validate
    else:
        from continuity import validate
    root, path = _target(args.root)
    if _regular(path):
        raise ValueError("已有 _continuity.json，拒绝覆盖")
    known = _inventory(root)
    if not known:
        raise ValueError("项目中未发现可绑定的分镜 JSON，请先填写 shots 和 shot_number")
    shots = [{"unit": unit, "shot": shot, **source, "scene": source["scene"] or "待填",
              "track": "main", "entry": {}, "events": {}, "exit": {}, "jumps": {}}
             for (unit, shot), source in known.items()]
    data = validate({"version": 1, "shots": shots})
    with state_io.write_lock(path):
        if _regular(path):
            raise ValueError("已有 _continuity.json，拒绝覆盖")
        state_io.write_json(path, data)
    return {"ok": True, "ready": False, "created": len(shots), "pending": len(shots),
            "findings": [_finding("CS1", f"已建模板，{len(shots)} 镜待填写",
                                  "补齐场次、入镜与出镜状态，再执行 check", level="WARN",
                                  file=path.relative_to(root).as_posix())]}


def refresh(args):
    if __package__:
        from .continuity import load
    else:
        from continuity import load
    if not args.reviewed:
        raise ValueError("请先复核本镜状态与相邻镜衔接，确认后加 --reviewed")
    root, path = _target(args.root)
    key = args.unit, args.shot
    with state_io.write_lock(path):
        if not _regular(path):
            raise ValueError("找不到连续性台账")
        data = load(root)
        known = _inventory(root)
        rows = [row for row in data["shots"] if (row["unit"], row["shot"]) == key]
        if len(rows) != 1 or key not in known:
            raise ValueError("所选集与镜号须在台账和分镜中各出现一次")
        row, source = rows[0], known[key]
        if row.get("source", source["source"]) != source["source"]:
            raise ValueError("来源文件不匹配，请先手工复核并修正 source")
        if source["scene"] and source["scene"] != row["scene"]:
            raise ValueError("场次已变化，请先复核并修改本镜 scene")
        if not row["entry"] or not row["exit"] or row["scene"] == "待填":
            raise ValueError("请先补齐本镜场次和入镜、出镜状态")
        changed = row.get("source_sha256") != source["source_sha256"]
        if changed:
            row.update(source=source["source"], source_sha256=source["source_sha256"])
            if any(f["rule"] in {"CS1", "CS2", "CS6"} for f in _compare(known, data)):
                raise ValueError("台账与分镜的镜号或顺序不一致，先对齐后再复核")
            state_io.write_json(path, data)
    return {"ok": True, "unit": args.unit, "shot": args.shot, "updated": int(changed), "findings": []}
