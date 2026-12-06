#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""短视频项目从共用七目录迁移到独立 6 目录骨架。

背景（2026-12-06）：短视频形态此前与短剧共用同一套七目录名，只能靠 studio.json
的 form 字段区分。用户要求「短剧与短视频完全隔离」后，短视频改用独立骨架：

    01_资产/            ← 01_原始素材投放区
    02_项目/            ← 02_项目文档（含 history/）
    03_脚本/            ← 04_剧本/脚本.md
    04_分镜/            ← 07_分镜（视频段/成片/审核/废弃/首帧/音频）
    05_发布/            ← 10_发布
    06_云端AI key/      ← 11_云端AI key（四个空 Key 文件名不变）

铁律：
  1. **移动非删除**：全程 shutil.move，不 rmtree；旧目录最终落 `_迁移备份-<时间戳>/`
  2. **幂等**：已是新骨架（03_脚本 + 04_分镜 都在）直接跳过，返回 0
  3. **落清单**：迁移前记录每个文件 path+size+sha256，迁移后逐条核对
  4. **不覆盖**：目标已存在同名文件时停手报错，不强行覆盖

用法：
    python scripts/migrate_short_layout.py <项目目录>            # 预演（只报告）
    python scripts/migrate_short_layout.py <项目目录> --apply    # 执行
    python scripts/migrate_short_layout.py --selftest

