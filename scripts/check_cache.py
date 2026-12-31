"""studio check 的可选本地缓存。只存摘要与数字，不持久化文件名、正文或原始输出。"""
import hashlib
import json
import os
import re
import stat
import sys
from concurrent.futures import ThreadPoolExecutor
from functools import cache
from pathlib import Path

if __package__:
    from . import check_refs, input_freeze, state_io
else:
    import check_refs
    import input_freeze
    import state_io

HERE = Path(__file__).resolve().parent
FILENAME = "check-cache.json"
VERSION = 1
LIMIT = 8 << 20
HEX = re.compile("[a-f0-9]{64}")
ERRORS = (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError)
# 只开放已核对读取范围及输出结构的四种命令。即使文件没变，规则改动也须使旧结果失效。
RULES = {
    "validate_storyboard.py": ("lint_prompt.py", "short_plan.py", "check_worker.py"),
    "check_script.py": ("check_worker.py",),
    "lint_prompt.py": ("short_plan.py", "check_worker.py"),
    "check_refs.py": (),
}


def _digest(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=True, allow_nan=False,
                                     separators=(",", ":")).encode("ascii")).hexdigest()


def _reference_digest(raw, suffix):
    """只复用零诊断的引用检查。其结果仅取决于素材库存和各文件的引用名集合。

    引用位置、待补标记、行文只影响断链的分类和消息，涉及此类诊断的结果永不入库。
    """
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("gb18030")
    if suffix == ".json" and "\\" in text:
        text = check_refs._json_reference_text(text)
    names = {m[1] for line in text.splitlines() if "@" in line for m in check_refs.REF_RE.finditer(line)
             if not check_refs.is_ignored(m[1])}
    return _digest(sorted(names))


def _file_digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _regular(path, *, directory=False):
    info = path.lstat()
    if (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or (not stat.S_ISDIR(info.st_mode) if directory else
                not stat.S_ISREG(info.st_mode) or info.st_nlink != 1)):
        raise ValueError("拒绝链接或非普通文件")
    return info


def _check_path(path):
    try:
        _regular(path.parent, directory=True)
        if _regular(path).st_size > LIMIT:
            raise ValueError("缓存过大")
    except FileNotFoundError:
        return False
    return True


def _read(path):
    if not _check_path(path):
        return {}
    try:
        payload = json.loads(path.read_bytes())
        if (isinstance(payload, dict) and payload.get("version") == VERSION
                and isinstance(payload.get("entries"), dict)):
            return payload["entries"]
    except (ValueError, RecursionError):
        pass
    return {}


def _save(path, entries):
    path.parent.mkdir(exist_ok=True)
    _check_path(path)
    # 每次写完整的当前计划，移除过期项。并发方可独立原子替换，下一次仍逐项对摘要。
    state_io.write_json(path, {"version": VERSION, "entries": entries}, indent=None)


def _reference_files(root):
    """文本沿用检查器的排除目录。素材按其独立的递归扫描范围收集，新增、删除和改名均失效。"""
    assets = check_refs.asset_dir(root)
    if assets is None:
        raise ValueError("未确认素材目录")
    for p in state_io.source_files(root, tuple(check_refs.TEXT_EXTS)):
        if p.name not in check_refs.NON_TEXT_NAMES:
            yield p

    def fail(exc):
        raise exc

    _regular(assets, directory=True)
    for folder, dirs, files in os.walk(assets, onerror=fail):
        for name in sorted(dirs):
            _regular(Path(folder) / name, directory=True)
        dirs.sort()
        for name in sorted(files):
            p = Path(folder) / name
            if p.suffix.lower() in check_refs.ASSET_EXTS:
                yield p


def _inputs(root, tool, args):
    if tool == "validate_storyboard.py" and args[1:3] == ["--no-log", "--json"]:
        if len(args) == 3:
            return [Path(args[0])]
        if len(args) == 5 and args[3] == "--script":
            return [Path(args[0]), Path(args[4])]
    if tool == "check_script.py" and args[1:] == ["--json"]:
        return [Path(args[0])]
    if (tool == "lint_prompt.py" and args[:1] in (["--table"], ["--text"])
            and args[2:] == ["--line", "general", "--json"]):
        return [Path(args[1])]
    if tool == "check_refs.py" and args == [str(root), "--json"]:
        return _reference_files(root)
    raise ValueError("未声明输入范围")


