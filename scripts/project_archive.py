"""项目原位封存和废弃文件隔离。历史批次只由 studio archive 建立、核验与恢复。"""
import hashlib
import json
import os
import re
from pathlib import Path

if __package__:
    from . import archive_history, generation_trace, history_index, project_files, project_references, state_io
else:
    import archive_history
    import generation_trace
    import history_index
    import project_files
    import project_references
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
            or record.get("kind") not in ("project", "files", "isolate") or record.get("state") not in STATES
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


def _unit(rel):
    unit = Path(rel.parts[0])
    if unit.name not in {"04_分镜", "07_分镜"}:
        raise ValueError("隔离仅接受已退役的分镜或整片")
    if unit.name == "07_分镜":
        if len(rel.parts) < 3 or not project_files.EPISODE.fullmatch(rel.parts[1]):
            raise ValueError("请明确指定所属集")
        unit /= rel.parts[1]
    if not (rel.is_relative_to(unit / "历史版本") or rel.parent in (unit / "视频段", unit / "成片")):
        raise ValueError("请指定本集或本片的历史版本、视频段或成片文件")
    return unit


def _retired(root, names, rel, existing=None):
    """只接受已登记的历史版本，或旧项目中有后续成功回执的同镜旧件。"""
    if __package__:
        from . import task_ledger, versions
    else:
        import task_ledger
        import versions
    unit = _unit(rel)
    if rel.parts[0] != names["shots"] or rel.suffix.lower() not in versions.MEDIA:
        raise ValueError("隔离位置或类型无效")
    actual = generation_trace.hash_file(root, (existing or rel).as_posix())
    data = versions.read(root / unit)
    if data and data.get("mode") == "commerce":
        if __package__:
            from . import commerce_versions
        else:
            import commerce_versions
        data = commerce_versions.manifest(root)
    if data and any(Path(row["path"]) in (rel, existing) for row in [*data["shots"].values(), data["film"]]):
        raise ValueError("当前版本不能隔离")
    if rel.is_relative_to(unit / "历史版本"):
        old = [row for row in (data or {}).get("history", []) if Path(row["path"]) == rel]
        if len(old) != 1 or actual != old[0]["sha256"]:
            raise ValueError("清单无此历史版本或摘要变化，拒绝隔离")
        return
    rows, bad = task_ledger.history(root)
    candidates = [r for r in rows if r["status"] == "success" and Path(r["artifact"]) == rel
                  and r["artifact_sha256"] == actual]
    if bad or len(candidates) != 1:
        raise ValueError("旧件须与唯一成功回执的原路径和摘要一致")
    old = candidates[0]
    latest = task_ledger.snapshot(root).latest
    current = latest[old["unit"], old["shot"]]
    if (current["status"] != "success" or current["attempt"] <= old["attempt"]
            or any(Path(row["artifact"]) in (rel, existing) for row in latest.values())
            or generation_trace.hash_file(root, versions.artifact_path(root, current)) != current["artifact_sha256"]):
        raise ValueError("尚未核对到本镜后续成功的实际产物，不能登记为旧件")


def _locate(root, names, requested):
    """补登旧项目已发生的手工移动，拒绝原址仍在、跨集、重复登记及内容替换。"""
    items, seen = [], set()
    rows = history_index.entries(root)
    for pair in requested:
        src, sep, dst = pair.partition("=")
        if not sep:
            raise ValueError("请用 原路径=现路径 补录手动隔离位置")
        before = Path(generation_trace.relative_path(src))
        now = Path(generation_trace.relative_path(dst))
        project_files._ordinary(root, root / before)
        project_files._ordinary(root, root / now)
        if (not now.is_relative_to(_unit(before) / "废弃") or os.path.lexists(root / before)
                or before in seen or now in seen or not (root / now).is_file()
                or (root / now).stat().st_nlink != 1):
            raise ValueError("旧址须空缺，现址须为同一单元废弃区独立文件，且不能重复")
        seen.update((before, now))
        _retired(root, names, before, now)
        item = _item(root, now)
        if any(Path(row["source"]) == before and row["sha256"] == item["sha256"] for row in rows):
            raise ValueError("此旧址已有移动记录，请核对历史位置索引")
        items.append(dict(item, path=before.as_posix(), stored=now.as_posix()))
    return items


