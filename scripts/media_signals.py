"""本地视频信号检查。CUDA 解码、缩放与统计，FFmpeg 输出 NV12 和原采样率的分声道 PCM。

inspect_media(path, samples=[]) 返回可序列化报告；可选列表另收按时间抽取的 CUDA RGB 帧。
帧号从 1 开始，秒数以视频首帧为零，区间左闭右开。信号只提示复核，不判断剪辑意图。
"""
import bisect
import importlib
import json
import math
import queue
import re
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager
from fractions import Fraction
from pathlib import Path

THRESHOLDS = {
    "black_luma": 0.06, "black_fraction": 0.98, "black_seconds": 0.2,
    "freeze_delta": 0.002, "freeze_seconds": 0.75,
    "cut_delta": 0.35, "flash_return_delta": 0.08, "flash_luma_jump": 0.25,
    "silence_peak": 0.001, "silence_seconds": 0.5, "window_ms": 20,
    "clip_peak": 0.999, "clip_run_samples": 3, "av_seconds": 0.1,
}
MAX_SECONDS = 1800
MAX_FRAMES = 120_000
MAX_FINDINGS = 256
EDGE = 448
BATCH = 16


class _Unavailable(Exception):
    """不在报告中回显 FFmpeg 日志、任意文件名或系统环境。"""


def _require(ok, reason):
    if not ok:
        raise _Unavailable(reason)


def _remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError
    return seconds


def _number(value, default=0.0):
    try:
        n = float(value)
    except (ValueError, TypeError):
        return default
    return n if math.isfinite(n) else default


def _probe(path, deadline):
    fields = ("stream=index,codec_type,codec_name,width,height,duration,start_time,"
              "nb_frames,color_range,color_space,sample_rate,channels,sample_aspect_ratio"
              ":stream_side_data=rotation:format=duration,start_time")
    result = subprocess.run(["ffprobe", "-v", "error", "-protocol_whitelist", "file",
                             "-show_entries", fields, "-of", "json", str(path)],
                            stdin=subprocess.DEVNULL, capture_output=True, check=False, timeout=_remaining(deadline))
    _require(not result.returncode, "ffprobe 无法读取媒体信息")
    data = json.loads(result.stdout)
    streams = data.get("streams", [])
    video = next((s for s in streams if s["codec_type"] == "video"), None)
    audio = next((s for s in streams if s["codec_type"] == "audio"), None)
    _require(video, "未找到视频流")
    duration = _number(video.get("duration")) or _number(data.get("format", {}).get("duration"))
    _require(0 < duration <= MAX_SECONDS and _number(video.get("nb_frames")) <= MAX_FRAMES,
             "缺少有效时长，或视频超过 30 分钟 / 120000 帧")
    return video, audio, duration