def _keys(root, checks, read_jobs=1):
    """同次扫描内复用文件摘要。跨调用始终重读，不信任时间戳或大小。"""
    include_refs = any(cmd and len(cmd) > 1 and Path(cmd[1]).name == "check_refs.py" for _, cmd in checks)
    ref_hashes = {}

    @cache
    def check_dir(folder):
        if folder != root:
            check_dir(folder.parent)
            _regular(folder, directory=True)

    @cache
    def source(path):
        rel = path.relative_to(root)
        if ".." in rel.parts or not rel.parts:
            raise ValueError("输入越界")
        check_dir(path.parent)
        info = _regular(path)
        suffix = path.suffix.lower()
        # check_refs.collect_assets 只使用路径和注册名，媒体内容由 generation_trace 单独核对。
        if suffix in check_refs.ASSET_EXTS:
            return rel.as_posix(), None, None
        # 小稿件一次读完，同时为其他检查计算全文摘要。大文件分块读取并按全文失效。
        if info.st_size > 1 << 20:
            digest = input_freeze.sha256_file(path)
            return rel.as_posix(), digest, digest
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if include_refs and (digest, suffix) not in ref_hashes:
            ref_hashes[digest, suffix] = _reference_digest(raw, suffix)
        return rel.as_posix(), digest, ref_hashes.get((digest, suffix))

    @cache
    def code(filename):
        path = HERE / filename
        _regular(path)
        return _file_digest(path)

    runtime = [VERSION, sys.version, sys.platform, sys.executable, str(sys.flags),
               sorted((k, v) for k, v in os.environ.items() if k.startswith(("PYTHON", "LC_")) or k == "LANG")]

    @cache
    def rules(tool):
        modules = ("studio.py", "check_cache.py", "state_io.py", "input_freeze.py", tool, *RULES[tool])
        return _digest([runtime, [code(name) for name in modules]])

    if read_jobs > 1 and len(checks) >= 8:
        # 多集首次建库时并行预读已知文稿。无效路径由下面逐项处理，引用检查复用相同摘要。
        paths = {}
        for _, cmd in checks:
            tool = Path(cmd[1]).name if cmd and len(cmd) > 1 else ""
            if tool in RULES and tool != "check_refs.py" and Path(cmd[1]) == HERE / tool:
                try:
                    paths.update(dict.fromkeys(_inputs(root, tool, cmd[2:])))
                except ERRORS:
                    pass

        def preload(path):
            try:
                source(path)
            except ERRORS:
                pass

        with ThreadPoolExecutor(max_workers=read_jobs) as workers:
            list(workers.map(preload, paths))

    for _, cmd in checks:
        tool = Path(cmd[1]).name if cmd and len(cmd) > 1 else ""
        if tool not in RULES or Path(cmd[1]) != HERE / tool:
            yield None
            continue
        try:
            files = []
            for path in _inputs(root, tool, cmd[2:]):
                name, digest, refs = source(path)
                if tool != "check_refs.py" and digest is None:
                    raise ValueError("非文本输入")
                files.append((name, refs if tool == "check_refs.py" else digest))
            key = _digest([rules(tool), cmd, files])
        except ERRORS:
            key = None
        yield key


def _metadata(cmd, result):
    """只提取可无损还原的计数。含个性化诊断的项目保留全量检查。"""
    tool = Path(cmd[1]).name
    if tool == "validate_storyboard.py":
        cjk = scene = 0
        for f in result["findings"]:
            if f["rule"] == "C3":
                cjk = 1
            elif f["rule"] == "C11":
                match = re.match(r"全部 (\d+) 镜", f["msg"])
                scene = int(match[1]) if match else -1
        return [cjk, scene]
    if tool == "check_script.py":
        return []
    payload = json.loads(result["output"])
    if tool == "lint_prompt.py":
        return [payload["prompts_checked"]]
    return [payload["assets"], payload["refs"]]


