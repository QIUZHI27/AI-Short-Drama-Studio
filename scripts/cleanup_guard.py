# -*- coding: utf-8 -*-
"""废弃区清理自保（ai-short-drama-studio 技能）。

用途：`07_分镜/废弃/` 会随时间堆积。清理一旦算错引用集就会误删素材——
wind-comic 真发生过：保护名单正则从 URL 编码路径抽出 `2Ffinal-xxx.mp4`，
导致 534 个素材被误删。本脚本的核心不是「删得更狠」，而是「该停手时停手」。

铁律：**少清一次磁盘是可逆的，删错文件不是。**

用法：
  python scripts/cleanup_guard.py <分镜目录>                 # 只报告，不动文件
  python scripts/cleanup_guard.py <分镜目录> --apply         # 执行移动（不是删除）
  python scripts/cleanup_guard.py <分镜目录> --apply --days 30
  python scripts/cleanup_guard.py <分镜目录> --json
  python scripts/cleanup_guard.py --selftest

判据（C1-C5）：
  C1 废弃区内每个文件必须能在账本里找到归档记录（versions[].archived）
  C2 若废弃区「有文件但一个都找不到账本记录」→ 引用集几乎必然算错，停机
  C3 被 current/adopted 引用的文件绝不能出现在废弃区
  C4 未满 --days 天（默认 30）的归档目录不处理
  C5 目标清理目录必须非空且全部文件通过 C1/C3 才动

动作：把可清理的文件和清理底账.md 存入项目管理目录的 history/_cleanup_held/，
      短剧按集、每次按日期分开存放。同日再次清理另建批次，旧布局沿用原存放点。

退出码：0=无需清理或已安全移动，1=检测到危险暂停，2=用法错误
"""
import argparse
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

if __package__:
    from .archive_history import _check_dir, history_root
    from .state_io import shot_project
else:
    from archive_history import _check_dir, history_root
    from state_io import shot_project

LEDGER_NAME = "_ledger.json"
TRASH_DIR = "废弃"
HOLD_DIR = "_cleanup_held"


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _no_link(path):
    if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
        raise ValueError(f"清理路径不能是链接：{path}")


def _hold_path(shots):
    """只定位，不创建。每次使用新目录，避免同名片段或同日底账被覆盖。"""
    project = shot_project(shots)
    if project:
        root, folder = project
        _no_link(root)
        base = history_root(root) / HOLD_DIR
        if os.path.lexists(root / HOLD_DIR):
            raise ValueError(f"已有根目录 {HOLD_DIR}，请先核对旧清理记录")
        if folder.parent != root:
            base /= folder.name
    else:
        root = shots.parent.parent if shots.name != TRASH_DIR else shots.parent
        base = root / HOLD_DIR
    _check_dir(root, base)
    today = datetime.now().strftime("%Y%m%d")
    hold = base / today
    n = 1
    while os.path.lexists(hold):
        _check_dir(base, hold)
        n += 1
        hold = base / f"{today}-{n}"
    return hold


def _trash_files(folder):
    """在进入子目录前检查链接，避免从联接目标移动文件。"""
    _no_link(folder)
    for path in sorted(folder.iterdir()):
        _no_link(path)
        if path.is_dir():
            yield from _trash_files(path)
        elif path.is_file() and path.name.endswith(".mp4"):
            yield path


def load_ledger(shots: Path):
    """分镜目录或项目根下的账本。"""
    for cand in (shots / LEDGER_NAME, shots.parent / LEDGER_NAME):
        _no_link(cand)
        if cand.is_file():
            try:
                data = json.loads(cand.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError, UnicodeDecodeError):
                return None
            if data.get("kind") == "episode_ledger":
                return data
    return None


def collect_refs(ledger):
    """从账本抽出三组文件名：受保护（current/adopted）、已归档（archived）、全部版本。"""
    protected, archived, all_versions = set(), set(), set()
    for ep in ledger.get("episodes") or []:
        for sh in ep.get("shots") or []:
            for key in ("current", "adopted"):
                obj = sh.get(key)
                if isinstance(obj, dict) and obj.get("path"):
                    protected.add(Path(obj["path"]).name)
            for v in sh.get("versions") or []:
                if not isinstance(v, dict) or not v.get("path"):
                    continue
                name = Path(v["path"]).name
                all_versions.add(name)
                if v.get("archived"):
                    archived.add(name)
    return protected, archived, all_versions


