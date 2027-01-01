# -*- coding: utf-8 -*-
"""文档归档到 history（ai-short-drama-studio 技能）。

短剧与短视频共用归档工具，按作品内的相对路径分开不同来源的同名稿件。
  - 每个源文件最多保留 10 条近期快照
  - 内容与上一条完全一致则跳过（不制造噪音快照）

用法：
  python scripts/archive_history.py <项目目录> <待归档文件>            # 干跑
  python scripts/archive_history.py <项目目录> <待归档文件> --apply    # 执行
  python scripts/archive_history.py <项目目录> --list                 # 看现有快照
  python scripts/archive_history.py --selftest

归档规则：
  1 目标文件必须存在且非空
  2 与该文件最新快照内容一致 → 跳过（不产生重复快照）
  3 归档路径：<管理目录>/history/快照/<相对路径>.bak-<时间戳>
  4 超过 10 条 → 淘汰最旧的（移到 history/_pruned/，不删）
  5 原文件保留不动（归档是复制，不是移动——修订模式要能继续在原位改）

退出码：0=成功/跳过，1=有问题，2=用法/路径错误
"""
import argparse
import hashlib
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

if __package__:
    from .state_io import project_folder
else:
    from state_io import project_folder

MAX_KEEP = 10
HISTORY_DIRNAME = "history"
PRUNED = "_pruned"
SNAPSHOTS = "快照"


def now_stamp():
    return datetime.now().strftime("%Y%m%d-%H%M%S-%f")


def sha256_file(p: Path):
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _check_dir(root: Path, folder: Path):
    for part in folder.relative_to(root).parts:
        root = root / part
        if (root.is_symlink() or getattr(root, "is_junction", lambda: False)()
                or os.path.lexists(root) and not root.is_dir()):
            raise ValueError(f"归档路径必须是普通目录：{root}")
    return folder


def history_root(project: Path):
    """控制区不混建。旧工程沿用本来的管理目录，v2 不引入 v3 识别标记。"""
    folder = project_folder(project)
    if folder is None:
        for name, script in (("02_项目", "03_脚本"), ("02_项目文档", "04_剧本"),
                             ("00_项目文档", "02_剧本"), ("项目文档", "剧本"), ("00_project", "02_script")):
            if (project / name).is_dir() or (project / script).is_dir():
                folder = project / name
                break
        else:
            v2 = any(re.fullmatch(r"第\d+集", p.name) and p.is_dir() for p in project.glob("第*集"))
            folder = project if v2 else project / "02_项目文档"
    return _check_dir(project, folder / HISTORY_DIRNAME)


def type_dir(hroot: Path, src: Path, *, project=None):
    """分集剧本、提示词可能同名，保留源文件在作品内的目录层次。"""
    root = (project or hroot.parent.parent).resolve()
    parent = src.parent.resolve()
    try:
        relative = parent.relative_to(root)
    except ValueError:
        # 旧用法允许明确指定项目以外的稿件，归档路径不可向上穿出作品。
        relative = Path("_外部") / hashlib.sha256(os.fsencode(parent)).hexdigest()[:16]
    if any(part.casefold().endswith("云端ai key") for part in parent.parts):
        raise ValueError("不能归档云端密钥目录中的文件")
    if parent.is_relative_to(hroot.resolve()):
        raise ValueError("不能重复归档历史文件")
    return _check_dir(hroot, hroot / SNAPSHOTS / relative)


def existing_snaps(d: Path, fname: str):
    """只认完整的快照名，防止与文件名本身带 .bak- 的其他稿件混合轮转。"""
    if not d.is_dir():
        return []
    pattern = re.compile(re.escape(fname) + r"\.bak-\d{8}-\d{6}(?:-\d+){0,2}")
    return sorted([p for p in d.iterdir() if pattern.fullmatch(p.name) and p.is_file() and not p.is_symlink()],
                  key=lambda p: p.name)


def latest_sha(snaps):
    if not snaps:
        return None
    return sha256_file(snaps[-1])


def cmd_list(project: Path):
    hroot = history_root(project)
    if not hroot.is_dir():
        print(f"无 history 目录：{hroot}")
        return 0
    total = 0
    for directory, dirs, files in os.walk(hroot):
        d = Path(directory)
        # 旧的按类型分类的快照仍可查看。迁移备份、淘汰目录不计入近期快照。
        dirs[:] = sorted(name for name in dirs if not (d == hroot and (name == PRUNED or name.startswith("_迁移备份")))
                         and not (d / name).is_symlink() and not getattr(d / name, "is_junction", lambda: False)())
        snaps = sorted(name for name in files if ".bak-" in name)
        if not snaps:
            continue
        print(f"\n{d.relative_to(hroot)}（{len(snaps)} 条）")
        for name in snaps:
            print(f"   {name}")
        total += len(snaps)
    print(f"\n共 {total} 条快照")
    return 0


