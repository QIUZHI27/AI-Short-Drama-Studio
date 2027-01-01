#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""短视频项目从共用七目录迁移到独立 7 目录骨架。

背景（2026-12-06）：短视频形态此前与短剧共用同一套七目录名，只能靠 studio.json
的 form 字段区分。用户要求「短剧与短视频完全隔离」后，短视频改用独立骨架：

    01_资产/            ← 01_原始素材投放区
    02_项目/            ← 02_项目文档（含 history/）
    03_脚本/            ← 04_剧本/ 的脚本与附件，08_提示词/ 并入 提示词/
    04_分镜/            ← 07_分镜（视频段/成片/审核/废弃/首帧/音频）
    05_最终成片/        只收已验收主片，不自动选取候选
    06_发布/            ← 10_发布
    07_云端AI key/      ← 11_云端AI key（四个空 Key 文件名不变）

铁律：
  1. **移动非删除**：全程 shutil.move，不 rmtree；旧目录最终落 `02_项目/history/_迁移备份-<时间戳>/`
  2. **幂等**：已是完整独立骨架直接跳过。残缺、混合布局先核对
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
import html
import json
import os
import re
import shutil
import sys
import tempfile
from collections import Counter
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote

if __package__:
    from . import project_files, state_io, studio
else:
    import project_files
    import state_io
    import studio

# 旧目录名 → 新目录名（None 表示该目录没有对应新目录，内容并入他处或不迁）
# 顺序有意义：先搬「整目录对应」的，再搬「内容并入」的。
DIR_MAP = (
    ("01_原始素材投放区", "01_资产"),
    ("02_项目文档", "02_项目"),
    ("07_分镜", "04_分镜"),
    ("10_发布", "06_发布"),
    ("11_云端AI key", "07_云端AI key"),
)
# 保留脚本附件以及提示词的相对目录，不按扩展名丢下字幕或配音稿。
CONTENT_MAP = (
    ("04_剧本", "03_脚本"),
    ("05_资产", "01_资产"),
    ("08_提示词", "03_脚本/提示词"),
)
# 短视频用不上的短剧目录：整体进备份，不迁
DROPPED = ("03_故事", "06_表演", "09_场景板")
OLD_NAMES = tuple(old for old, _ in DIR_MAP + CONTENT_MAP) + DROPPED
NEW_MARKERS = ("03_脚本", "04_分镜")


def sha256(p: Path):
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def entries(folder: Path):
    """逐层检查后再递归，拒绝把链接目标当作项目内容读取、移动。"""
    for path in sorted(folder.iterdir()):
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            raise ValueError(f"发现链接，无法安全迁移：{path}")
        yield path
        if path.is_dir():
            yield from entries(path)
        elif not path.is_file():
            raise ValueError(f"非常规文件，无法核对：{path}")


def snapshot(root: Path):
    """迁移前清单：每个文件的相对路径 + 大小 + sha256。"""
    out = []
    for p in entries(root):
        if p.is_file():
            out.append({"path": str(p.relative_to(root)).replace("\\", "/"),
                        "size": p.stat().st_size, "sha256": sha256(p)})
    return out


def already_migrated(root: Path):
    names = [*studio.SHORT_TOP_DIRS[:4], *(state_io.short_dir(root, k) for k in state_io.SHORT_DIRS)]
    return (all((root / name).is_dir() for name in names)
            and not any((root / name).exists() for name in OLD_NAMES))


def is_short_project(root: Path):
    """确认这是短视频项目，不是短剧/复刻（2026-12-06 加的守卫）。

    为什么必须挡：迁移动作按「短剧七目录 → 短视频独立目录」写死映射，
    对短剧项目跑一次会把整个项目骨架改成短视频的（实测确认），属数据破坏。
    """
    # 复刻、分集目录与短片配置冲突时也不应迁移。
    if (root / "00_输入").is_dir() and (
            (root / "project.json").is_file() or (root / "01_切片").is_dir()):
        return False
    if any(p.is_dir() and studio.EP_RE.fullmatch(p.name)
           for d in ("04_剧本", "07_分镜") for p in (root / d).glob("第*集")):
        return False
    cfg_file = state_io.project_path(root, "studio.json")
    if cfg_file.exists():
        cfg = state_io.strict_json(cfg_file.read_text(encoding="utf-8-sig"))
        return isinstance(cfg, dict) and cfg.get("form") == "short"
    # 无配置但有短视频播种目录 → 认作短视频
    if (root / "03_脚本").is_dir() or (root / "01_资产").is_dir():
        return True
    return False