def plan_cleanup(shots: Path, days: int):
    """返回 (可移列表, 需停手的问题列表, 跳过原因列表)。"""
    try:
        for path in (shots.parent, shots, shots / TRASH_DIR):
            _no_link(path)
        movable, hazards, skipped = _plan_cleanup(shots, days)
        if movable:
            _hold_path(shots)
        return movable, hazards, skipped
    except (OSError, ValueError) as exc:
        return [], [str(exc)], []


def _plan_cleanup(shots: Path, days: int):
    trash = shots / TRASH_DIR
    if not trash.is_dir():
        return [], [], ["无废弃目录"]

    ledger = load_ledger(shots)
    if ledger is None:
        return [], ["C2 找不到账本：无法确认废弃区文件的来源，拒绝清理"], []

    protected, archived, all_versions = collect_refs(ledger)

    # 收集废弃区全部文件
    files = list(_trash_files(trash))
    if not files:
        return [], [], ["废弃区无 mp4"]

    # C2：有文件但一个都找不到账本记录 → 引用集算错
    known = [f for f in files if f.name in all_versions]
    if not known:
        return [], [f"C2 废弃区有 {len(files)} 个 mp4，但账本里一个都找不到——"
                    f"引用集几乎必然算错，停手（少清一次可逆，删错不是）"], []
    unknown = [f for f in files if f.name not in all_versions]
    if unknown:
        return [], [f"C2 废弃区有 {len(unknown)} 个文件不在账本任何版本里："
                    + "、".join(x.name for x in unknown[:5])
                    + ("…" if len(unknown) > 5 else "")], []

    # C3：受保护文件混进废弃区
    leaked = [f for f in files if f.name in protected]
    if leaked:
        return [], ["C3 受保护文件出现在废弃区（current/adopted 仍指向它）："
                    + "、".join(x.name for x in leaked[:5])], []

    # C4：按归档日期过滤（目录名形如 20261205）
    cutoff = datetime.now() - timedelta(days=days)
    movable, skipped = [], []
    for f in files:
        date_dir = f.parent.name
        try:
            d = datetime.strptime(date_dir, "%Y%m%d")
        except ValueError:
            skipped.append(f"{f.name}：父目录非日期格式，跳过")
            continue
        if d > cutoff:
            skipped.append(f"{f.name}：未满 {days} 天，跳过")
            continue
        if f.name not in archived:
            skipped.append(f"{f.name}：账本未标 archived，跳过（可能是手工放错的）")
            continue
        movable.append(f)

    return movable, [], skipped


def apply_cleanup(shots: Path, movable):
    """移动前复查来源，分批独占新目录，逐项登记以保留中途失败时已移动的记录。"""
    hold = _hold_path(shots)
    if not movable:
        return [], hold
    _no_link(shots.parent)
    _no_link(shots)
    if len(set(movable)) != len(movable) or not set(movable).issubset(_trash_files(shots / TRASH_DIR)):
        raise ValueError("清理清单重复或文件已变化，请重新核对")
    hold.mkdir(parents=True, exist_ok=False)
    moved = []
    md = hold / "清理底账.md"
    lines = [f"# 清理底账 · {datetime.now().strftime('%Y%m%d')}", "",
             f"> 由 cleanup_guard.py 生成于 {now_str()}",
             "> **这里是移动不是删除**。确认无误后由人工删除本目录。", "",
             "| 原文件 | 移到 | 时间 |", "|---|---|---|"]
    with md.open("x", encoding="utf-8", newline="\n") as log:
        log.write("\n".join(lines) + "\n")
        log.flush()
        for src in movable:
            dst = hold / src.name
            n = 1
            while os.path.lexists(dst):
                dst = hold / f"{src.stem}_{n}{src.suffix}"
                n += 1
            shutil.move(str(src), str(dst))
            moved.append((src, dst))
            log.write(f"| {src.relative_to(shots).as_posix()} | {dst.name} | {now_str()} |\n")
            log.flush()
    return moved, hold