def _geometry(video):
    width, height = int(video["width"]), int(video["height"])
    _require(0 < width <= 8192 and 0 < height <= 8192, "视频分辨率超出支持范围")
    aspect = video.get("sample_aspect_ratio", "1:1")
    if re.fullmatch(r"[1-9]\d*:[1-9]\d*", aspect):
        aspect = Fraction(aspect.replace(":", "/"))
        width = max(1, round(width * aspect))
    factor = min(1, EDGE / max(width, height))
    w, h = (max(2, round(n * factor / 2) * 2) for n in (width, height))
    angle = next((int(item["rotation"]) for item in video.get("side_data_list", []) if "rotation" in item), 0)
    _require(angle % 90 == 0, "视频显示旋转角度不受支持")
    return w, h, (angle // 90) % 4


def _video_cmd(path, index, device, w, h):
    filters = f"scale_cuda={w}:{h}:format=nv12:passthrough=0,hwdownload,format=nv12,showinfo=checksum=0"
    return ["ffmpeg", "-hide_banner", "-nostats", "-nostdin", "-xerror", "-copyts",
            "-protocol_whitelist", "file", "-hwaccel", "cuda", "-hwaccel_device", str(device),
            "-hwaccel_output_format", "cuda", "-noautorotate", "-i", str(path),
            "-map", f"0:{index}", "-an", "-vf", filters, "-fps_mode", "passthrough",
            "-frames:v", str(MAX_FRAMES + 1), "-pix_fmt", "nv12", "-f", "rawvideo", "pipe:1"]


def _read_pts(stream, stamps):
    """同步读取 showinfo 的时间基与整数 PTS。禁止用名义 FPS 反推帧时间。"""
    base = None
    try:
        for line in iter(lambda: stream.readline(16384), b""):
            if b"Parsed_showinfo" not in line:
                continue
            scale = re.search(rb"config in time_base:\s*(\d+)/(\d+)", line)
            if scale:
                base = int(scale[1]) / int(scale[2]) if int(scale[2]) else None
                continue
            frame = re.search(rb"\bn:\s*(\d+)\s+pts:\s*(-?\d+)\s", line)
            if frame and base:
                duration = re.search(rb"\bduration:\s*(\d+)\s", line)
                stamps.put((int(frame[1]), int(frame[2]) * base,
                            int(duration[1]) * base if duration else 0.0))
    finally:
        stamps.put(None)


@contextmanager
def _pipe(cmd, deadline, *, video=False):
    """按批读取，FFmpeg 卡在读管道时由定时器终止。视频时间戳并行排空，以免 stderr 堵塞。"""
    _remaining(deadline)
    stamps = queue.SimpleQueue()
    with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE if video else subprocess.DEVNULL) as child:
        timer = threading.Timer(max(0.001, deadline - time.monotonic()), child.kill)
        reader = threading.Thread(target=_read_pts, args=(child.stderr, stamps)) if video else None
        timer.start()
        if reader:
            reader.start()
        try:
            yield child.stdout, stamps
            code = child.wait(timeout=_remaining(deadline))
            _remaining(deadline)
            _require(not code, "FFmpeg CUDA 解码或缩放失败" if video else "FFmpeg 音轨读取失败")
        finally:
            timer.cancel()
            if child.poll() is None:
                child.kill()
            child.wait()
            if reader:
                reader.join()
            timer.join()