def check_destinations(root, paths, moves, conflicts):
    """按计划后的路径查重。整目录移动也可能带入同名文件，或把文件放在拟建目录上。"""
    mapping = {src: dst for src, dst, _ in moves}
    files = set()
    dirs = {root / name for name in studio.project_directories("short")}
    for path in paths:
        rel = path.relative_to(root)
        top = root / rel.parts[0]
        dest = mapping.get(path, mapping.get(top, top).joinpath(*rel.parts[1:]))
        if path.is_dir():
            dirs.add(dest)
        else:
            if dest in files:
                conflicts.append(f"多个文件将落在同一位置：{dest.relative_to(root)}")
            files.add(dest)
            dirs.update(dest.parents)
    for dest in sorted(files & dirs):
        conflicts.append(f"文件与目录同名：{dest.relative_to(root)}")


def check_bindings(root, paths, conflicts):
    """不重写路径签名或页面链接。检查根、项目文档、分镜等位置的活动记录。"""
    for path in paths:
        ext = path.suffix.lower()
        if ext not in {".json", ".jsonl", ".html", ".htm", ".md", ".js", ".css"} or not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(p == "history" or p.casefold().endswith("云端ai key") for p in rel.parts):
            continue
        text = html.unescape(unquote(path.read_text(encoding="utf-8-sig")))
        linked = re.search(r"(?:\b(?:href|src|poster)\s*=|url\s*\(|\]\s*[(:])", text, re.I)
        if (ext not in {".json", ".jsonl"} and linked
                or ext != ".md" and any(name in text or json.dumps(name)[1:-1] in text for name in OLD_NAMES)):
            conflicts.append(f"{rel} 含页面链接或引用旧位置，保留原布局并先核对")


def plan(root: Path, paths=None):
    """算出要做的事，不落盘。返回 {moves, drops, conflicts}。"""
    moves, drops, conflicts = [], [], []
    if paths is None:
        paths = list(entries(root))
    check_bindings(root, paths, conflicts)
    for name in OLD_NAMES:
        if (root / name).exists() and not (root / name).is_dir():
            conflicts.append(f"旧目录被文件占用：{name}")
    for name in ("05_发布", "06_云端AI key"):
        if os.path.lexists(root / name):
            conflicts.append(f"混有独立短片目录 {name}，请先核对布局")
    for old, new in DIR_MAP:
        src, dst = root / old, root / new
        if not src.is_dir():
            continue
        if os.path.lexists(dst):
            conflicts.append(f"目标已存在：{new}（来自 {old}）")
            continue
        moves.append((src, dst, "整目录"))
    # 配置与账本随项目迁移。旧评估页面含相对链接，保持原位。
    for name in (*sorted(project_files.CONTROL | project_files.RECORDS), "._tasks.jsonl.lock",
                 "._review_ledger.jsonl.lock", "._continuity.json.lock", "_reviews", "_novel"):
        src, dst = root / name, root / "02_项目" / name
        if not src.exists():
            continue
        if dst.exists() or (root / "02_项目文档" / name).exists():
            conflicts.append(f"项目记录重名：{name}")
        else:
            moves.append((src, dst, "内容并入"))
    if (root / "脚本.md").is_file():
        moves.append((root / "脚本.md", root / "03_脚本/脚本.md", "内容并入"))
    for folder in ("02_项目", "02_项目文档"):
        if (root / folder / "_迁移报告.json").exists():
            conflicts.append(f"已有迁移报告：{folder}/_迁移报告.json")
    for old, new in CONTENT_MAP:
        src, dst = root / old, root / new
        if not src.is_dir():
            continue
        for f in sorted(src.rglob("*")):
            if not f.is_file():
                continue
            rel = f.relative_to(src)
            if (old == "04_剧本" and f.parent == src and f.suffix.lower() in {".txt", ".htm", ".html", ".md"}
                    and project_files.PROMPT.search(f.stem)):
                rel = Path("提示词") / rel
            tgt = dst / rel
            moves.append((f, tgt, "内容并入"))
    check_destinations(root, paths, moves, conflicts)
    for name in DROPPED:
        d = root / name
        if d.is_dir() and any(d.rglob("*")):
            drops.append(d)
    return {"moves": moves, "drops": drops, "conflicts": conflicts}


