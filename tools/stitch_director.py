"""MiniMax H3 Director segments 模式自动拼整片。

背景：exportMode=segments 时每段写 output/minimax_seg_export/<时间戳>/seg_NNNN.mp4，
SaveVideo 拿不到整片；exportMode=all 又要一次性 torch.cat 整条时间线（1920x1088x4880
帧 = 113.9 GiB，47 GiB 机器必崩）。本脚本补齐这两者之间缺的那一环：段齐后自动拼成
整片，视频零重编码，音轨从源片一次性配回。

拼接口径（与项目一采/二采 assemble 同源）：
  · concat demuxer 只拼视频（-c:v copy，不重编码）
  · 拼前先剥掉每段音轨：段容器时长 3.0000s 而视频流只有 2.9608s（音轨更长），
    concat 按容器时长累加会给每处接缝留约 39ms 空档，41 段累积约 1.6s 卡顿
  · 音轨不拼各段（每段 AAC 有 23.2ms priming，41 段漂移约 950ms）
  · 音轨从源片一次性配回，apad+atrim 精确对齐到视频总帧时长
  · 不用 -shortest：音轨短于视频时会砍掉视频帧（实测 189→185）

用法:
  python tools/stitch_director.py                         # 拼最新一次 run
  python tools/stitch_director.py --audio <源片.mp4>      # 指定音轨来源
  python tools/stitch_director.py --check-only            # 只校验不拼
  python tools/stitch_director.py --watch --expect 41 --audio <源片.mp4>
  python tools/stitch_director.py --selftest              # 自检

退出码：0 成功/校验通过；1 有问题；2 用法错误。
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_OUTPUT_ROOT = Path(r"D:/ComfyUI-aki-v3.2/ComfyUI/output")
RUN_ROOT_NAME = "minimax_seg_export"

# 只有正片段参与拼接：排除 _pre(一采) / _pN(第N轮精修) / _facepre(修脸前)
SEG_RE = re.compile(r"^seg_(\d{4})\.mp4$")


def _run(cmd: list[str], *, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, encoding="utf-8", check=check)


def find_latest_run(root: Path) -> Path | None:
    base = root / RUN_ROOT_NAME
    if not base.is_dir():
        return None
    runs = [d for d in base.iterdir() if d.is_dir() and not d.name.startswith("_")]
    if not runs:
        return None
    return max(runs, key=lambda d: d.stat().st_mtime)


def collect_segments(run_dir: Path) -> tuple[list[tuple[int, Path]], list[str]]:
    """返回 ([(段号, 路径)] 按段号升序, 问题列表)。"""
    found: dict[int, Path] = {}
    for p in run_dir.iterdir():
        if not p.is_file():
            continue
        m = SEG_RE.match(p.name)
        if m:
            found[int(m.group(1))] = p
    problems: list[str] = []
    if not found:
        return [], [f"{run_dir} 下没有 seg_NNNN.mp4"]
    idxs = sorted(found)
    if idxs[0] != 1:
        problems.append(f"段号不是从 0001 开始（最小 {idxs[0]:04d}）")
    gaps = [i for i in range(1, idxs[-1] + 1) if i not in found]
    if gaps:
        problems.append("缺段: " + ", ".join(f"{g:04d}" for g in gaps))
    return [(i, found[i]) for i in idxs if i in found], problems


def probe(path: Path, *, count_frames: bool = False) -> dict:
    sel = "stream=width,height,r_frame_rate" + (",nb_read_frames" if count_frames else "")
    cmd = ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", sel, "-of", "json"]
    if count_frames:
        cmd.insert(1, "-count_frames")
    out = _run(cmd + [str(path)], check=True)
    st = json.loads(out.stdout)["streams"][0]
    num, _, den = st["r_frame_rate"].partition("/")
    info = {"width": int(st["width"]), "height": int(st["height"]),
            "fps": float(num) / float(den or 1)}
    if count_frames:
        info["frames"] = int(st["nb_read_frames"])
    return info


def verify_uniform(segs: list[tuple[int, Path]]) -> tuple[dict, list[str]]:
    """所有段分辨率/帧率必须一致，否则 -c:v copy 拼接会失败或错位。"""
    problems: list[str] = []
    first = probe(segs[0][1])
    for num, path in segs[1:]:
        info = probe(path)
        for key in ("width", "height"):
            if info[key] != first[key]:
                problems.append(f"seg_{num:04d} 的 {key}={info[key]} 与首段 {first[key]} 不一致")
        if abs(info["fps"] - first["fps"]) > 1e-3:
            problems.append(f"seg_{num:04d} 的 fps={info['fps']:.4f} 与首段 {first['fps']:.4f} 不一致")
    return first, problems


def has_audio_stream(path: Path) -> bool:
    out = _run(["ffprobe", "-v", "error", "-select_streams", "a",
                "-show_entries", "stream=index", "-of", "csv=p=0", str(path)])
    return bool(out.stdout.strip())


def count_frames(segs: list[tuple[int, Path]]) -> int:
    return sum(probe(path, count_frames=True)["frames"] for _, path in segs)


def strip_audio(run_dir: Path, segs: list[tuple[int, Path]]) -> list[tuple[int, Path]]:
    """剥掉每段音轨，让容器时长等于视频时长（否则接缝留空档）。"""
    pon = run_dir / "_video_only"
    pon.mkdir(exist_ok=True)
    out: list[tuple[int, Path]] = []
    for num, path in segs:
        dest = pon / f"v_{num:04d}.mp4"
        src_mtime = path.stat().st_mtime
        if dest.is_file() and dest.stat().st_mtime >= src_mtime:
            out.append((num, dest))
            continue
        proc = _run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                     "-i", str(path), "-map", "0:v:0", "-c", "copy", "-an", str(dest)])
        if proc.returncode != 0:
            raise RuntimeError(f"剥离 seg_{num:04d} 音轨失败: {(proc.stderr or '')[-500:]}")
        out.append((num, dest))
    return out


def concat_segment_audio(run_dir: Path, segs: list[tuple[int, Path]],
                         total_frames: int, fps: float) -> Path | None:
    """无源片音轨时的兜底：把各段音轨按序 concat 成一条。

    各段 AAC 带 23.2ms priming，N 段会漂移约 23.2*N ms（41 段约 950ms）。
    内容正确，但音画会渐进错位，只在拿不到源片时使用。
    """
    acts: list[Path] = []
    for num, path in segs:
        if not has_audio_stream(path):
            return None
        dest = run_dir / "_audio_only" / f"a_{num:04d}.m4a"
        dest.parent.mkdir(exist_ok=True)
        if not (dest.is_file() and dest.stat().st_mtime >= path.stat().st_mtime):
            proc = _run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                         "-i", str(path), "-map", "0:a:0", "-c:a", "aac",
                         "-b:a", "192k", str(dest)])
            if proc.returncode != 0:
                return None
        acts.append(dest)
    list_file = run_dir / "_audio_list.txt"
    list_file.write_text("".join(f"file '{p.as_posix()}'\n" for p in acts), encoding="utf-8")
    out = run_dir / "_audio_only" / "audio_concat.m4a"
    video_dur = total_frames / fps
    proc = _run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                 "-f", "concat", "-safe", "0", "-i", str(list_file),
                 "-af", f"apad,atrim=0:{video_dur:.6f}", "-c:a", "aac",
                 "-b:a", "192k", "-ar", "44100", str(out)])
    list_file.unlink(missing_ok=True)
    return out if proc.returncode == 0 and out.is_file() else None


def stitch(segs: list[tuple[int, Path]], out_path: Path, *,
           audio: Path | None, fps: float, total_frames: int) -> int:
    run_dir = segs[0][1].parent

    use_source_audio = audio is not None and audio.is_file() and has_audio_stream(audio)
    # 无源片时从各段音轨兜底；段本身没音轨就是真的没音轨，交给核验报错
    fallback = None if use_source_audio else concat_segment_audio(
        run_dir, segs, total_frames, fps)
    if not use_source_audio and fallback is not None:
        print("警告: 未提供源片音轨，改用各段音轨拼接；每段 AAC priming 会累积约 23ms，"
              "音画会渐进错位。要精确对齐请用 --audio 指定源片。", file=sys.stderr)

    try:
        video_segs = strip_audio(run_dir, segs)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    list_file = run_dir / "_stitch_list.txt"
    list_file.write_text("".join(f"file '{p.as_posix()}'\n" for _, p in video_segs),
                        encoding="utf-8")

    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
           "-f", "concat", "-safe", "0", "-i", str(list_file)]

    audio_src = audio if use_source_audio else fallback
    if audio_src is not None:
        cmd += ["-i", str(audio_src), "-map", "0:v:0", "-map", "1:a:0"]
    else:
        cmd += ["-map", "0:v:0"]

    cmd += ["-c:v", "copy", "-r", f"{fps:.6f}"]

    if audio_src is not None:
        video_dur = total_frames / fps
        # 不用 -shortest：音轨短于视频时它会砍掉视频帧（实测 189→185）
        cmd += ["-c:a", "aac", "-b:a", "192k", "-ar", "44100",
                "-af", f"apad,atrim=0:{video_dur:.6f}"]

    cmd += ["-movflags", "+faststart", str(out_path)]

    proc = _run(cmd)
    if proc.returncode != 0:
        print("ffmpeg 失败:\n" + (proc.stderr or "")[-3000:], file=sys.stderr)
        return 1
    try:
        list_file.unlink()
    except OSError:
        pass
    return 0


def verify_output(path: Path, *, expect_frames: int, fps: float) -> tuple[bool, list[str]]:
    out = _run(["ffprobe", "-v", "error", "-count_frames",
                "-show_entries",
                "stream=codec_type,codec_name,width,height,r_frame_rate,nb_read_frames,duration",
                "-show_entries", "format=duration,size", "-of", "json", str(path)], check=True)
    d = json.loads(out.stdout)
    v = next(s for s in d["streams"] if s["codec_type"] == "video")
    a = next((s for s in d["streams"] if s["codec_type"] == "audio"), None)
    got = int(v["nb_read_frames"])
    problems: list[str] = []
    if got != expect_frames:
        problems.append(f"帧数 {got} != 期望 {expect_frames}")
    if a is None:
        problems.append("没有音轨")
    elif abs(float(a["duration"]) - float(v["duration"])) > 0.2:
        problems.append(f"音轨 {a['duration']}s 与视频 {v['duration']}s 不同步")
    print(f"  视频: {v['codec_name']} {v['width']}x{v['height']} {got} 帧 "
          f"{float(v['duration']):.3f}s  {int(d['format']['size']) / 2**20:.1f} MB")
    if a:
        print(f"  音轨: {a['codec_name']} {float(a['duration']):.3f}s")
    return not problems, problems


def check_frame_gaps(path: Path, *, tolerance: float = 1.5) -> list[str]:
    """帧间隔不得出现 >1.5 倍标准间隔的跳空（接缝漏帧会在这里暴露）。"""
    out = _run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                "-show_entries", "packet=pts_time", "-of", "csv=p=0", str(path)])
    ts = sorted(float(x) for x in out.stdout.split() if x.strip())
    if len(ts) < 3:
        return []
    gaps = [ts[i + 1] - ts[i] for i in range(len(ts) - 1)]
    nominal = sorted(gaps)[len(gaps) // 2]
    bad = [(round(ts[i], 3), round(gaps[i], 4))
           for i in range(len(gaps)) if gaps[i] > nominal * tolerance]
    if bad:
        return [f"帧间隔跳空 {len(bad)} 处（标准 {nominal*1000:.1f}ms）: {bad[:5]}"]
    return []


def run_once(args, run_dir: Path | None) -> int:
    root = Path(args.output_root)
    run_dir = run_dir or find_latest_run(root)
    if run_dir is None:
        print(f"没有找到 {root / RUN_ROOT_NAME} 下的 run 目录", file=sys.stderr)
        return 1
    print(f"run 目录: {run_dir}")

    segs, problems = collect_segments(run_dir)
    if not segs:
        print("\n".join(problems), file=sys.stderr)
        return 1
    info, uniform_problems = verify_uniform(segs)
    problems += uniform_problems
    print(f"  找到 {len(segs)} 段, {info['width']}x{info['height']} @ {info['fps']:.2f} fps")

    if problems:
        print("校验未通过:", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    if args.check_only:
        print("校验通过（--check-only 不拼接）")
        return 0

    total = count_frames(segs)
    print(f"  合计 {total} 帧 / {total / info['fps']:.3f}s")

    out = Path(args.out) if args.out else run_dir / "整片.mp4"
    rc = stitch(segs, out, audio=Path(args.audio) if args.audio else None,
                fps=info["fps"], total_frames=total)
    if rc != 0:
        return rc

    ok, out_problems = verify_output(out, expect_frames=total, fps=info["fps"])
    gaps = check_frame_gaps(out)
    out_problems += gaps
    print(f"输出: {out}")
    if out_problems:
        print("核验失败:", file=sys.stderr)
        for p in out_problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    print("核验通过")
    return 0


def watch(args) -> int:
    expect = args.expect
    print(f"watch 模式：等待 {expect} 段（每 {args.interval}s 检查一次，Ctrl+C 退出）")
    last_count = -1
    stable = 0
    while True:
        run_dir = find_latest_run(Path(args.output_root))
        if run_dir is not None:
            segs, _ = collect_segments(run_dir)
            n = len(segs)
            if n != last_count:
                print(f"  [{time.strftime('%H:%M:%S')}] {run_dir.name}: {n}/{expect} 段")
                last_count = n
                stable = 0
            else:
                stable += 1
            if n >= expect and stable >= 2:
                print(f"段已齐（{n}），开始拼接")
                return run_once(args, run_dir)
        elif last_count != 0:
            print(f"  [{time.strftime('%H:%M:%S')}] 等待 run 目录出现…")
            last_count = 0
        time.sleep(args.interval)


def selftest() -> int:
    """自检：用真实像素构造 3 段统一参数夹具，验证拼接结果。"""
    import tempfile

    def ff(args2: list[str]) -> None:
        subprocess.run(args2, check=True, capture_output=True)

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        run = root / RUN_ROOT_NAME / "20261209_000000"
        run.mkdir(parents=True)

        # 造 3 段：纯色 + 不同时长，参数与 Director 段导出一致
        # 段容器故意让音轨比视频长（模仿真实段：视频 2.96s / 容器 3.0s）
        specs = [(1, 71, "red"), (2, 71, "green"), (3, 47, "blue")]
        for num, frames, color in specs:
            dur_v = frames / 23.98
            dur_a = dur_v + 0.04  # 音轨更长，复现容器时长 > 视频时长
            ff(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", f"color=c={color}:s=192x108:r=23.976:d={dur_v:.4f}",
                "-f", "lavfi", "-i", f"sine=frequency=440:duration={dur_a:.4f}",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
                "-c:a", "aac", "-b:a", "128k", "-shortest",
                str(run / f"seg_{num:04d}.mp4")])

        # 1) 缺段检测：删掉 0002 应报缺段
        (run / "seg_0002.mp4").rename(run / "_hidden.mp4")
        segs, probs = collect_segments(run)
        assert probs and "缺段" in probs[0], f"[1] 缺段未检出: {probs}"
        (run / "_hidden.mp4").rename(run / "seg_0002.mp4")
        print("[1] PASS 缺段检出")

        # 2) _pre/_p2/_facepre 不参与拼接
        (run / "seg_0004_pre.mp4").write_bytes(b"")
        (run / "seg_0002_p2.mp4").write_bytes(b"")
        (run / "seg_0001_facepre.mp4").write_bytes(b"")
        segs, probs = collect_segments(run)
        assert [n for n, _ in segs] == [1, 2, 3], f"[2] 附属文件混入: {segs}"
        assert not probs, f"[2] 误报: {probs}"
        for f in ("seg_0004_pre.mp4", "seg_0002_p2.mp4", "seg_0001_facepre.mp4"):
            (run / f).unlink()
        print("[2] PASS 只取正片段")

        # 3) 全流程拼接 + 帧数/帧间隔校验
        args = argparse.Namespace(output_root=str(root), run=str(run), audio="",
                                  out="", check_only=False)
        rc = run_once(args, run)
        assert rc == 0, f"[3] 拼接失败 rc={rc}"
        out = run / "整片.mp4"
        assert out.is_file(), "[3] 未产出整片"
        expect = 71 + 71 + 47
        info = probe(out, count_frames=True)
        assert info["frames"] == expect, f"[3] 帧数 {info['frames']} != {expect}"
        gaps = check_frame_gaps(out)
        assert not gaps, f"[3] 帧间隔跳空: {gaps}"
        print(f"[3] PASS 拼接 {expect} 帧、帧间隔连续")

        # 4) 零重编码：成片与源段同帧像素一致
        def frame_md5(path: Path, ss: str) -> str:
            import hashlib
            # rawvideo 是二进制，必须按字节读；文本模式会损坏数据
            proc = subprocess.run(
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", ss,
                 "-i", str(path), "-frames:v", "1", "-f", "rawvideo",
                 "-pix_fmt", "rgb24", "-"],
                capture_output=True,
            )
            return hashlib.md5(proc.stdout).hexdigest()

        seg_md5 = frame_md5(run / "seg_0001.mp4", "1.0")
        out_md5 = frame_md5(out, "1.0")
        assert seg_md5 == out_md5, f"[4] 像素被重编码（段 {seg_md5} != 成片 {out_md5}）"
        print("[4] PASS 零重编码（同帧像素 md5 相同）")

        # 5) 音轨不拼各段：成片只有 1 条音轨且时长对齐视频
        o = _run(["ffprobe", "-v", "error", "-show_entries",
                  "stream=codec_type,duration", "-of", "json", str(out)], check=True)
        streams = json.loads(o.stdout)["streams"]
        audios = [s for s in streams if s["codec_type"] == "audio"]
        videos = [s for s in streams if s["codec_type"] == "video"]
        assert len(audios) == 1, f"[5] 音轨数 {len(audios)} != 1"
        assert abs(float(audios[0]["duration"]) - float(videos[0]["duration"])) < 0.2, \
            f"[5] 音轨 {audios[0]['duration']} 与视频 {videos[0]['duration']} 不对齐"
        print("[5] PASS 单音轨且与视频时长对齐")

    print("\n自检全部通过")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--output-root", default=str(DEFAULT_OUTPUT_ROOT))
    ap.add_argument("--run", default="", help="指定 run 目录（默认取最新）")
    ap.add_argument("--audio", default="", help="源片路径，用于配回音轨")
    ap.add_argument("--out", default="", help="输出路径（默认 <run>/整片.mp4）")
    ap.add_argument("--check-only", action="store_true", help="只校验不拼接")
    ap.add_argument("--watch", action="store_true", help="守着目录，段齐后自动拼")
    ap.add_argument("--expect", type=int, default=0, help="watch 模式下期望段数")
    ap.add_argument("--interval", type=int, default=30, help="watch 轮询间隔秒")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()

    if args.selftest:
        return selftest()

    if args.watch:
        if args.expect <= 0:
            print("--watch 需要 --expect <段数>", file=sys.stderr)
            return 2
        try:
            return watch(args)
        except KeyboardInterrupt:
            print("\n已中断")
            return 130

    return run_once(args, Path(args.run) if args.run else None)


if __name__ == "__main__":
    sys.exit(main())
