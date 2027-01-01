"""本地项目的 JSON 快照和 JSONL 事件。仅使用标准库，不提供 CLI。"""
import errno
import json
import math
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


def _unique_keys(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("含重复 JSON 键")
    return obj


def _finite(token):
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("含非有限数字")
    return value


def strict_json(text: str):
    """拒绝同名字段、非有限数和无法编码为 UTF-8 的孤立代理码。"""
    data = json.loads(text, object_pairs_hook=_unique_keys, parse_constant=_finite, parse_float=_finite)
    if "\\ud" in text or "\\uD" in text:
        # json.loads 可以接受单独的 \ud800，直到回执写 stdout 才出错。正常代理对和转义的反斜线保留。
        json.dumps(data, ensure_ascii=False).encode("utf-8")
    return data


def file_revision(path: Path):
    """同一次只读检查前后比较，识别文件新建、删除、替换和追加。其他 I/O 错误由调用方处理。"""
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def watch_file(path: Path, cache):
    """在本次核对中保留文件读前版本。值为 None 表示只登记版本，尚未计算内容摘要。"""
    if cache is not None:
        cache.setdefault((path, file_revision(path)), None)
    return path


SHORT_DIRS = {"final": "05_最终成片", "publish": "06_发布", "keys": "07_云端AI key"}
_OLD_SHORT_DIRS = {"final": "最终成片", "publish": "05_发布", "keys": "06_云端AI key"}


def short_dir(root: Path, kind: str):
    """已有短片沿用原位。两套并存时不擅自挑选交付或发布包。"""
    new, old = SHORT_DIRS[kind], _OLD_SHORT_DIRS[kind]
    if os.path.lexists(root / old):
        if os.path.lexists(root / new):
            raise ValueError(f"同时存在 {new} 与 {old}，请先核对并归并")
        return old
    return new


def short_master(root: Path):
    """只认独立交付目录中的单个 MP4，不从版本、片段或修改时间推断定稿。"""
    folder = root / short_dir(root, "final")
    if not os.path.lexists(folder):
        return None
    if not folder.is_dir() or folder.is_symlink() or getattr(folder, "is_junction", lambda: False)():
        raise ValueError(f"{folder.name} 必须是项目内的普通目录")
    files = list(folder.iterdir())
    if not files:
        return None
    first = files[0]
    if (len(files) != 1 or not first.is_file() or first.is_symlink()
            or first.suffix.lower() != ".mp4" or not first.stat().st_size):
        raise ValueError(f"{folder.name} 只放一份已验收的完整 MP4，移出片段、旧版和其他附件")
    return first


PROJECT_FOLDERS = {"short": "02_项目", "drama": "02_项目文档"}
PROJECT_RECORDS = {"studio.json", "_tasks.jsonl", "_review_ledger.jsonl", "_continuity.json", "_impact.json"}


def project_folder(root: Path) -> Path | None:
    """定位新版管理目录。目录残缺时也要找到原账本，不因旧归档误建的空壳切换形态。"""
    root = Path(root)
    folders = []
    for name in PROJECT_FOLDERS.values():
        folder = root / name
        if not os.path.lexists(folder):
            continue
        if folder.is_symlink() or getattr(folder, "is_junction", lambda: False)() or not folder.is_dir():
            raise ValueError(f"{name} 必须是普通目录，不能是链接目录")
        folders.append(folder)
    if len(folders) == 2:
        if ((root / "03_脚本").is_dir() and (root / "04_分镜").is_dir()
                and all(p.name == "history" for p in folders[1].iterdir())):
            return folders[0]
        raise ValueError("同时存在 02_项目 和 02_项目文档，请先核对作品目录")
    return folders[0] if folders else None


def single_location(root: Path, preferred: Path) -> Path:
    """兼容根目录旧件。两处都有时，即使字节完全相同也不替用户选版本。"""
    old = root / preferred.name
    if old != preferred and os.path.lexists(old):
        if os.path.lexists(preferred):
            raise ValueError(f"根目录与 {preferred.parent.name} 均有 {preferred.name}，请先核对并归并")
        return old
    return preferred


def project_path(root: Path, name: str) -> Path:
    """项目级状态与锁的读取、写入共用同一位置。旧版无管理目录时仍使用根目录。"""
    root = Path(root)
    path = single_location(root, (project_folder(root) or root) / name)
    if name == "studio.json" and os.path.lexists(path) and (path.is_symlink() or not path.is_file()):
        raise ValueError(f"studio.json 必须是项目内的普通文件：{path}")
    return path


def commerce_project(root: Path):
    """计划遗失或标记被移除时仍走带货校验，不退回按分镜登记。"""
    if os.path.lexists(root / "02_项目/commerce"):
        return True
    try:
        cfg = strict_json(project_path(root, "studio.json").read_text(encoding="utf-8-sig"))
        if not isinstance(cfg, dict):
            raise TypeError("studio.json 须为对象")
    except FileNotFoundError:
        return False
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("studio.json 无法确认项目类型") from exc
    return cfg.get("profile") == "commerce"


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
                 "_reviews", "_inputs", "history", "废弃", "审核", "_旧版归档", "_pruned",
                 "备份", "归档", "历史", "历史版本", "_archive", ".cache", "_cleanup_held"}


def source_files(root: Path, extensions):
    """自顶向下剪枝，按相对路径稳定输出，避免枚举历史文件和密钥目录。"""
    def fail(exc):
        raise exc

    for folder, dirs, files in os.walk(root, onerror=fail):
        dirs[:] = sorted(d for d in dirs if d.casefold() not in EXCLUDED_DIRS
                         and not d.casefold().endswith("云端ai key")
                         and not getattr(Path(folder) / d, "is_junction", lambda: False)())
        for name in sorted(files):
            if name.lower().endswith(extensions) and not (Path(folder) / name).is_symlink():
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


def read_jsonl(path: Path, valid, consume=list, *, on_decode_error=None):
    """逐物理行解码，返回消费结果和坏行数。解码失败回调只做诊断，绝不向消费方传递坏行。"""
    bad = 0

    def rows(stream):
        nonlocal bad
        for raw in stream:
            if not raw.strip():
                continue
            try:
                event = strict_json(raw.decode("utf-8-sig"))
            except (UnicodeDecodeError, ValueError, RecursionError):
                bad += 1
                if on_decode_error is not None:
                    on_decode_error(raw)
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


def shot_project(shots_dir: Path) -> tuple[Path, Path] | None:
    """定位新版工程的分镜目录。孤立的同名目录、旧布局仍就地处理。"""
    shots = Path(os.path.abspath(shots_dir))
    if shots.name == "04_分镜":
        root, form = shots.parent, "short"
    elif (shots.parent.name == "07_分镜" and shots.name.startswith("第")
          and shots.name.endswith("集") and shots.name[1:-1].isdecimal()):
        root, form = shots.parent.parent, "drama"
    else:
        return None
    if project_folder(root) != root / PROJECT_FOLDERS[form]:
        return None
    if shots.resolve() != root.resolve() / shots.relative_to(root):
        raise ValueError(f"分镜目录不能是链接：{shots}")
    return root, shots


def shot_review_dir(shots_dir: Path) -> Path | None:
    """只解析，门日志统计或 QA 的 JSON 查询不会创建目录。"""
    project = shot_project(shots_dir)
    if not project:
        return None
    review = project[1] / "审核"
    if review.is_symlink() or getattr(review, "is_junction", lambda: False)():
        raise ValueError(f"审核目录不能是链接：{review}")
    return review