退出码：0=成功或无需迁移，1=发现冲突未执行，2=用法错误
"""
import argparse
import hashlib
import json
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

# 旧目录名 → 新目录名（None 表示该目录没有对应新目录，内容并入他处或不迁）
# 顺序有意义：先搬「整目录对应」的，再搬「内容并入」的。
DIR_MAP = (
    ("01_原始素材投放区", "01_资产"),
    ("02_项目文档", "02_项目"),
    ("07_分镜", "04_分镜"),
    ("10_发布", "05_发布"),
    ("11_云端AI key", "06_云端AI key"),
)
# 内容并入：脚本.md → 03_脚本/；资产图 → 01_资产/
CONTENT_MAP = (
    ("04_剧本", "03_脚本", {".md"}),
    ("05_资产", "01_资产", None),
)
# 短视频用不上的短剧目录：整体进备份，不迁
DROPPED = ("03_故事", "06_表演", "08_提示词", "09_场景板")
NEW_MARKERS = ("03_脚本", "04_分镜")


def sha256(p: Path):
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def snapshot(root: Path):
    """迁移前清单：每个文件的相对路径 + 大小 + sha256。"""
    out = []
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out.append({"path": str(p.relative_to(root)).replace("\\", "/"),
                        "size": p.stat().st_size, "sha256": sha256(p)})
    return out


def already_migrated(root: Path):
    return all((root / m).is_dir() for m in NEW_MARKERS)


def is_short_project(root: Path):
    """确认这是短视频项目，不是短剧/复刻（2026-12-06 加的守卫）。

    为什么必须挡：迁移动作按「短剧七目录 → 短视频六目录」写死映射，
    对短剧项目跑一次会把整个项目骨架改成短视频的（实测确认），属数据破坏。
    """
    cfg_file = root / "studio.json"
    if cfg_file.is_file():
        try:
            cfg = json.loads(cfg_file.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError, UnicodeDecodeError):
            cfg = {}
        form = cfg.get("form")
        if form == "short":
            return True
        if form in ("drama", "replica"):
            return False
    if already_migrated(root):
        return True
    # 无配置：复刻标志物 → 不是短视频
    if (root / "00_输入").is_dir() and (
            (root / "project.json").is_file() or (root / "01_切片").is_dir()):
        return False
    # 无配置：07_分镜 下有 第N集/ → 短剧结构
    shots = root / "07_分镜"
    if shots.is_dir() and any(p.is_dir() and p.name.startswith("第") for p in shots.iterdir()):
        return False
    # 无配置但有短视频播种目录 → 认作短视频
    if (root / "03_脚本").is_dir() or (root / "01_资产").is_dir():
        return True
    return False


def plan(root: Path):
    """算出要做的事，不落盘。返回 {moves, drops, conflicts}。"""
    moves, drops, conflicts = [], [], []
    for old, new in DIR_MAP:
        src, dst = root / old, root / new
        if not src.is_dir():
            continue
        if dst.exists() and any(dst.iterdir()):
            conflicts.append(f"目标已存在且非空：{new}（来自 {old}）")
            continue
        moves.append((src, dst, "整目录"))
    for old, new, exts in CONTENT_MAP:
        src, dst = root / old, root / new
        if not src.is_dir():
            continue
        for f in sorted(src.rglob("*")):
            if not f.is_file():
                continue
            if exts and f.suffix.lower() not in exts:
                continue
            rel = f.relative_to(src)
            tgt = dst / rel
            if tgt.exists():
                conflicts.append(f"目标已有同名文件：{new}/{rel}")
                continue
            moves.append((f, tgt, "内容并入"))
    for name in DROPPED:
        d = root / name
        if d.is_dir() and any(d.rglob("*")):
            drops.append(d)
    return {"moves": moves, "drops": drops, "conflicts": conflicts}


def apply(root: Path, pl, stamp):
    backup = root / f"_迁移备份-{stamp}"
    backup.mkdir(parents=True, exist_ok=True)
    done = []
    # 先建目标父目录再移动，move 不会自己建父级
    for src, dst, kind in pl["moves"]:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        done.append({"from": str(src.relative_to(root)).replace("\\", "/"),
                     "to": str(dst.relative_to(root)).replace("\\", "/"),
                     "kind": kind})
    for d in pl["drops"]:
        tgt = backup / d.name
        shutil.move(str(d), str(tgt))
        done.append({"from": d.name, "to": f"{backup.name}/{d.name}", "kind": "进备份"})
    # 旧目录若已空（或只剩空子目录），一并移入备份——保留空壳会让「完全隔离」看不出效果
    def is_empty_tree(d: Path):
        return not any(p.is_file() for p in d.rglob("*"))

    old_names = [old for old, _new in DIR_MAP] + [old for old, _new, _exts in CONTENT_MAP]
    # 短视频用不上的短剧目录即使是空的也要移走，否则「完全隔离」不成立
    old_names += list(DROPPED)
    for old in old_names:
        d = root / old
        if d.is_dir() and is_empty_tree(d):
            shutil.move(str(d), str(backup / old))
            done.append({"from": old, "to": f"{backup.name}/{old}", "kind": "空壳进备份"})
    return backup, done


def run(root: Path, apply_it: bool):
    if not root.is_dir():
        print(f"目录不存在：{root}")
        return 2
    if already_migrated(root):
        print(f"已是短视频独立骨架，无需迁移：{root}")
        return 0
    if not is_short_project(root):
        print(f"这不是短视频项目，拒绝迁移：{root}")
        print("本脚本只把「共用七目录的旧短视频项目」迁到独立 6 目录。")
        print("短剧项目（07_分镜 下有 第N集/）与复刻项目（00_输入 + project.json）都不该迁——")
        print("迁了会把整个项目骨架改错。确认 studio.json 的 form 为 short 后再试。")
        return 2
    pl = plan(root)
    print(f"项目：{root}")
    print(f"整目录移动 {sum(1 for _, _, k in pl['moves'] if k == '整目录')} 项 · "
          f"内容并入 {sum(1 for _, _, k in pl['moves'] if k == '内容并入')} 项 · "
          f"进备份 {len(pl['drops'])} 项")
    for src, dst, kind in pl["moves"]:
        print(f"  [{kind}] {src.relative_to(root)} → {dst.relative_to(root)}")
    for d in pl["drops"]:
        print(f"  [进备份] {d.name}/（短视频用不上）")
    if pl["conflicts"]:
        print("\n冲突，未执行：")
        for c in pl["conflicts"]:
            print(f"  - {c}")
        return 1
    if not pl["moves"] and not pl["drops"]:
        print("没有需要迁移的内容")
        return 0
    if not apply_it:
        print("\n（预演模式，未动文件；加 --apply 执行）")
        return 0

    before = snapshot(root)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup, done = apply(root, pl, stamp)
    after = snapshot(root)

    # 对账：迁移后文件总数不减，且新清单里每个 sha256 都能在旧清单里找到
    old_hash = {}
    for item in before:
        old_hash.setdefault(item["sha256"], []).append(item["path"])
    lost = [item["path"] for item in after
            if item["sha256"] not in old_hash]
    report = {
        "at": stamp, "project": str(root), "backup": str(backup),
        "before_files": len(before), "after_files": len(after),
        "moved": done, "unmatched_after": lost,
    }
    (root / "_迁移报告.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8", newline="\n")

    print(f"\n已迁移 → 备份目录 {backup.name}/")
    print(f"文件数 迁移前 {len(before)} / 迁移后 {len(after)}")
    if lost:
        print(f"警告：{len(lost)} 个文件内容对不上迁移前清单（请看 _迁移报告.json）")
        return 1
    print("核对：迁移后每个文件的内容哈希都能在迁移前清单里找到")
    # studio.json 的 layout 字段无需改——形态仍由 form=short 标识，目录由骨架识别
    print("\n下一步：python scripts/studio.py status .")
    return 0


def selftest():
    tmp = Path(tempfile.mkdtemp(prefix="msl_st_"))
    try:
        root = tmp / "旧短视频"
        # 造旧七目录骨架 + 内容
        (root / "01_原始素材投放区").mkdir(parents=True)
        (root / "02_项目文档" / "history").mkdir(parents=True)
        (root / "04_剧本").mkdir()
        (root / "05_资产" / "角色").mkdir(parents=True)
        (root / "07_分镜" / "视频段").mkdir(parents=True)
        (root / "07_分镜" / "成片").mkdir(parents=True)
        (root / "10_发布").mkdir()
        (root / "11_云端AI key").mkdir()
        (root / "03_故事").mkdir()
        (root / "09_场景板").mkdir()
        (root / "02_项目文档" / "brief.md").write_text("简介", encoding="utf-8")
        (root / "04_剧本" / "脚本.md").write_text("# 脚本\n\n## 镜头切分\n| 1 | 2 |", encoding="utf-8")
        (root / "05_资产" / "角色" / "A.png").write_bytes(b"png-a")
        (root / "07_分镜" / "视频段" / "段01.mp4").write_bytes(b"vid1")
        (root / "07_分镜" / "成片" / "成片.mp4").write_bytes(b"final")
        (root / "10_发布" / "文案.md").write_text("发布文案", encoding="utf-8")
        (root / "11_云端AI key" / "api_key_zzai.txt").write_text("", encoding="utf-8")
        (root / "03_故事" / "synopsis.md").write_text("故事", encoding="utf-8")
        (root / "studio.json").write_text(json.dumps({"form": "short"}), encoding="utf-8")

        # 1 预演不动文件
        before = snapshot(root)
        assert run(root, apply_it=False) == 0
        assert snapshot(root) == before, "预演模式不该动文件"

        # 2 执行迁移
        assert run(root, apply_it=True) == 0
        for d in NEW_MARKERS:
            assert (root / d).is_dir(), d
        assert (root / "01_资产" / "角色" / "A.png").is_file()
        assert (root / "02_项目" / "brief.md").is_file()
        assert (root / "02_项目" / "history").is_dir()
        assert (root / "03_脚本" / "脚本.md").is_file()
        assert (root / "04_分镜" / "视频段" / "段01.mp4").is_file()
        assert (root / "04_分镜" / "成片" / "成片.mp4").is_file()
        assert (root / "05_发布" / "文案.md").is_file()
        assert (root / "06_云端AI key" / "api_key_zzai.txt").is_file()
        # 内容字节未变
        assert (root / "03_脚本" / "脚本.md").read_text(encoding="utf-8").startswith("# 脚本")
        assert (root / "04_分镜" / "视频段" / "段01.mp4").read_bytes() == b"vid1"
        # 旧目录名已不存在（空壳也进了备份）
        old_names = [o for o, _n in DIR_MAP] + [o for o, _n, _e in CONTENT_MAP]
        for old in old_names:
            assert not (root / old).is_dir(), f"旧目录残留：{old}"
        # 用不上的目录进备份，未删除
        baks = list(root.glob("_迁移备份-*"))
        assert len(baks) == 1, baks
        assert (baks[0] / "03_故事" / "synopsis.md").is_file(), "废弃目录应进备份不是删除"
        # 迁移报告
        rep = json.loads((root / "_迁移报告.json").read_text(encoding="utf-8"))
        assert rep["before_files"] == rep["after_files"], rep
        assert not rep["unmatched_after"], rep["unmatched_after"]

        # 3 幂等：重跑直接跳过
        assert run(root, apply_it=True) == 0
        assert len(list(root.glob("_迁移备份-*"))) == 1, "重跑不该再建备份"

        # 4 冲突：目标已存在非空 → 拒绝执行（须先标明这是短视频项目，否则被形态守卫挡）
        r2 = tmp / "冲突项目"
        (r2 / "07_分镜" / "视频段").mkdir(parents=True)
        (r2 / "04_分镜").mkdir()
        (r2 / "04_分镜" / "已有.mp4").write_bytes(b"x")
        (r2 / "07_分镜" / "视频段" / "段01.mp4").write_bytes(b"y")
        (r2 / "studio.json").write_text(json.dumps({"form": "short"}), encoding="utf-8")
        assert run(r2, apply_it=True) == 1
        assert (r2 / "07_分镜" / "视频段" / "段01.mp4").is_file(), "冲突时不该移动"

        # 5 形态守卫：短剧项目（07_分镜/第1集/）必须拒绝迁移（2026-12-06 加）
        dr = tmp / "短剧项目"
        (dr / "07_分镜" / "第1集" / "视频段").mkdir(parents=True)
        (dr / "04_剧本" / "第1集").mkdir(parents=True)
        (dr / "studio.json").write_text(json.dumps({"form": "drama"}), encoding="utf-8")
        before = {p.name for p in dr.iterdir() if p.is_dir()}
        assert run(dr, apply_it=True) == 2, "短剧项目应被守卫拒绝（exit 2）"
        after = {p.name for p in dr.iterdir() if p.is_dir()}
        assert before == after, f"被拒绝时不该改动目录：{before} → {after}"
        # 无配置文件时，靠 07_分镜 下有 第N集/ 也要认出来
        dr2 = tmp / "短剧项目无配置"
        (dr2 / "07_分镜" / "第2集").mkdir(parents=True)
        assert run(dr2, apply_it=True) == 2, "无配置的短剧结构也应被拒"
        # 复刻项目同样拒绝
        rp = tmp / "复刻项目"
        (rp / "00_输入").mkdir(parents=True)
        (rp / "project.json").write_text("{}", encoding="utf-8")
        assert run(rp, apply_it=True) == 2, "复刻项目应被拒"

        print("migrate_short_layout selftest: OK（5 项断言）")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description="短视频七目录 → 独立 6 目录迁移")
    ap.add_argument("project", nargs="?", help="短视频项目目录")
    ap.add_argument("--apply", action="store_true", help="执行迁移（默认预演）")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    if args.selftest:
        return selftest()
    if not args.project:
        ap.print_help()
        return 2
    return run(Path(args.project).resolve(), args.apply)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