def main():
    ap = argparse.ArgumentParser(description="废弃区清理自保")
    ap.add_argument("shots", nargs="?", help="分镜目录（含 废弃/）")
    ap.add_argument("--days", type=int, default=30, help="归档多少天后才可清理（默认 30）")
    ap.add_argument("--apply", action="store_true", help="执行移动（不删）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()

    if args.selftest:
        return selftest()
    if not args.shots:
        ap.print_help()
        return 2

    shots = Path(args.shots)
    if not shots.is_dir():
        print(f"目录不存在：{shots}")
        return 2

    movable, hazards, skipped = plan_cleanup(shots, args.days)

    if args.json:
        print(json.dumps({"movable": [str(x) for x in movable],
                          "hazards": hazards, "skipped": skipped,
                          "applied": False}, ensure_ascii=False, indent=2))
        return 1 if hazards else 0

    if hazards:
        print("!! 已停手，不动任何文件：")
        for h in hazards:
            print(f"   {h}")
        return 1

    print(f"可清理：{len(movable)} 个文件（归档超过 {args.days} 天且账本标 archived）")
    for f in movable:
        print(f"   {f.relative_to(shots)}")
    if skipped:
        print(f"跳过：{len(skipped)} 项")
        for s in skipped[:10]:
            print(f"   {s}")
        if len(skipped) > 10:
            print(f"   …还有 {len(skipped) - 10} 项")

    if not movable:
        print("\n无可清理文件。")
        return 0

    try:
        if not args.apply:
            print(f"\n干跑：加 --apply 移到 {_hold_path(shots)}（不是删除）")
            return 0
        moved, hold = apply_cleanup(shots, movable)
    except (ValueError, OSError) as exc:
        print(f"清理已停止，请核对原件与清理底账：{exc}", file=sys.stderr)
        return 1
    print(f"\n已移动 {len(moved)} 个文件 → {hold}")
    print("注意：这是移动不是删除。确认无误后由人工删除该目录。")
    return 0


def selftest():
    tmp = Path(tempfile.mkdtemp(prefix="cg_st_"))
    try:
        shots = tmp / "独立" / "07_分镜"
        trash = shots / "废弃" / "20200101"   # 老日期，必然超过 30 天
        trash.mkdir(parents=True)
        (trash / "段01_v001.mp4").write_bytes(b"old")
        (trash / "段02_v001.mp4").write_bytes(b"old2")

        def write_ledger(archived_names, extra_versions=None):
            versions = [{"version": 1, "path": f"07_分镜/废弃/20200101/{n}",
                         "archived": True} for n in archived_names]
            versions += extra_versions or []
            d = {"schema": 1, "kind": "episode_ledger",
                 "episodes": [{"episode": 1, "shots": [
                     {"shot_number": "1", "versions": versions,
                      "current": {"path": "07_分镜/视频段/段01_v002.mp4"},
                      "adopted": {"path": "07_分镜/视频段/段01_v002.mp4"},
                      "gate": {"decision": "approved"}}]}]}
            (shots / LEDGER_NAME).write_text(
                json.dumps(d, ensure_ascii=False), encoding="utf-8")

        # C2：有文件但账本没有 → 停手
        write_ledger([], [{"version": 2, "path": "07_分镜/视频段/段01_v002.mp4"}])
        movable, hazards, _ = plan_cleanup(shots, 30)
        assert not movable and hazards, f"应停手：{movable} {hazards}"
        assert any("C2" in h for h in hazards), hazards

        # 合规：账本标 archived → 可移
        write_ledger(["段01_v001.mp4", "段02_v001.mp4"],
                     [{"version": 2, "path": "07_分镜/视频段/段01_v002.mp4"}])
        movable, hazards, _ = plan_cleanup(shots, 30)
        assert not hazards, hazards
        assert len(movable) == 2, [str(x) for x in movable]

        # C3：受保护文件混进废弃区 → 停手
        write_ledger(["段01_v001.mp4", "段02_v001.mp4"],
                     [{"version": 2, "path": "07_分镜/视频段/段01_v002.mp4"}])
        led = json.loads((shots / LEDGER_NAME).read_text(encoding="utf-8"))
        led["episodes"][0]["shots"][0]["current"]["path"] = "07_分镜/废弃/20200101/段01_v001.mp4"
        (shots / LEDGER_NAME).write_text(json.dumps(led, ensure_ascii=False), encoding="utf-8")
        movable, hazards, _ = plan_cleanup(shots, 30)
        assert any("C3" in h for h in hazards), hazards

        # C4：未满天数 → 跳过
        write_ledger(["段01_v001.mp4", "段02_v001.mp4"],
                     [{"version": 2, "path": "07_分镜/视频段/段01_v002.mp4"}])
        recent = datetime.now().strftime("%Y%m%d")
        (shots / "废弃" / recent).mkdir(parents=True)
        (shots / "废弃" / recent / "段03_v001.mp4").write_bytes(b"new")
        led = json.loads((shots / LEDGER_NAME).read_text(encoding="utf-8"))
        led["episodes"][0]["shots"][0]["versions"].append(
            {"version": 3, "path": f"07_分镜/废弃/{recent}/段03_v001.mp4", "archived": True})
        (shots / LEDGER_NAME).write_text(json.dumps(led, ensure_ascii=False), encoding="utf-8")
        movable, hazards, _ = plan_cleanup(shots, 30)
        assert not hazards, hazards
        assert all("段03" not in str(x) for x in movable), [str(x) for x in movable]

        # apply：移动不删除
        moved, hold = apply_cleanup(shots, movable)
        assert moved and hold.parent == tmp / HOLD_DIR
        assert (hold / "清理底账.md").is_file()
        assert not (trash / "段01_v001.mp4").exists(), "原位置应已移走"

        # 同日不同批与不同集都留独立底账，预演不建目录。
        for work, unit, project in (("短片", "04_分镜", "02_项目"),
                                    ("短剧", "07_分镜/第1集", "02_项目文档"),
                                    ("短剧", "07_分镜/第2集", "02_项目文档")):
            root = tmp / work
            shots = root / unit
            base = root / project / "history" / HOLD_DIR
            if work == "短剧":
                base /= shots.name
            (root / project).mkdir(parents=True, exist_ok=True)
            clip = shots / TRASH_DIR / "20200101" / "段01.mp4"
            clip.parent.mkdir(parents=True)
            clip.write_bytes(b"first")
            write_ledger([clip.name])
            movable, hazards, _ = plan_cleanup(shots, 30)
            assert not hazards and movable == [clip] and not base.exists()
            _, first = apply_cleanup(shots, movable)
            assert first.parent == base and not (root / HOLD_DIR).exists()
            receipt = (first / "清理底账.md").read_bytes()
            assert "废弃/20200101/段01.mp4" in receipt.decode("utf-8")
            clip.write_bytes(b"second")
            _, second = apply_cleanup(shots, [clip])
            assert second.parent == base and first != second
            assert (second / clip.name).read_bytes() == b"second"
            assert (first / clip.name).read_bytes() == b"first"
            assert (first / "清理底账.md").read_bytes() == receipt

        # 双位置与链接都在移动前拦截，保留原件。模拟链接，以兼容 Windows 普通用户。
        from unittest.mock import patch
        clip.write_bytes(b"keep")
        for link in (clip.parent, base):
            with patch.object(Path, "is_symlink", lambda p: p == link):
                movable, hazards, _ = plan_cleanup(shots, 30)
                assert not movable and hazards and clip.read_bytes() == b"keep"
        (root / HOLD_DIR).mkdir()
        movable, hazards, _ = plan_cleanup(shots, 30)
        assert not movable and hazards and clip.read_bytes() == b"keep"
        print("cleanup_guard selftest: OK（保护名单、日期、旧路径、短片、分集、同日多次、冲突与链接）")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
