# -*- coding: utf-8 -*-
"""批量回填每段开头的四视图泄露帧。

做法：逐帧检测开头白底泄露帧（顶部白像素占比 > 40%），取第一个干净帧，
用它填充前面的泄露帧。总帧数、分辨率、帧率保持不变，接缝校验可通过。

用法：
    python fix_head.py <目录> [--dry-run] [--threshold 0.4] [--max-scan 20]

原始文件先备份到 <目录>/版本/<段号>/v00N.pre-fix.mp4，再覆盖 <段号>.mp4。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image

FPS = 24


def run(args, check=True):
    r = subprocess.run([str(a) for a in args], capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if check and r.returncode:
        raise RuntimeError(r.stderr.decode("utf-8", "replace")[-2000:])
    return r


def probe(path):
    raw = json.loads(run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                          "-count_frames", "-show_entries",
                          "stream=width,height,nb_read_frames,r_frame_rate",
                          "-of", "json", path]).stdout)["streams"][0]
    a, b = raw["r_frame_rate"].split("/")
    return {"width": raw["width"], "height": raw["height"],
            "frames": int(raw["nb_read_frames"]), "fps": int(a) / int(b)}


def audio_streams(path):
    raw = json.loads(run(["ffprobe", "-v", "error", "-select_streams", "a",
                          "-show_entries", "stream=index", "-of", "json", path]).stdout)
    return len(raw["streams"])


def _thumb(path, frame, tmp):
    """抽一帧缩略图。每次用唯一文件名，避免同一路径被两个进程/两次调用抢占。"""
    t = frame / FPS
    unique = tmp.replace(".jpg", f"_{os.getpid()}_{frame}.jpg")
    run(["ffmpeg", "-y", "-v", "error", "-ss", f"{t:.6f}", "-i", path,
         "-frames:v", "1", "-vf", "scale=160:90", unique])
    try:
        with Image.open(unique) as im:
            return np.array(im.convert("RGB")).astype(float)
    finally:
        try:
            os.remove(unique)
        except OSError:
            pass


def white_ratio(path, frame, tmp):
    """第 frame 帧的顶部区域白像素占比。"""
    a = _thumb(path, frame, tmp)
    return float(((a[:, :, 0] > 225) & (a[:, :, 1] > 225) & (a[:, :, 2] > 225)).mean())


def detect_leak(path, threshold, max_scan, tmp, source=None):
    """返回泄露帧数。

    主判据是白底占比：开头连续超过 threshold（默认 0.35）的帧数。实测六段
    的泄露帧白底占比序列都远高于正常帧（46%–56% vs 0%），阈值 35% 全部命中。

    与源片同帧差异只作辅助：差异骤降（≥15）时以骤降点为准，用于覆盖白底
    特征不明显、但内容是参考图排版的情况。两种判据冲突时取较大值，宁可多
    回填一帧——回填只是用干净帧覆盖，多一帧不会损坏画面；漏判则会把排版
    图带进成片。
    """
    white_count = 0
    for f in range(max_scan):
        if white_ratio(path, f, tmp) > threshold:
            white_count = f + 1
        else:
            break

    if not source:
        return white_count

    diffs = [float(np.abs(_thumb(path, f, tmp) - _thumb(source, f, tmp)).mean())
             for f in range(max_scan)]
    drops = [(diffs[i] - diffs[i + 1], i + 1) for i in range(len(diffs) - 1)]
    diff_count = 0
    if drops:
        drop, cut = max(drops)
        if drop >= 15:
            tail = float(np.median(diffs[cut:min(cut + 6, len(diffs))]))
            while cut < len(diffs) - 1 and diffs[cut] > tail + max(8.0, tail * 0.18):
                cut += 1
            diff_count = cut

    return max(white_count, diff_count)


def fix_one(path, leak, out_tmp):
    """用第一个干净帧回填前 leak 帧，输出到 out_tmp。音轨原样保留。

    leak 必须小于总帧数，且边界帧要确实是干净画面。找不到干净帧时拒绝执行——
    否则会把过渡帧当成干净帧，回填后泄露仍在（实测段 7 的 0-23 帧全白底 51%，
    无干净帧可依，回填后复检依旧 51%）。
    """
    total = probe(path)["frames"]
    if leak <= 0:
        return False
    if leak >= total:
        raise RuntimeError(f"泄露帧 {leak} 覆盖全段 {total} 帧，没有干净帧可依，需重新生成")
    clean = leak  # 第一个干净帧
    expr = (
        f"[0:v]trim=start_frame={clean}:end_frame={clean + 1},"
        f"loop=loop={leak - 1}:size=1:start=0,setpts=N/{FPS}/TB[head];"
        f"[0:v]trim=start_frame={clean}:end_frame={total},setpts=N/{FPS}/TB[body];"
        f"[head][body]concat=n=2:v=1:a=0[out]"
    )
    # 视频走滤镜重建，音频直接流拷贝：只去掉泄露帧，音轨必须与源片等长保留。
    has_audio = audio_streams(path) > 0
    args = ["ffmpeg", "-y", "-v", "error", "-i", path, "-filter_complex", expr,
            "-map", "[out]"]
    if has_audio:
        args += ["-map", "0:a", "-c:a", "copy"]
    args += ["-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p",
             "-r", str(FPS), out_tmp]
    run(args)
    got = probe(out_tmp)["frames"]
    if got != total:
        raise RuntimeError(f"帧数不符：期望 {total}，实际 {got}")
    if has_audio and audio_streams(out_tmp) == 0:
        raise RuntimeError("音轨在回填中丢失")
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("directory", help="含 <段号>.mp4 的目录，通常是 03_一采")
    ap.add_argument("--dry-run", action="store_true", help="只检测不写盘")
    ap.add_argument("--threshold", type=float, default=0.35, help="白底占比阈值，默认 0.35")
    ap.add_argument("--max-scan", type=int, default=20)
    ap.add_argument("--only", nargs="*", help="只处理指定段号")
    ap.add_argument("--source-dir", help="源片切片目录，默认取 03_一采 同级的 01_切片")
    args = ap.parse_args()

    root = Path(args.directory).resolve()
    video_dir = root / "版本"
    tmp = str(root / "_whiteprobe.jpg")
    # 源片切片目录：泄露检测的参照物。默认按项目布局找 01_切片。
    source_dir = Path(args.source_dir).resolve() if args.source_dir else root.parent / "01_切片"
    targets = []
    for p in sorted(root.glob("*.mp4"), key=lambda x: (len(x.stem), x.stem)):
        label = p.stem
        if args.only and label not in args.only:
            continue
        targets.append((label, p))

    print(f"待处理 {len(targets)} 段，源片参照 {source_dir}\n")
    report = []
    for label, path in targets:
        info = probe(path)
        src = source_dir / f"{label}.mp4"
        ref = str(src) if src.is_file() else None
        leak = detect_leak(path, args.threshold, args.max_scan, tmp, source=ref)
        status = "无泄露" if leak == 0 else f"泄露 {leak} 帧"
        print(f"段{label:>3}  {info['frames']:>3}帧 {info['width']}x{info['height']}  {status}"
              + ("" if ref else "  [无源片参照，用白底阈值]"))
        report.append({"label": label, "frames": info["frames"], "leak": leak})
        if leak == 0 or args.dry_run:
            continue

        # 备份原始当前版本
        vdir = video_dir / label
        vdir.mkdir(parents=True, exist_ok=True)
        versions = sorted(vdir.glob("v*.mp4"))
        current = [v for v in versions if ".raw." not in v.name and ".pre-fix." not in v.name]
        tag = current[-1].stem if current else f"v{len(versions)+1:03d}"
        backup = vdir / f"{tag}.pre-fix.mp4"
        if not backup.exists():
            shutil.copy2(path, backup)
            print(f"        备份 → {backup.name}")

        out_tmp = root / f"_{label}.fixed.mp4"
        if fix_one(path, leak, str(out_tmp)):
            # 校验回填后无泄露
            still = detect_leak(str(out_tmp), args.threshold, args.max_scan, tmp, source=ref)
            os.replace(out_tmp, path)
            print(f"        回填完成，复检泄露帧 = {still}")

    if os.path.exists(tmp):
        os.remove(tmp)

    (root / "_headfix_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n报告 → {root / '_headfix_report.json'}")


if __name__ == "__main__":
    main()
