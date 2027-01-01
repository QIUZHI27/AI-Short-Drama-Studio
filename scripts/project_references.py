"""只读盘点本地引用。活动链接必须直达，历史回执按原路径和摘要定位。"""
import os
import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

if __package__:
    from . import archive_history, check_refs, generation_trace, history_index, state_io
else:
    import archive_history
    import check_refs
    import generation_trace
    import history_index
    import state_io


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if value and key in {"href", "src", "poster", "data-src"}:
                self.links.append((value, self.getpos()[0]))


_FILE = re.compile(r".+\.(?:mp4|mov|mkv|avi|webm|m4v|png|jpe?g|gif|webp|bmp|wav|mp3|m4a|"
                   r"aac|flac|ogg|jsonl?|html?|md|txt|pdf|docx?|xlsx?|srt|vtt|ass|csv|xml|yaml)$", re.I)
_PATH_KEYS = {"path", "artifact", "file", "spec_path", "prompt_source", "workflow_file",
              "prompt_file", "first_frame", "last_frame", "src", "href"}
_HISTORY = {"history", "历史版本", "废弃", "_pruned", "备份", "归档", "历史", "_archive"}


def _fields(obj, historical=False, field="", key="", parent=None):
    if isinstance(obj, list):
        for i, row in enumerate(obj):
            yield from _fields(row, historical, f"{field}[{i}]", key, {})
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if k == "versions" and isinstance(v, list):
                for i, version in enumerate(v):
                    old = (isinstance(version, dict) and "current" in obj
                           and version.get("version") not in (obj["current"], obj.get("adopted")))
                    yield from _fields(version, historical or old, f"{field}.{k}[{i}]")
            else:
                yield from _fields(v, historical or k == "history", f"{field}.{k}", k, obj)
    elif isinstance(obj, str) and obj and (key in _PATH_KEYS or _FILE.fullmatch(obj)):
        parent = parent or {}
        sha = parent.get(f"{key}_sha256")
        if key == "path":
            sha = parent.get("sha256", sha)
        if key == "file":
            sha = parent.get("artifact_sha256", parent.get("sha256", sha))
        if key == "review" and (obj.endswith("双轨审核.html") or "sku_id" in parent):
            sha = None  # 审核入口随当前版本重建，渲染回执的摘要只对初审页面生效。
        if key == "artifact" and "sha256" in parent:
            historical = historical or bool(parent.get("delivered"))
            sha = parent.get("sha256", sha)
        yield field, obj, sha, historical


def _snapshot(rel):
    """快照中的相对路径按原文件所在目录解释。"""
    parts = rel.parts
    if "history" in parts:
        i = parts.index("history") + 1
        if parts[i:i+1] in (("快照",), ("_pruned",)) and ".bak-" in rel.name:
            return Path(*parts[i+1:-1], rel.name.rsplit(".bak-", 1)[0])
    return rel


def _quality(rel):
    return len(rel.parts) >= 4 and rel.parts[-4:-2] == ("_eval", "media") and rel.name in {
        "index.html", "report.json"}


def _relative(root, origin, value, link):
    value = value.replace("\\", "/")
    if link or re.match(r"^[\w+-]+://", value):
        url = urlsplit(value)
        if url.scheme in {"https", "http", "mailto", "tel", "data", "blob"} or value.startswith("//"):
            return None
        if url.scheme or url.netloc:
            raise ValueError("不是项目内链接")
        value = unquote(url.path)
        if not value:
            return None
    path = Path(value)
    base = origin.parent
    if not link:
        if origin.name == ".gate-log.jsonl" and base.name == "审核":
            base = base.parent
        if (origin.name in {"_tasks.jsonl", "_review_ledger.jsonl", "当前版本清单.json"} or _quality(origin)
                or re.match(r"^\d\d_", value)):
            base = Path()
    if path.is_absolute() or path.drive or value.startswith("/"):
        raise ValueError("拒绝绝对路径")
    candidate = Path(os.path.abspath(root / base / path))
    if not candidate.is_relative_to(root):
        raise ValueError("引用越出作品目录")
    return generation_trace.relative_path(candidate.relative_to(root).as_posix())


