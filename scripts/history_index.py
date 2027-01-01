"""工程内的移动记录。只追溯历史证据，不能替代当前版本的原址、摘要校验。"""
import hashlib
import json
import os
from pathlib import Path

if __package__:
    from . import archive_history, generation_trace, state_io
else:
    import archive_history
    import generation_trace
    import state_io


def location(root):
    path = archive_history.history_root(Path(root)) / "历史位置索引.json"
    for item in (path, path.with_name("." + path.name + ".lock")):
        if item.is_symlink() or os.path.lexists(item) and (
                not item.is_file() or item.stat().st_nlink != 1):
            raise ValueError("历史位置索引和锁必须是独立文件")
    return path


def _path(root, path):
    value = Path(path)
    if value.is_absolute():
        value = value.relative_to(root)
    return generation_trace.relative_path(value.as_posix())


def _sum(rows):
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()


def _validate(row):
    if (not isinstance(row, dict) or set(row) != {"source", "target", "sha256", "batch", "action", "time"}
            or not all(isinstance(v, str) and v for v in row.values())
            or not generation_trace.HEX.fullmatch(row["sha256"])
            or Path(row["source"]) == Path(row["target"])):
        raise ValueError("历史位置索引存在无效记录")
    for field in ("source", "target"):
        generation_trace.relative_path(row[field])
    for field in ("action", "batch", "time"):
        generation_trace.check_text(row[field])


def entries(root):
    path = location(root)
    if not path.exists():
        return []
    data = state_io.strict_json(path.read_text("utf-8-sig"))
    if (not isinstance(data, dict) or data.get("schema") != 1 or not isinstance(data.get("moves"), list)
            or data.get("checksum") != _sum(data["moves"])):
        raise ValueError("历史位置索引损坏或已修改")
    for row in data["moves"]:
        _validate(row)
    return data["moves"]


def record_move(root, src, dst, sha256, batch=None, action="move"):
    return record_moves(root, [(src, dst, sha256)], batch, action)


def record_moves(root, moves, batch=None, action="move"):
    """移动者负责独占目标及失败回退。收齐本批后再一次性原子更新。"""
    path = location(root)
    stamp = archive_history.now_stamp()
    batch = batch or stamp
    pending = []
    for src, dst, digest in moves:
        row = {"source": _path(root, src), "target": _path(root, dst), "sha256": digest,
               "batch": batch, "action": action, "time": stamp}
        _validate(row)
        pending.append(row)
    if not pending:
        raise ValueError("没有待登记的位置变化")
    path.parent.mkdir(parents=True, exist_ok=True)
    with state_io.write_lock(path):
        rows = entries(root)
        for row in pending:
            if generation_trace.hash_file(root, row["target"]) != row["sha256"]:
                raise ValueError("移动后摘要不一致，未登记历史位置")
        rows.extend(pending)
        related = state_io.project_path(Path(root), "_eval") / "media"
        refresh = os.path.lexists(related)
        if refresh:
            if __package__:
                from . import media_report
            else:
                import media_report
            changes = [(row["source"], row["target"], row["sha256"]) for row in pending]
            media_report.relocate(root, changes)
        try:
            state_io.write_json(path, {"schema": 1, "moves": rows, "checksum": _sum(rows)})
        except Exception:
            if refresh:
                media_report.relocate(root, [(b, a, sha) for a, b, sha in reversed(changes)])
            raise
    return batch


def resolve(root, path, sha256=None, *, _rows=None, _cache=None):
    """严格依次重放同一摘要的位置变化。恢复是反向事件，不能递归套用旧映射。"""
    original = _path(root, path)
    if sha256 is not None and (not isinstance(sha256, str) or not generation_trace.HEX.fullmatch(sha256)):
        raise ValueError("历史引用的 SHA-256 格式无效")
    rows = entries(root) if _rows is None else _rows
    current = {}
    for row in rows:
        digest = row["sha256"]
        if sha256 is not None and digest != sha256:
            continue
        if Path(row["source"]) == Path(current.get(digest, original)):
            current[digest] = row["target"]
    if not current:
        actual = generation_trace.hash_file(root, original, _cache=_cache)
        if sha256 is not None and actual != sha256:
            raise ValueError("引用文件摘要变化")
        return original
    if len(current) != 1:
        raise ValueError("同一位置曾有多个版本，须指定 SHA-256")
    expected, target = next(iter(current.items()))
    if sha256 is None and Path(target) != Path(original) and os.path.lexists(Path(root) / original):
        raise ValueError("旧址已复用，须指定 SHA-256")
    if generation_trace.hash_file(root, target, _cache=_cache) != expected:
        raise ValueError("历史文件摘要变化")
    return target
