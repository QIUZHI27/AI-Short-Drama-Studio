"""项目原位封存和废弃文件隔离。历史批次只由 studio archive 建立、核验与恢复。"""
import hashlib
import json
import os
import re
from pathlib import Path

if __package__:
    from . import archive_history, generation_trace, project_files, state_io
else:
    import archive_history
    import generation_trace
    import project_files
    import state_io


ID = re.compile(r"\d{8}-\d{6}-\d{6}")
RECORD = "记录.json"
STATES = {"planned", "archived", "restoring", "restored", "rolled_back"}
DELIVERIES = {"视频段", "成片", "最终成片", "05_最终成片", "审核", "05_发布", "06_发布", "10_发布"}


def _base(root):
    return archive_history._check_dir(root, archive_history.history_root(root) / "归档")


def _receipt(root, batch):
    if not ID.fullmatch(batch):
        raise ValueError("归档编号无效，请用 --list 核对")
    folder = archive_history._check_dir(root, _base(root) / batch)
    path = folder / RECORD
    project_files._ordinary(root, path)
    if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
        raise ValueError("归档记录必须是独立文件")
    return path


def _checksum(record):
    data = {k: v for k, v in record.items() if k != "checksum"}
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _write(path, record, state):
    record["state"] = state
    record["checksum"] = _checksum(record)
    state_io.write_json(path, record)


def _read(root, batch):
    record = state_io.strict_json(_receipt(root, batch).read_text(encoding="utf-8-sig"))
    if (not isinstance(record, dict) or record.get("checksum") != _checksum(record)
            or record.get("id") != batch or record.get("schema") != 1
            or record.get("kind") not in ("project", "files") or record.get("state") not in STATES
            or not isinstance(record.get("items"), list) or not record["items"]):
        raise ValueError(f"归档记录损坏或已修改：{batch}")
    return record


def records(root):
    base = _base(root)
    if base.is_dir():
        for folder in sorted(base.iterdir(), reverse=True):
            if ID.fullmatch(folder.name):
                yield _read(root, folder.name)


def active(root):
    """只有整项目封存才暂停生产。读取状态不重新散列媒体。"""
    if not root.is_dir() or not state_io.project_folder(root):
        return None
    for record in records(root):
        if record["kind"] == "project" and record["state"] == "archived":
            return record["id"]
    return None


def require_open(root):
    batch = active(root)
    if batch:
        raise ValueError(f"项目已原位封存，可继续审片。恢复制作请先预览 archive --restore {batch}")


def _eligible(rel, names):
    parts = set(rel.parts[:-1])
    ext = rel.suffix.lower()
    if (parts & (DELIVERIES | project_files.PRIVATE | {names["project"], "history"})
            or any(p.startswith((".", "_")) for p in rel.parts)
            or rel.name.casefold() in project_files.CONTROL | {"脚本.md", "剧本.md", "尾帧.md"}
            or ext in {".json", ".jsonl", ".html", ".htm", ".lock", ".tmp"}):
        return False
    # 分镜下仅接受明确隔离的废弃件。其它工作区只允许原料或松散草稿。
    if rel.parts[0] == names["shots"]:
        return "废弃" in parts
    return (len(rel.parts) == 1 or rel.parts[0] in {names["assets"], names["inbox"]}
            or "废弃" in parts or rel.parts[0] == names["script"] and ext in {".txt", ".md"})