def _success(check, values):
    """仅还原固定输出，不使用缓存中的任何文本。入库及复用均比对完整结果摘要。"""
    name, cmd = check
    tool = Path(cmd[1]).name
    findings = []
    extra = {}
    if tool == "validate_storyboard.py":
        cjk, scene = values

        def warn(rule, msg, fix=""):
            findings.append({"level": "WARN", "rule": rule, "file": Path(cmd[2]).name,
                             "line": 0, "msg": msg, "fix": fix})

        if cjk:
            warn("C3", "检测到中文提示词，词数检查（20-30 英文词）不适用，已跳过")
        if scene == -1:
            warn("C11", "分镜未写 scene_id，无法做场景覆盖对账",
                 "给每镜补 scene_id，或跑 migrate_storyboard.py 批量补")
        elif scene > 0:
            warn("C11", f"全部 {scene} 镜都没写 scene_id，无法与剧本场次对账"
                 "（老格式；迁移用 scripts/migrate_storyboard.py）",
                 "给每镜补 scene_id 字段，或跑 migrate_storyboard.py 批量补")
    elif tool == "check_script.py":
        extra["scripts_checked"] = 1
    elif tool == "lint_prompt.py":
        [extra["prompts_checked"]] = values
    else:
        extra["assets"], extra["refs"] = values
    data = {"ok": True, "findings": findings,
            "summary": {"total": len(findings), "fail": 0, "warn": len(findings)}, **extra}
    return {"name": name, "ok": True, "exit": 0, "findings": findings,
            "output": json.dumps(data, ensure_ascii=False, indent=2)[-1200:]}


def _restore(check, key, entry):
    if not isinstance(entry, list) or not 1 <= len(entry) <= 3:
        return None
    digest, *counts = entry
    if (not isinstance(digest, str) or not HEX.fullmatch(digest)
            or any(type(n) is not int or not -1 <= n <= 2**31 for n in counts)):
        return None
    try:
        result = _success(check, counts)
        if _digest([key, result, counts]) == digest:
            return result
    except ERRORS:
        pass
    return None


def execute(root, checks, jobs, run):
    """按原下标合并命中项与现有执行器结果。缓存不可用时保留全量检查的行为。"""
    path = state_io.project_path(root, ".studio") / FILENAME
    try:
        stored = _read(path)
    except ERRORS:
        return run(root, checks, jobs), {"hits": 0, "misses": 0, "bypassed": len(checks)}
    keys, pending, fresh = [], [], {}
    results = [None] * len(checks)
    # 编辑单镜时，首个变更可与后续集的文件扫描并行。仍由原执行器启动子进程并控时。
    # 冷缓存及低并发时维持原批次，避免拆碎批处理或把余下所有任务降到串行。
    first = None
    with ThreadPoolExecutor(max_workers=1) as pool:
        for i, key in enumerate(_keys(root, checks, read_jobs=1 if stored else jobs)):
            keys.append(key)
            hit = _restore(checks[i], key, stored.get(key)) if key else None
            if hit:
                fresh[key] = stored[key]
                results[i] = hit
            else:
                pending.append(i)
                if stored and jobs >= 3 and len(pending) == 1 and key:
                    first = pool.submit(run, root, [checks[i]], 1)
        remaining = pending[1:] if first else pending
        if remaining:
            rows = run(root, [checks[i] for i in remaining], jobs - int(first is not None))
            for i, row in zip(remaining, rows, strict=True):
                results[i] = row
        if first:
            results[pending[0]] = first.result()[0]
    if pending:
        # 检查期间改过的输入不能与返回值绑定。
        eligible = [i for i in pending if keys[i] and results[i]["ok"] and results[i]["exit"] == 0]
        after = _keys(root, [checks[i] for i in eligible])
        for i, key in zip(eligible, after, strict=True):
            if not key or key != keys[i]:
                continue
            try:
                row = results[i]
                counts = _metadata(checks[i][1], row)
                entry = [_digest([key, row, counts]), *counts]
                if _restore(checks[i], key, entry) == row:
                    fresh[key] = entry
            except ERRORS:
                continue
    if fresh != stored:
        try:
            _save(path, fresh)
        except ERRORS:
            pass
    bypassed = keys.count(None)
    return results, {"hits": len(checks) - len(pending), "misses": len(pending) - bypassed,
                     "bypassed": bypassed}