def backup_file(project: Path, src: Path, *, apply=True, verbose=False):
    """返回新建或复用的备份路径。备份失败时抛错，调用方不得覆盖源文件。"""
    if not project.is_dir() or src.is_symlink() or not src.is_file() or not src.stat().st_size:
        raise ValueError(f"需提供已有项目目录和非空普通文件：{src}")
    hroot = history_root(project)
    d = type_dir(hroot, src, project=project)
    snaps = existing_snaps(d, src.name)
    cur_sha = sha256_file(src)
    prev_sha = latest_sha(snaps)
    if prev_sha and cur_sha == prev_sha:
        if verbose:
            print(f"跳过：与最新快照一致 {snaps[-1]}")
        return snaps[-1]

    pdir = _check_dir(hroot, hroot / PRUNED / d.relative_to(hroot / SNAPSHOTS))
    name = f"{src.name}.bak-{now_stamp()}"
    dst = d / name
    n = 1
    while os.path.lexists(dst) or os.path.lexists(pdir / dst.name):
        dst = d / f"{name}-{n:06d}"
        n += 1
    to_prune = snaps[:max(0, len(snaps) + 1 - MAX_KEEP)]
    for p in to_prune:
        if os.path.lexists(pdir / p.name):
            raise ValueError(f"已有同名历史记录，拒绝覆盖：{pdir / p.name}")
    if verbose:
        print(f"归档：{src} → {dst}\n  来源 sha256 {cur_sha[:16]}…")
        if to_prune:
            print(f"  超出上限，移走最旧 {len(to_prune)} 条 → {pdir}")
    if not apply:
        return dst
    d.mkdir(parents=True, exist_ok=True)
    with src.open("rb") as source, dst.open("xb") as target:
        shutil.copyfileobj(source, target)
    if sha256_file(dst) != cur_sha:
        raise ValueError(f"归档后核对失败，请保留原件并检查：{dst}")
    shutil.copystat(src, dst)
    if to_prune:
        pdir.mkdir(parents=True, exist_ok=True)
        for p in to_prune:
            shutil.move(str(p), str(pdir / p.name))
    return dst


def cmd_archive(project: Path, src: Path, apply: bool):
    try:
        if src.is_file() and not src.stat().st_size:
            print(f"拒绝归档空文件：{src}")
            return 1
        backup_file(project, src, apply=apply, verbose=True)
    except (OSError, ValueError) as e:
        print(str(e))
        return 2
    print("原文件保留在原位。" if apply else "干跑：加 --apply 执行（复制，不移动原文件）")
    return 0


def main():
    ap = argparse.ArgumentParser(description="文档归档到 history")
    ap.add_argument("project", nargs="?", help="项目目录")
    ap.add_argument("file", nargs="?", help="待归档文件")
    ap.add_argument("--apply", action="store_true", help="执行归档（默认干跑）")
    ap.add_argument("--list", action="store_true", help="列出已有快照")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()

    if args.selftest:
        return selftest()
    if not args.project:
        ap.print_help()
        return 2
    project = Path(args.project)
    if not project.is_dir():
        print(f"项目目录不存在：{project}")
        return 2
    if args.list:
        try:
            return cmd_list(project)
        except (OSError, ValueError) as e:
            print(str(e))
            return 2
    if not args.file:
        ap.print_help()
        return 2
    return cmd_archive(project, Path(args.file), args.apply)


def selftest():
    tmp = Path(tempfile.mkdtemp(prefix="ah_st_"))
    try:
        project = tmp / "proj"
        doc = project / "04_剧本" / "第1集"
        doc.mkdir(parents=True)
        src = doc / "剧本.md"
        src.write_text("# 第1集\n第一版内容\n", encoding="utf-8")

        # 1 首次归档成功
        assert cmd_archive(project, src, apply=True) == 0
        hroot = history_root(project)
        d = type_dir(hroot, src)
        snaps = existing_snaps(d, src.name)
        assert len(snaps) == 1, [p.name for p in snaps]
        # 原文件仍在
        assert src.is_file(), "归档不应移动原文件"

        # 2 内容未变 → 跳过
        assert cmd_archive(project, src, apply=True) == 0
        assert len(existing_snaps(d, src.name)) == 1, "内容相同时不应新增快照"

        # 3 内容变化 → 新增
        src.write_text("# 第1集\n第二版内容\n", encoding="utf-8")
        assert cmd_archive(project, src, apply=True) == 0
        assert len(existing_snaps(d, src.name)) == 2

        # 4 上限淘汰：造 12 版
        for i in range(12):
            src.write_text(f"# 第1集\n版本 {i}\n", encoding="utf-8")
            cmd_archive(project, src, apply=True)
        live = existing_snaps(d, src.name)
        assert len(live) == MAX_KEEP, f"应保留 {MAX_KEEP} 条，实际 {len(live)}"
        pruned = hroot / PRUNED
        assert pruned.is_dir(), "应有淘汰目录"
        assert len([p for p in pruned.rglob("*") if p.is_file()]) >= 2, "淘汰的应移走"

        # 5 空文件拒绝
        empty = doc / "空的.md"
        empty.write_text("", encoding="utf-8")
        assert cmd_archive(project, empty, apply=False) == 1

        print("archive_history selftest: OK（5 项断言）")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