def _sources(root, names, requested, isolate=False):
    conflicts = []
    files = {}
    for rel, meta in project_files._walk(root, conflicts, include_discarded=True, audit=isolate):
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
        index = history_index.location(root)
        if index.exists():
            history_index.entries(root)
            files[index.relative_to(root)] = index.stat()
        return [rel for rel in files if ".studio" not in rel.parts and not (
            "审核" in rel.parts and rel.suffix.lower() in {".html", ".htm"})]
    # Windows 的 Path 比较不区分大小写。后续分类始终使用磁盘实际文件名。
    actual = {rel: rel for rel in files}
    paths = [Path(generation_trace.relative_path(name)) for name in requested]
    paths = [actual.get(p, p) for p in paths]
    if len(set(paths)) != len(paths):
        raise ValueError("请勿重复指定同一文件")
    if isolate:
        for rel in paths:
            if rel not in files or files[rel].st_nlink != 1:
                raise ValueError(f"不可隔离：{rel}。须是独立的旧版本文件")
            _retired(root, names, rel)
        report = project_references.inspect(root, files, names, protect=set(paths))
        if report["errors"]:
            raise ValueError("隔离前请核对引用：" + "；".join(report["errors"][:5]))
        return paths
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
    if record["kind"] == "isolate":
        unit = _unit(rel)
        if "stored" in item:
            stored = root / generation_trace.relative_path(item["stored"])
            if not stored.is_relative_to(root / unit / "废弃"):
                raise ValueError("手动隔离位置越出本单元废弃目录")
        else:
            base = unit / "历史版本" if rel.is_relative_to(unit / "历史版本") else unit
            stored = root / unit / "废弃" / record["id"] / rel.relative_to(base)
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
        if record["kind"] in ("files", "isolate"):
            if record["kind"] == "files" and not _eligible(source.relative_to(root), names):
                raise ValueError("归档清单指向受保护的位置")
            if record["state"] == "archived" or (
                    record["state"] in ("planned", "restoring") and stored.exists()):
                current = stored
                if restoring:
                    if os.path.lexists(source):
                        errors.append(f"恢复位置已占用：{item['path']}")
                    moves.append((stored, source, item))
        if not current.is_file() or (record["kind"] != "project" and current.stat().st_nlink != 1):
            errors.append(f"原件缺失或类型异常：{item['path']}")
        elif (_item(root, current.relative_to(root))["sha256"] != item["sha256"]
              and not (record["kind"] == "project" and current.name == "_review_ledger.jsonl"
                       and _review_append(root, current, item))):
            errors.append(f"文件内容变化：{item['path']}")
    if errors:
        raise ValueError("；".join(errors))
    return moves


def _refresh(root):
    if __package__:
        from . import dual_review
    else:
        import dual_review
    dual_review.refresh_history(root)


def _transfer(root, record, moves, restoring):
    path = _receipt(root, record["id"])
    if not restoring:
        path.parent.mkdir(parents=True, exist_ok=False)
    old = record.get("state", "rolled_back")
    moved, indexed = [], False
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
            moved.append((src, dst, item["sha256"]))
        if moved:
            action = "restore" if restoring else record["kind"]
            history_index.record_moves(root, moved, batch=record["id"], action=action)
            indexed = True
            if record["kind"] == "isolate":
                _refresh(root)
        _write(path, record, "restored" if restoring else "archived")
    except Exception:
        # 目标独占。中断时保留原清单，--restore 能按每一件实际所在位置复原。
        rollback = [(dst, src, sha) for src, dst, sha in reversed(moved)]
        for src, dst, sha in rollback:
            project_files._ordinary(root, src)
            project_files._ordinary(root, dst)
            if generation_trace.hash_file(root, src.relative_to(root).as_posix()) != sha:
                raise ValueError("回退前文件摘要已变化，保留现场")
            project_files._move(src, dst)
        if indexed:
            history_index.record_moves(root, rollback, batch=record["id"], action="rollback")
        _write(path, record, old)
        if indexed and record["kind"] == "isolate":
            _refresh(root)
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
            if record["kind"] != "project":
                require_open(root)
        moves = _verify(root, names, record, restoring)
    else:
        isolate = getattr(args, "isolate", None)
        locate = getattr(args, "locate", None)
        if sum(map(bool, (args.project, args.file, isolate, locate))) != 1:
            raise ValueError("请明确指定整项目或至少一个文件")
        require_open(root)
        for previous in records(root):
            if previous["state"] in {"planned", "restoring"}:
                raise ValueError(f"上次操作中断，请先核对并恢复批次 {previous['id']}")
        generation_trace.check_text(args.reason)
        if locate:
            items = _locate(root, names, locate)
            record = {"schema": 1, "id": archive_history.now_stamp(), "reason": args.reason,
                      "kind": "isolate", "items": items}
            if args.apply:
                path = _receipt(root, record["id"])
                path.parent.mkdir(parents=True, exist_ok=False)
                _write(path, record, "planned")
                try:
                    history_index.record_moves(root, [(i["path"], i["stored"], i["sha256"]) for i in items],
                                               batch=record["id"], action="locate")
                except (ValueError, OSError):
                    _write(path, record, "rolled_back")
                    raise
                _write(path, record, "archived")
                _refresh(root)
            record.setdefault("state", "preview")
            return {**_summary(record), "verified": True, "restore": False, "in_place": False,
                    "located": [{"from": i["path"], "to": i["stored"]} for i in items], "moves": []}
        paths = _sources(root, names, args.file or isolate, bool(isolate))
        if not paths:
            raise ValueError("没有可归档的普通文件")
        record = {"schema": 1, "id": archive_history.now_stamp(),
                  "reason": args.reason, "kind": "project" if args.project else "isolate" if isolate else "files",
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
    new_batch = args.project or args.file or getattr(args, "isolate", None) or getattr(args, "locate", None)
    if new_batch:
        check_tasks()
    if args.apply:
        # 与新任务登记共用同一把锁，封存和提交不能交错。锁留在管理区或沿用旧账本位置。
        ledger = state_io.project_path(root, "_tasks.jsonl")
        project_files._ordinary(root, ledger)
        project_files._ordinary(root, ledger.with_name("." + ledger.name + ".lock"))
        with state_io.write_lock(ledger):
            if new_batch:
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
    if result.get("located"):
        label = "已补录" if result["applied"] else "补录预览，尚未执行"
    lines = [f"{label} · {result['id']} · {result['count']} 件"]
    if result["in_place"]:
        lines.append("整项目原位保留，审核入口不变。封存清单不是媒体备份。")
    lines.extend(f"补录位置（不移动原件） {m['from']} → {m['to']}" for m in result.get("located", []))
    lines.extend(f"{m['from']} → {m['to']}" for m in result["moves"])
    return "\n".join(lines)