def _sources(root, names, requested):
    conflicts = []
    files = {}
    for rel, meta in project_files._walk(root, conflicts, include_discarded=True):
        if rel.name.casefold() in {"thumbs.db", "desktop.ini", ".ds_store"}:
            continue
        try:
            generation_trace.relative_path(rel.as_posix())
        except ValueError:
            continue  # 不读、不登记凭证和不安全路径
        files[rel] = meta
    if conflicts:
        raise ValueError("；".join(conflicts))
    if not requested:
        # 审片页和看板允许重建。JSON/JSONL 审核原始凭据及所有音视频仍参与核验。
        return [rel for rel in files if ".studio" not in rel.parts and not (
            "审核" in rel.parts and rel.suffix.lower() in {".html", ".htm"})]
    # Windows 的 Path 比较不区分大小写。后续分类始终使用磁盘实际文件名。
    actual = {rel: rel for rel in files}
    paths = [Path(generation_trace.relative_path(name)) for name in requested]
    paths = [actual.get(p, p) for p in paths]
    if len(set(paths)) != len(paths):
        raise ValueError("请勿重复指定同一文件")
    for rel in paths:
        if rel not in files or files[rel].st_nlink != 1 or not _eligible(rel, names):
            raise ValueError(f"不可归档：{rel}。仅限独立的废弃原料或草稿，保留片段、成片、审核及工作记录")
    protected = project_files._protected(root, files, paths, Path(names["shots"]))
    if protected:
        raise ValueError("；".join(f"{p}：{reason}，保留原位" for p, reason in protected.items()))
    return paths


def _item(root, rel):
    path = rel.as_posix()
    size = (root / rel).stat().st_size
    return {"path": path, "size": size, "sha256": generation_trace.hash_file(root, path)}


def _locations(root, record, item):
    rel = Path(generation_trace.relative_path(item["path"]))
    source = root / rel
    stored = _receipt(root, record["id"]).parent / "文件" / rel
    project_files._ordinary(root, source)
    project_files._ordinary(root, stored)
    return source, stored


def _review_append(root, path, item=None):
    """允许新审片结论，已有记录必须逐字节保留，新增行须可解析。"""
    if __package__:
        from . import review_ledger
    else:
        import review_ledger
    if path != review_ledger.ledger_path(root) or not path.is_file():
        return False
    if item:
        if path.stat().st_size <= item["size"]:
            return False
        with path.open("rb") as stream:
            if hashlib.sha256(stream.read(item["size"])).hexdigest() != item["sha256"]:
                return False
    _, bad = review_ledger.load_events(root)
    return not bad


def _verify(root, names, record, restoring):
    errors, moves = [], []
    if record["kind"] == "project":
        known = {row["path"] for row in record["items"]}
        for rel in _sources(root, names, None):
            if rel.as_posix() not in known and not (
                    rel.name == "_review_ledger.jsonl" and _review_append(root, root / rel)):
                errors.append(f"项目新增文件，请核对：{rel}")
    for item in record["items"]:
        source, stored = _locations(root, record, item)
        current = source
        if record["kind"] == "files":
            if not _eligible(source.relative_to(root), names):
                raise ValueError("归档清单指向受保护的位置")
            if record["state"] == "archived" or (
                    record["state"] in ("planned", "restoring") and stored.exists()):
                current = stored
                if restoring:
                    if os.path.lexists(source):
                        errors.append(f"恢复位置已占用：{item['path']}")
                    moves.append((stored, source, item))
        if not current.is_file() or (record["kind"] == "files" and current.stat().st_nlink != 1):
            errors.append(f"原件缺失或类型异常：{item['path']}")
        elif (_item(root, current.relative_to(root))["sha256"] != item["sha256"]
              and not (record["kind"] == "project" and current.name == "_review_ledger.jsonl"
                       and _review_append(root, current, item))):
            errors.append(f"文件内容变化：{item['path']}")
    if errors:
        raise ValueError("；".join(errors))
    return moves


def _transfer(root, record, moves, restoring):
    path = _receipt(root, record["id"])
    if not restoring:
        path.parent.mkdir(parents=True, exist_ok=False)
    old = record.get("state", "rolled_back")
    moved = []
    _write(path, record, "restoring" if restoring else "planned")
    try:
        for src, dst, item in moves:
            project_files._ordinary(root, src)
            project_files._ordinary(root, dst)
            if (os.path.lexists(dst) or src.stat().st_nlink != 1
                    or _item(root, src.relative_to(root))["sha256"] != item["sha256"]):
                raise ValueError(f"文件变化或目标已占用：{item['path']}")
            dst.parent.mkdir(parents=True, exist_ok=True)
            project_files._move(src, dst)
            moved.append((dst, src))
        _write(path, record, "restored" if restoring else "archived")
    except (ValueError, OSError):
        # 目标独占。中断时保留原清单，--restore 能按每一件实际所在位置复原。
        for src, dst in reversed(moved):
            project_files._ordinary(root, src)
            project_files._ordinary(root, dst)
            project_files._move(src, dst)
        _write(path, record, old)
        raise