def inspect(root, files, names, *, protect=None):
    errors, resolved, cache = [], [], {}
    checked, assets = 0, None
    try:
        rows = history_index.entries(root)
    except (OSError, ValueError, RecursionError):
        errors.append("无法读取或验证历史位置索引")
        rows = []
    snapshots = {}
    for rel in files:
        original = _snapshot(rel)
        if original != rel:
            snapshots.setdefault(original, []).append(rel)

    def check(rel, origin, field, value, sha=None, historical=False, link=False):
        nonlocal checked
        try:
            path = _relative(root, origin, value, link)
            if path is None:
                return
        except (ValueError, OSError):
            errors.append(f"{rel.as_posix()} {field} 含不安全或无效引用")
            return
        checked += 1
        if (protect and not historical and Path(path) in protect and not _quality(rel)
                and not (rel.name == "历史版本对比.html" and rel.parent.name == "审核")):
            errors.append(f"{rel.as_posix()} {field} 正在引用待隔离文件 {path}")
            return
        try:
            if link and value.endswith("/"):
                if not archive_history._check_dir(root, root / path).is_dir():
                    raise ValueError("目录缺失")
            elif historical:
                try:
                    target = history_index.resolve(root, path, sha, _rows=rows, _cache=cache)
                except ValueError:
                    # 旧稿指纹只能命中同一原路径的对应快照，不按文件名猜测。
                    target = next((p.as_posix() for p in snapshots.get(Path(path), ())
                                   if sha and generation_trace.hash_file(root, p.as_posix(), _cache=cache) == sha), None)
                    if not target:
                        raise
                if target != path:
                    resolved.append({"source": rel.as_posix(), "field": field, "from": path, "to": target})
            elif sha is not None:
                if generation_trace.hash_file(root, path, _cache=cache) != sha:
                    raise ValueError("摘要变化")
            else:
                generation_trace._file(root, path)
        except (ValueError, OSError) as exc:
            errors.append(f"{rel.as_posix()} {field} → {path}（{exc}）")

    for row in rows:
        check(Path("历史位置索引.json"), Path("当前版本清单.json"), row["batch"],
              row["source"], row["sha256"], True)
    for rel in files:
        origin = _snapshot(rel)
        ext = origin.suffix.lower()
        if ext not in {".json", ".jsonl", ".htm", ".html", ".md"}:
            continue
        if rel.name == "历史位置索引.json" or (rel.name == "记录.json" and "归档" in rel.parts):
            continue  # 归档记录描述当时的快照，按 archive --verify 逐批核对。
        if rel.name == "移动记录.json" and "history" in rel.parts:
            continue  # 逐条核对结果已载入历史位置索引。
        historical = bool(set(rel.parts) & _HISTORY or origin.name in {"_tasks.jsonl", "_review_ledger.jsonl"}
                          or origin.name.startswith("render-") or "审核记录" in rel.parts
                          or _quality(rel) and rel.name == "report.json")
        try:
            text = (root / rel).read_text("utf-8-sig")
            if ext in {".html", ".htm"}:
                parser = _Links()
                parser.feed(text)
                parser.close()
                for value, line in parser.links:
                    check(rel, origin, f"L{line}", value, historical=historical, link=True)
            elif ext == ".md":
                for match in re.finditer(r"\]\(\s*(?:<([^>]+)>|([^)]+))\s*\)", text):
                    check(rel, origin, f"L{text.count(chr(10), 0, match.start()) + 1}",
                          match[1] or match[2], historical=historical, link=True)
            else:
                items = enumerate(text.splitlines(), 1) if ext == ".jsonl" else [(1, text)]
                for line, raw in items:
                    if ext == ".jsonl" and not raw.strip():
                        continue
                    obj = state_io.strict_json(raw)
                    for field, value, sha, old in _fields(obj, historical):
                        check(rel, origin, f"L{line}{field}", value, sha, old)
            if (origin.parts[0] == names["shots"] and origin.name not in check_refs.NON_TEXT_NAMES
                    and ext in {".md", ".json"} and "审核" not in origin.parts):
                refs, lines, _ = check_refs.collect_refs([root / rel])
                if refs and assets is None:
                    assets = check_refs.collect_assets(root / names["assets"], project=root) or {}
                for name, sites in refs.items():
                    checked += 1
                    if name not in assets and any("待补" not in lines.get((p, i), "")
                                                 for p, nums in sites.items() for i in nums):
                        errors.append(f"{rel.as_posix()} → @{name} 缺少对应素材")
        except (ValueError, OSError, RecursionError):
            errors.append(f"{rel.as_posix()} 无法解析，请核对文件格式和编码")
    if generation_trace.files_changed(cache):
        errors.append("检查期间文件发生变化，请重新核对")
    return {"checked": checked, "resolved": resolved, "errors": errors, "ok": not errors}