def _rgb(torch, frame, h, video, turns):
    """NV12 到 RGB 全程在 CUDA 上完成。未标色度矩阵的高清源默认 BT.709。"""
    full = video.get("color_range") == "pc"
    matrix = video.get("color_space") or ("bt709" if video["height"] >= 720 else "smpte170m")
    kr, kb = {"bt709": (0.2126, 0.0722), "bt2020nc": (0.2627, 0.0593)}.get(matrix, (0.299, 0.114))
    y = (frame[:h].float() - (0 if full else 16)) / (255 if full else 219)
    uv = (frame[h:].reshape(h // 2, -1, 2).float() - 128) / (255 if full else 224)
    u, v = uv.repeat_interleave(2, 0).repeat_interleave(2, 1).unbind(-1)
    r, b = y + (2 - 2 * kr) * v, y + (2 - 2 * kb) * u
    g = (y - kr * r - kb * b) / (1 - kr - kb)
    rgb = torch.stack((r, g, b), dim=-1).mul_(255).round_().clamp_(0, 255).to(torch.uint8)
    return rgb.rot90(turns, (0, 1)).contiguous() if turns else rgb


def _metrics(torch, frames, previous, h, full):
    """保留前批尾两帧，以便跨批检测回闪和冻结。只回传每帧四个统计量。"""
    y = frames[:, :h].float().sub_(0 if full else 16).div_(255 if full else 219).clamp_(0, 1)
    previous = y[:1].expand(2, -1, -1) if previous is None else previous
    combined = torch.cat((previous, y))
    delta = (y - combined[1:-1]).abs().mean((1, 2))
    back = (y - combined[:-2]).abs().mean((1, 2))
    black = (y <= THRESHOLDS["black_luma"]).float().mean((1, 2))
    measurements = torch.stack((black, y.mean((1, 2)), delta, back), dim=1)
    return measurements.tolist(), combined[-2:].clone()


def _video(torch, path, stream, duration, device, count, deadline):
    w, h, turns = _geometry(stream)
    size = w * h * 3 // 2
    cmd = _video_cmd(path, stream["index"], device.index, w, h)
    times, stats, samples = [], [], []
    targets = [i * duration / max(1, count - 1) for i in range(count)]
    if count > 1:
        targets[-1] = math.inf  # 为真实末帧留一个位置，不依赖容器预估时长。
    previous = last = None
    target = 0

    def sample(frame, number, start, end, *, final=False):
        nonlocal target
        # 取包含目标时刻的真实帧。用下一帧 PTS 界定本帧结束，变帧率下不能假定固定间隔。
        if target < count and (final or targets[target] < end - 1e-9):
            samples.append({"frame": number, "time": round(start, 6),
                            "rgb": _rgb(torch, frame, h, stream, turns)})
            target = bisect.bisect_left(targets, end - 1e-9, target + 1)

    with _pipe(cmd, deadline, video=True) as (pipe, stamps):
        while chunk := pipe.read(size * BATCH):
            _require(len(chunk) % size == 0, "视频帧数据不完整")
            frames = torch.frombuffer(bytearray(chunk), dtype=torch.uint8).view(-1, h * 3 // 2, w).to(device)
            _require(len(stats) + len(frames) <= MAX_FRAMES, "视频帧数超过上限")
            rows, previous = _metrics(torch, frames, previous, h, stream.get("color_range") == "pc")
            stats.extend(rows)
            for j in range(len(frames)):
                stamp = stamps.get(timeout=_remaining(deadline))
                _require(stamp is not None and stamp[0] == len(times), "无法将实际 PTS 与视频帧一一对应")
                _, pts, last_duration = stamp
                _require(not times or pts > times[-1], "视频帧 PTS 未严格递增")
                elapsed = pts - times[0] if times else 0
                _require(elapsed <= MAX_SECONDS, "实际视频时长超限")
                if times and target < count:
                    sample(frames[j - 1] if j else last, len(times), times[-1] - times[0], elapsed)
                times.append(pts)
            if target < count:
                last = frames[-1].clone()
    _require(times, "CUDA 视频管线未输出有效帧")
    start = times[0]
    times = [t - start for t in times]
    if last_duration <= 0:
        last_duration = times[-1] - times[-2] if len(times) > 1 else duration
    times.append(times[-1] + last_duration)
    _require(0 < times[-1] <= MAX_SECONDS, "实际视频时长超限")
    sample(last, len(stats), times[-2], times[-1], final=True)
    widths = (stream["width"], stream["height"])
    width, height = widths[::-1] if turns % 2 else widths
    info = {"width": width, "height": height, "frames": len(stats), "duration": round(times[-1], 6),
            "fps": round(len(stats) / times[-1], 6), "start_time": round(start, 6),
            "analysis_width": h if turns % 2 else w, "analysis_height": w if turns % 2 else h,
            "codec": stream["codec_name"], "timing": "frame_pts", "rotation": turns * 90}
    return info, times, stats, samples


def _runs(flags):
    start = None
    i = -1
    for i, flag in enumerate(flags):
        if flag and start is None:
            start = i
        elif not flag and start is not None:
            yield start, i
            start = None
    if start is not None:
        yield start, i + 1


def _event(times, rule, start, end, message, fix, **evidence):
    """用实际帧边界定位。音频区间可早于首帧或晚于尾帧，此时相应帧号为空。"""
    frame = final = None
    if start < times[-1] and end > 0:
        frame = min(len(times) - 1, bisect.bisect_right(times, max(start, 0) + 1e-9))
        final = max(1, bisect.bisect_left(times, min(end, times[-1]) - 1e-9))
    return {"level": "WARN", "rule": rule, "msg": message, "fix": fix,
            "frame": frame, "end_frame": final,
            "start": round(start, 6), "end": round(end, 6), "evidence": evidence}


def _video_events(times, rows):
    t = THRESHOLDS
    black = [r[0] >= t["black_fraction"] for r in rows]
    for a, b in _runs(black):
        if times[b] - times[a] + 1e-8 >= t["black_seconds"]:
            yield _event(times, "MS1", times[a], times[b], "连续近黑画面", "核对黑场或淡入淡出是否有意",
                         min_black_fraction=round(min(r[0] for r in rows[a:b]), 6))
    still = (i > 0 and not black[i] and not black[i - 1] and r[2] <= t["freeze_delta"]
             for i, r in enumerate(rows))
    for a, b in _runs(still):
        if times[b] - times[a - 1] + 1e-8 >= t["freeze_seconds"]:
            yield _event(times, "MS2", times[a - 1], times[b], "连续帧亮度差很小", "核对静止构图或画面冻结",
                         max_delta=round(max(r[2] for r in rows[a:b]), 6))
    i = 1
    while i < len(rows):
        delta = rows[i][2]
        if delta >= t["cut_delta"]:
            if (i + 1 < len(rows) and rows[i + 1][2] >= t["cut_delta"]
                    and rows[i + 1][3] <= t["flash_return_delta"]
                    and abs(rows[i][1] - rows[i - 1][1]) >= t["flash_luma_jump"]):
                yield _event(times, "MS4", times[i], times[i + 1], "单帧亮度突变后回到原画面附近",
                             "核对闪光设计或单帧插入", delta=round(delta, 6), return_delta=round(rows[i + 1][3], 6))
                i += 1
            else:
                yield _event(times, "MS3", times[i], times[i + 1], "相邻帧亮度差较大",
                             "核对计划切镜或画面跳变", delta=round(delta, 6))
        i += 1


def _audio(torch, path, stream, device, deadline):
    rate, channels = int(stream["sample_rate"]), int(stream["channels"])
    _require(8000 <= rate <= 192000 and 1 <= channels <= 8, "音频采样率或声道数超出支持范围")
    window = round(rate * THRESHOLDS["window_ms"] / 1000)
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-xerror", "-protocol_whitelist", "file",
           "-i", str(path), "-map", f'0:{stream["index"]}', "-vn", "-c:a", "pcm_f32le", "-f", "f32le", "pipe:1"]
    count = 0
    peaks, clipped = [], []
    previous = torch.zeros((2, channels), device=device, dtype=torch.bool)
    with _pipe(cmd, deadline) as (pipe, _):
        while chunk := pipe.read(4 * channels * window * 100):
            _require(len(chunk) % (4 * channels) == 0, "音频采样数据不完整")
            x = torch.frombuffer(bytearray(chunk), dtype=torch.float32).view(-1, channels).to(device).abs_()
            count += len(x)
            _require(count <= rate * MAX_SECONDS, "音频时长超过上限")
            _require(torch.isfinite(x).all().item(), "音频包含非有限值")
            # 同声道连续三个近满幅采样才提示。保留上一批最后两个采样，避免跨批漏检。
            mask = torch.cat((previous, x >= THRESHOLDS["clip_peak"]))
            runs = (mask[:-2] & mask[1:-1] & mask[2:]).any(1)
            previous = mask[-2:].clone()
            values = torch.stack((x.amax(1), runs.float()))
            values = torch.nn.functional.pad(values, (0, (-len(x)) % window)).view(2, -1, window)
            high, clip = values.amax(2).tolist()
            peaks.extend(high)
            clipped.extend(clip)
    _require(count, "音轨未读到采样数据")
    duration = count / rate
    info = {"present": True, "channels": channels, "sample_rate": rate, "duration": round(duration, 6),
            "start_time": _number(stream.get("start_time")), "peak": round(max(peaks), 6)}
    return info, peaks, clipped, window / rate


def _audio_events(times, video, audio, peaks, clipped, step):
    if not audio["present"]:
        yield _event(times, "MS5", 0, times[-1], "未发现音轨", "若需同期声或配乐，请核对音频导出")
        return
    offset = audio["start_time"] - video["start_time"]
    duration = audio["duration"]
    t = THRESHOLDS
    for a, b in _runs(p <= t["silence_peak"] for p in peaks):
        start, end = a * step, min(duration, b * step)
        if end - start + 1e-8 >= t["silence_seconds"]:
            yield _event(times, "MS6", offset + start, offset + end, "各声道持续接近静音",
                         "核对留白或漏音", peak=round(max(peaks[a:b]), 6))
    for a, b in _runs(clipped):
        yield _event(times, "MS7", offset + max(0, a * step - 2 / audio["sample_rate"]),
                     offset + min(duration, b * step), "连续音频采样接近满幅",
                     "回听并检查波形是否削波", peak=round(max(peaks[a:b]), 6))
    delta = duration - times[-1]
    if max(map(abs, (offset, delta, offset + delta))) > t["av_seconds"] + 1e-8:
        yield _event(times, "MS8", 0, times[-1], "音画起止时间或时长有差异",
                     "核对有意错开、编码延迟或音轨截断", start_delta=round(offset, 6),
                     duration_delta=round(delta, 6), end_delta=round(offset + delta, 6))


def inspect_media(path, *, device="cuda:0", samples=None, sample_count=5, timeout=120):
    """只做信号检查。没有可用 GPU、解码失败或超时时不会切换设备，也不返回部分样本。"""
    result = {"ok": False, "available": False, "reason": "", "backend": {}, "video": {}, "audio": {},
              "thresholds": dict(THRESHOLDS), "findings": []}
    try:
        _require(type(timeout) in (int, float) and 0 < timeout <= 3600, "超时须为 0 到 3600 之间的正秒数")
        deadline = time.monotonic() + timeout
        _require(isinstance(device, str) and re.fullmatch(r"cuda:(0|[1-9]\d?)", device), "仅支持 cuda:N 设备")
        _require(samples is None or isinstance(samples, list), "samples 必须是列表")
        _require(type(sample_count) is int and 1 <= sample_count <= 32, "sample_count 范围为 1 至 32")
        path = Path(path).resolve(strict=True)
        _require(path.is_file(), "媒体须为本地文件")
        _require(shutil.which("ffmpeg") and shutil.which("ffprobe"), "缺少 FFmpeg 或 ffprobe")
        torch = importlib.import_module("torch")
        gpu = torch.device(device)
        _require(torch.cuda.is_available() and gpu.index < torch.cuda.device_count(), "指定的 PyTorch CUDA 设备不可用")
        video_stream, audio_stream, duration = _probe(path, deadline)
        with torch.inference_mode():
            video, times, stats, sampled = _video(torch, path, video_stream, duration, gpu,
                                                  sample_count if samples is not None else 0, deadline)
            audio_data = (_audio(torch, path, audio_stream, gpu, deadline) if audio_stream
                          else ({"present": False, "duration": 0.0}, [], [], 0))
        findings = []
        total = 0
        for events in (_video_events(times, stats), _audio_events(times, video, *audio_data)):
            for item in events:
                total += 1
                if len(findings) < MAX_FINDINGS:
                    findings.append(item)
        _remaining(deadline)
        backend = {"device": str(gpu), "name": torch.cuda.get_device_name(gpu), "cuda": torch.version.cuda,
                   "torch": str(torch.__version__), "decoder": "ffmpeg.cuda", "resize": "scale_cuda",
                   "transfer": "hwdownload/nv12", "analysis": "torch.cuda"}
        result.update(ok=True, available=True, backend=backend, video=video, audio=audio_data[0],
                      findings=sorted(findings, key=lambda f: f["start"]), omitted=total - len(findings))
        if samples is not None:
            samples.extend(sampled)
    except _Unavailable as exc:
        result["reason"] = str(exc)
    except (TimeoutError, subprocess.TimeoutExpired, queue.Empty):
        result["reason"] = "媒体检查超时"
    except ImportError:
        result["reason"] = "未能加载 PyTorch CUDA 后端"
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        result["reason"] = "媒体无法读取或 CUDA 后端执行失败"
    return result