def apply(root: Path, pl, stamp):
    backup = root / "02_项目/history" / f"_迁移备份-{stamp}"
    if any((root / d / "history" / backup.name).exists() for d in state_io.PROJECT_FOLDERS.values()):
        raise FileExistsError(f"迁移备份已存在：{backup.name}")
    done = []
    # 先建目标父目录再移动，move 不会自己建父级
    for src, dst, kind in pl["moves"]:
        if os.path.lexists(dst):
            raise FileExistsError(f"目标已存在，未覆盖：{dst}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        done.append({"from": str(src.relative_to(root)).replace("\\", "/"),
                     "to": str(dst.relative_to(root)).replace("\\", "/"),
                     "kind": kind})
    for name in studio.project_directories("short"):
        if name == state_io.SHORT_DIRS["final"] and (root / "最终成片").is_dir():
            continue
        (root / name).mkdir(parents=True, exist_ok=True)
    backup.mkdir(parents=True)
    for d in pl["drops"]:
        tgt = backup / d.name
        shutil.move(str(d), str(tgt))
        done.append({"from": d.name, "to": (backup / d.name).relative_to(root).as_posix(), "kind": "进备份"})
    # 旧目录若已空（或只剩空子目录），一并移入备份——保留空壳会让「完全隔离」看不出效果
    def is_empty_tree(d: Path):
        return not any(p.is_file() for p in d.rglob("*"))

    # 短视频用不上的短剧目录即使是空的也要移走，否则「完全隔离」不成立
    for old in OLD_NAMES:
        d = root / old
        if d.is_dir() and is_empty_tree(d):
            shutil.move(str(d), str(backup / old))
            done.append({"from": old, "to": (backup / old).relative_to(root).as_posix(), "kind": "空壳进备份"})
    return backup, done


