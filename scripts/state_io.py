"""本地项目的 JSON 快照和 JSONL 事件。仅使用标准库，不提供 CLI。"""
import errno
import json
import os
import stat
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl


def commerce_project(root: Path):
    """计划遗失或标记被移除时仍走带货校验，不退回按分镜登记。"""
    if os.path.lexists(root / "02_项目/commerce"):
        return True
    try:
        cfg = json.loads((root / "studio.json").read_text(encoding="utf-8-sig"))
        return isinstance(cfg, dict) and cfg.get("profile") == "commerce"
    except (ValueError, OSError, RecursionError):
        return False


@contextmanager
def write_lock(path: Path, timeout=10.0):
    """锁住同一文件的完整读改写。锁文件常驻，进程退出后由系统释放锁。"""
    target = path.resolve()
    lock = target.with_name(f".{target.name}.lock")
    deadline = time.monotonic() + timeout
    with lock.open("a+b") as handle:
        handle.seek(0)
        while True:
            try:
                if os.name == "nt":
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"等待写锁超时：{target}") from exc
                time.sleep(0.025)
        try:
            yield
        finally:
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


@contextmanager
def atomic_writer(path: Path):
    """同目录暂存并刷盘，写完才替换目标。调用方负责读改写互斥。"""
    target = path.resolve()
    mode = stat.S_IMODE(target.stat().st_mode) if target.exists() else None
    tmp = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                      dir=target.parent, prefix=f".{target.name}.",
                                      suffix=".tmp", delete=False)
    try:
        with tmp:
            yield tmp
            tmp.flush()
            os.fsync(tmp.fileno())
        if mode is not None:
            os.chmod(tmp.name, mode)
        # Windows 上只读句柄也可能短暂禁止替换。仅重试尚未成功的原子替换，
        # 不重跑写入方逻辑，避免重复追加已落盘的事件。
        for delay in (0.01, 0.02, 0.04, 0.08, 0.16, None):
            try:
                os.replace(tmp.name, target)
                break
            except OSError as exc:
                if delay is None or getattr(exc, "winerror", None) not in (5, 32, 33):
                    raise
                time.sleep(delay)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def write_json(path: Path, data, *, indent=2):
    with atomic_writer(path) as tmp:
        json.dump(data, tmp, ensure_ascii=False, indent=indent, allow_nan=False)
        tmp.write("\n")


# 默认项目扫描只包含当前创作输入。显式传单文件时仍由各命令自行处理。
EXCLUDED_DIRS = {".git", ".studio", ".tmp", "__pycache__", "_novel", "_refs", "_eval",
                 "_reviews", "_inputs", "history", "废弃"}


def source_files(root: Path, extensions):
    """自顶向下剪枝，按相对路径稳定输出，避免枚举历史文件和密钥目录。"""
    def fail(exc):
        raise exc

    for folder, dirs, files in os.walk(root, onerror=fail):
        dirs[:] = sorted(d for d in dirs if d not in EXCLUDED_DIRS
                         and not d.casefold().endswith("云端ai key"))
        for name in sorted(files):
            if name.lower().endswith(extensions):
                yield Path(folder) / name


def append_jsonl(path: Path, event: dict):
    """须在 write_lock 内调用。保留末行原始字节，确保新记录独占一行。"""
    row = (json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    with path.open("a+b") as f:
        if f.tell():
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                row = b"\n" + row
        f.write(row)
        f.flush()
        os.fsync(f.fileno())


def read_jsonl(path: Path, valid, consume=list):
    """逐物理行解码，返回消费结果和坏行数。consume 在文件关闭前完成遍历。"""
    bad = 0

    def rows(stream):
        nonlocal bad
        for raw in stream:
            if not raw.strip():
                continue
            try:
                event = json.loads(raw.decode("utf-8-sig"))
            except (UnicodeDecodeError, ValueError, RecursionError):
                bad += 1
                continue
            if isinstance(event, dict) and valid(event):
                yield event
            else:
                bad += 1

    try:
        stream = path.open("rb")
    except FileNotFoundError:
        return consume(()), 0
    with stream:
        result = consume(rows(stream))
    return result, bad
