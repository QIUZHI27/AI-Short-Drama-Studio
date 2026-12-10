# -*- coding: utf-8 -*-
"""持续监视一采目录，每段成片一落盘就自动回填头帧泄露。

用法：
    python watch_head_leak.py "<项目>/03_一采" [--interval 20]

行为：
- 轮询 <目录>/*.mp4，记录每个文件的 (size, mtime)
- 发现新文件或文件被更新（finalize 会覆盖写），先等文件大小稳定，再跑回填
- 回填用 fix_head_leak 的逻辑，成功后在 <目录>/_auto_fix.log 追加一行
- 已回填过的文件按 sha256 记账，避免重复处理

不依赖 swap_project 的项目锁，独立于 runner 运行。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fix_head_leak as fhl   # 复用检测/回填逻辑


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def stable(path: Path, wait=3.0) -> bool:
    """文件大小在 wait 秒内不再变化，视为写盘结束。"""
    try:
        a = path.stat().st_size
    except OSError:
        return False
    time.sleep(wait)
    try:
        return path.stat().st_size == a
    except OSError:
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("directory")
    ap.add_argument("--interval", type=float, default=20.0, help="轮询间隔秒")
    ap.add_argument("--source-dir", help="源片切片目录，默认同级 01_切片")
    ap.add_argument("--threshold", type=float, default=0.35)
    ap.add_argument("--max-scan", type=int, default=20)
    args = ap.parse_args()

    root = Path(args.directory).resolve()
    source_dir = Path(args.source_dir).resolve() if args.source_dir else root.parent / "01_切片"
    ledger_path = root / "_auto_fix.json"
    log_path = root / "_auto_fix.log"
    tmp = str(root / "_watchprobe.jpg")

    ledger = json.loads(ledger_path.read_text(encoding="utf-8")) if ledger_path.is_file() else {}

    def log(msg):
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {msg}"
        print(line, flush=True)
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(line + "\n")

    log(f"开始监视 {root}（源片参照 {source_dir}，间隔 {args.interval}s）")

    while True:
        for path in sorted(root.glob("*.mp4"), key=lambda p: (len(p.stem), p.stem)):
            if path.name.startswith("_"):
                continue
            label = path.stem
            if not stable(path):
                continue
            digest = sha(path)
            if ledger.get(label) == digest:
                continue        # 这一版已经处理过

            src = source_dir / f"{label}.mp4"
            ref = str(src) if src.is_file() else None
            try:
                leak = fhl.detect_leak(str(path), args.threshold, args.max_scan, tmp, source=ref)
            except Exception as exc:
                log(f"段{label} 检测失败：{exc}")
                continue

            if leak == 0:
                ledger[label] = digest
                log(f"段{label} 无泄露，跳过")
                continue

            vdir = root / "版本" / label
            vdir.mkdir(parents=True, exist_ok=True)
            versions = sorted(vdir.glob("v*.mp4"))
            current = [v for v in versions if ".raw." not in v.name and ".pre-fix." not in v.name]
            tag = current[-1].stem if current else f"v{len(versions)+1:03d}"
            backup = vdir / f"{tag}.pre-fix.mp4"
            if not backup.exists():
                import shutil
                shutil.copy2(path, backup)

            out_tmp = root / f"_{label}.autofix.mp4"
            try:
                fhl.fix_one(str(path), leak, str(out_tmp))
            except Exception as exc:
                log(f"段{label} 回填失败：{exc}")
                if out_tmp.exists():
                    out_tmp.unlink()
                continue

            # 替换时若被占用则重试
            for attempt in range(6):
                try:
                    os.replace(out_tmp, path)
                    break
                except PermissionError:
                    time.sleep(3)
            else:
                log(f"段{label} 替换被占用，放弃本次（下次轮询重试）")
                continue

            still = fhl.detect_leak(str(path), args.threshold, args.max_scan, tmp, source=ref)
            ledger[label] = sha(path)
            ledger_path.write_text(json.dumps(ledger, ensure_ascii=False, indent=1), encoding="utf-8")
            log(f"段{label} 已回填 {leak} 帧 → 复检 {still} 帧")

        time.sleep(args.interval)


if __name__ == "__main__":
    main()