def run(root: Path, apply_it: bool):
    if not root.is_dir():
        print(f"目录不存在：{root}")
        return 2
    hint = f'预览散落文件：python scripts/studio.py files "{root}"'
    try:
        if root.is_symlink() or getattr(root, "is_junction", lambda: False)():
            raise ValueError("作品根目录不能是链接")
        paths = list(entries(root))
        if not is_short_project(root):
            print(f"无法确认这是共用目录的短视频工程，拒绝迁移：{root}")
            return 2
        if already_migrated(root):
            print(f"已是短视频独立骨架，无需迁移：{root}")
            print(hint)
            return 0
        if any((root / name).exists() for name in NEW_MARKERS):
            raise ValueError("短视频独立目录残缺或混有旧布局")
        if not any((root / name).is_dir() for name in ("04_剧本", "07_分镜")):
            raise ValueError("未找到共用布局的 04_剧本 或 07_分镜，保留原位")
        pl = plan(root, paths)
    except (ValueError, OSError, RecursionError) as exc:
        print(f"未执行迁移。{exc}")
        print(hint)
        return 1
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

    # 两向按哈希计数。相同内容的两份文件也必须全部保留。
    old_hash = Counter(item["sha256"] for item in before)
    new_hash = Counter(item["sha256"] for item in after)
    lost = [item["path"] for item in after if item["sha256"] not in old_hash]
    report = {
        "at": stamp, "project": str(root), "backup": str(backup),
        "before_files": len(before), "after_files": len(after),
        "moved": done, "unmatched_after": lost, "missing_before": dict(old_hash - new_hash),
    }
    with (root / "02_项目/_迁移报告.json").open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")

    print(f"\n已迁移 → 备份目录 {backup.name}/")
    print(f"文件数 迁移前 {len(before)} / 迁移后 {len(after)}")
    if new_hash != old_hash:
        print("警告：迁移前后内容或数量不符，详见 02_项目/_迁移报告.json")
        return 1
    print("核对：迁移后每个文件的内容哈希都能在迁移前清单里找到")
    # studio.json 的 layout 字段无需改——形态仍由 form=short 标识，目录由骨架识别
    print("\n下一步：python scripts/studio.py status .")
    print(hint)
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
        assert (root / "02_项目/studio.json").is_file() and not (root / "studio.json").exists()
        assert not list((root / "05_最终成片").iterdir())
        assert all(p.is_dir() for p in root.iterdir())
        assert (root / "02_项目" / "history").is_dir()
        assert (root / "03_脚本" / "脚本.md").is_file()
        assert (root / "04_分镜" / "视频段" / "段01.mp4").is_file()
        assert (root / "04_分镜" / "成片" / "成片.mp4").is_file()
        assert (root / "06_发布" / "文案.md").is_file()
        assert (root / "07_云端AI key" / "api_key_zzai.txt").is_file()
        # 内容字节未变
        assert (root / "03_脚本" / "脚本.md").read_text(encoding="utf-8").startswith("# 脚本")
        assert (root / "04_分镜" / "视频段" / "段01.mp4").read_bytes() == b"vid1"
        # 旧目录名已不存在（空壳也进了备份）
        for old in OLD_NAMES:
            assert not (root / old).is_dir(), f"旧目录残留：{old}"
        # 用不上的目录进备份，未删除
        baks = list(root.glob("02_项目/history/_迁移备份-*"))
        assert len(baks) == 1, baks
        assert (baks[0] / "03_故事" / "synopsis.md").is_file(), "废弃目录应进备份不是删除"
        # 迁移报告
        rep = json.loads((root / "02_项目/_迁移报告.json").read_text(encoding="utf-8"))
        assert rep["before_files"] == rep["after_files"], rep
        assert not rep["unmatched_after"], rep["unmatched_after"]

        # 3 幂等：重跑直接跳过
        assert run(root, apply_it=True) == 0
        assert len(list(root.glob("02_项目/history/_迁移备份-*"))) == 1, "重跑不该再建备份"

        # 4 冲突：目标已存在非空 → 拒绝执行（须先标明这是短视频项目，否则被形态守卫挡）
        r2 = tmp / "冲突项目"
        (r2 / "07_分镜" / "视频段").mkdir(parents=True)
        (r2 / "04_分镜").mkdir()
        (r2 / "04_分镜" / "已有.mp4").write_bytes(b"x")
        (r2 / "07_分镜" / "视频段" / "段01.mp4").write_bytes(b"y")
        (r2 / "studio.json").write_text(json.dumps({"form": "short"}), encoding="utf-8")
        assert run(r2, apply_it=True) == 1
        assert (r2 / "07_分镜" / "视频段" / "段01.mp4").is_file(), "冲突时不该移动"
        (r2 / "04_分镜" / "已有.mp4").unlink()
        assert plan(r2)["conflicts"], "目标空目录也会导致整目录嵌套"
        (r2 / "04_分镜").rmdir()
        (r2 / "_tasks.jsonl").write_text(json.dumps({"file": "07_分镜/视频段/段01.mp4"}), encoding="utf-8")
        assert plan(r2)["conflicts"], "不能移动旧记录绑定的路径"
        (r2 / "_tasks.jsonl").unlink()
        for name in ("01_原始素材投放区", "05_资产"):
            (r2 / name).mkdir()
            (r2 / name / "同名.png").touch()
        assert plan(r2)["conflicts"], "不同来源合入资产目录时不得覆盖同名文件"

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
    ap = argparse.ArgumentParser(description="短视频七目录 → 独立 7 目录迁移")
    ap.add_argument("project", nargs="?", help="短视频项目目录")
    ap.add_argument("--apply", action="store_true", help="执行迁移（默认预演）")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    if args.selftest:
        return selftest()
    if not args.project:
        ap.print_help()
        return 2
    return run(Path(args.project).absolute(), args.apply)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