def _summary(record):
    return {**{k: record[k] for k in ("id", "kind", "state", "reason")},
            "count": len(record["items"]), "bytes": sum(item["size"] for item in record["items"])}


def _run(root, names, args):
    if args.list:
        return {"records": [_summary(r) for r in records(root)]}
    restoring = args.restore is not None
    if args.verify is not None or restoring:
        record = _read(root, args.restore if restoring else args.verify)
        if restoring:
            if record["state"] not in {"archived", "planned", "restoring"}:
                raise ValueError("本批已恢复或已回退，不重复执行")
            if record["kind"] == "files":
                require_open(root)
        moves = _verify(root, names, record, restoring)
    else:
        if bool(args.project) == bool(args.file):
            raise ValueError("请明确指定整项目或至少一个文件")
        require_open(root)
        for previous in records(root):
            if previous["state"] in {"planned", "restoring"}:
                raise ValueError(f"上次操作中断，请先核对并恢复批次 {previous['id']}")
        generation_trace.check_text(args.reason)
        paths = _sources(root, names, args.file)
        if not paths:
            raise ValueError("没有可归档的普通文件")
        record = {"schema": 1, "id": archive_history.now_stamp(),
                  "reason": args.reason, "kind": "project" if args.project else "files",
                  "items": [_item(root, rel) for rel in paths]}
        moves = [] if args.project else [(*_locations(root, record, item), item) for item in record["items"]]
    if args.apply:
        _transfer(root, record, moves, restoring)
    record.setdefault("state", "preview")
    return {**_summary(record), "in_place": record["kind"] == "project",
            "verified": bool(args.verify or restoring), "restore": restoring,
            "moves": [{"from": a.relative_to(root).as_posix(), "to": b.relative_to(root).as_posix()}
                      for a, b, _ in moves]}


def run(root, names, args, check_tasks):
    if args.apply and (args.verify is not None or args.list):
        raise ValueError("列出和校验批次均为只读，请去掉 --apply")
    for key in (args.verify, args.restore):
        if key is not None and not ID.fullmatch(key):
            raise ValueError("请指定有效批次编号，可用 --list 核对")
    if args.project or args.file:
        check_tasks()
    if args.apply:
        # 与新任务登记共用同一把锁，封存和提交不能交错。锁留在管理区或沿用旧账本位置。
        ledger = state_io.project_path(root, "_tasks.jsonl")
        project_files._ordinary(root, ledger)
        project_files._ordinary(root, ledger.with_name("." + ledger.name + ".lock"))
        with state_io.write_lock(ledger):
            if args.project or args.file:
                check_tasks()
            result = _run(root, names, args)
    else:
        result = _run(root, names, args)
    return {"ok": True, "applied": args.apply, **result}


def describe(result):
    if "records" in result:
        return "\n".join(f"{r['id']} · {r['kind']} · {r['state']} · {r['count']} 件 · {r['reason']}"
                         for r in result["records"]) or "暂无归档记录"
    label = ("已恢复" if result["state"] == "restored" else "已归档") if result["applied"] else (
        "恢复预览，尚未执行" if result["restore"] else "校验通过" if result["verified"] else "归档预览，尚未执行")
    lines = [f"{label} · {result['id']} · {result['count']} 件"]
    if result["in_place"]:
        lines.append("整项目原位保留，审核入口不变。封存清单不是媒体备份。")
    lines.extend(f"{m['from']} → {m['to']}" for m in result["moves"])
    return "\n".join(lines)
