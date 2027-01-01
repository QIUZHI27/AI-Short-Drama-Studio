"""电商剪辑单与本地审片。业务规则、生成回执、授权与发布由上层核验。"""
import hashlib
import html
import json
import math
import re
import subprocess
import tempfile
import unicodedata
from fractions import Fraction
from functools import wraps
from pathlib import Path
from urllib.parse import quote

if __package__:
    from . import commerce_versions as versions, dual_review, project_files, state_io
    from . import generation_trace as trace
    from . import studio_ui as ui
else:
    import commerce_versions as versions
    import dual_review
    import generation_trace as trace
    import project_files
    import state_io
    import studio_ui as ui


FPS, WIDTH, HEIGHT = 24, 1080, 1920
BACKEND = "cuda+h264_nvenc"
_FORMATS = "mov,matroska,mp3,wav,flac,aac"


def _check(ok, msg):
    if not ok:
        raise ValueError(msg)


def _public(func):
    @wraps(func)
    def checked(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except (KeyError, TypeError, AttributeError, ArithmeticError, IndexError) as exc:
            raise ValueError("电商剪辑资料或收据字段不完整，请核对类型与格式") from exc
        except (OSError, TimeoutError, subprocess.SubprocessError) as exc:
            raise ValueError("无法读取或写入媒体，请检查文件、权限与 FFmpeg 环境") from exc
    return checked


def _digest(value):
    return hashlib.sha256(trace._canonical(value)).hexdigest()


def _hash(root, path, *, _cache=None):
    _check(trace._file(root, path).stat().st_nlink == 1, "媒体文件须为项目内独立文件")
    return trace.hash_file(root, path, _cache=_cache)


def _paths(key):
    _check(trace.HEX.fullmatch(key), "缺少有效剪辑版本指纹")
    tag = key[:16]
    review = f"04_分镜/审核/{tag}"
    return {"artifact": f"04_分镜/成片/commerce-{tag}.mp4", "review": review + "/index.html",
            "timeline": review + "/timeline.json", "layers": review + "/layers.ass",
            "receipt": f"02_项目/commerce/render-{tag}.json"}


def _safe(root, rel):
    """检查尚未创建的输出路径，包括所有父目录与 Windows 目录联接。"""
    target = root
    for part in trace.relative_path(rel).split("/"):
        target = target / part
        _check(not target.is_symlink() and not (hasattr(target, "is_junction") and target.is_junction())
               and target.resolve().is_relative_to(root), "剪辑输出路径含链接或越界")
    _check(not target.is_file() or target.stat().st_nlink == 1, "剪辑输出路径含硬链接")
    return target


def _seconds(value):
    _check(type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 60,
           "时间必须为 0–60 秒的有限数")
    return value


@_public
def edit_list(root: Path, data: dict, *, _cache=None) -> dict:
    """只读生成剪辑单。按累计时间对齐输出帧边界，不调用 FFmpeg。"""
    root = root.resolve(strict=True)
    plan = data["plan"]
    _paths(data["render_sha256"])
    rows = data["rows"]
    _check(isinstance(rows, list) and rows, "空分镜无法剪辑")
    sources, segments, groups = {}, [], {}
    prices = plan.get("offer_shots", [])
    _check(isinstance(prices, list) and len(prices) == len(set(prices)), "报价镜号列表无效")

    def add(asset_id, roles):
        item = data["assets"].get(asset_id)
        _check(item and item["role"] in roles, "素材缺失或角色与镜头不符")
        if asset_id not in sources:
            name = trace.relative_path(item["path"])
            _check(_hash(root, name, _cache=_cache) == item["sha256"], "源素材指纹已变化")
            sources[asset_id] = {"path": name, "sha256": item["sha256"], "role": item["role"]}
            if "expected_video" in item:
                sources[asset_id]["expected_video"] = item["expected_video"]

    master = plan.get("audio_master")
    if master is not None:
        add(master, {"audio", "capture"})
    numbers = set()
    cursor = 0
    for row in rows:
        b = row["binding"]
        n = row["shot_number"]
        _check(n and n not in numbers and b["shot_number"] == n and b["unit"] == "本片", "镜号重复或绑定不符")
        numbers.add(n)
        start, end = _seconds(row["start"]), _seconds(row["end"])
        _check(abs(start - cursor) < 1e-6 and end - start >= 1.5 - 1e-6, f"镜 {n} 时间轴断档或不足 1.5 秒")
        cursor = end
        kind = b["source"]
        _check(kind in ("capture", "image", "generated"), f"镜 {n} 来源不支持")
        add(b["asset_id"], {kind})
        a, z = b.get("start_frame"), b.get("end_frame")
        explicit = "start_frame" in b or "end_frame" in b
        if kind == "capture" or explicit:
            _check(kind != "image" and type(a) is int and type(z) is int and 0 <= a < z,
                   f"镜 {n} 须给出有效的源帧半开区间 start_frame / end_frame")
        group = b.get("proof_group")
        if "proof_group" in b:
            _check(kind == "capture" and isinstance(group, str) and group.strip(), "证明组只接受连续实拍")
            if group in groups:
                prev = segments[-1]
                _check(prev["proof_group"] == group and prev["asset_id"] == b["asset_id"]
                       and prev["end_frame"] == a, f"镜 {n} 证明组跨镜缺帧、重叠或换源")
            groups[group] = groups.get(group, 0) + 1
        price = b.get("price_text", "")
        _check(isinstance(price, str) and bool(price.strip()) == (n in prices)
               and (not price or data.get("offer")), f"镜 {n} 报价层未绑定有效报价")
        spoken = row.get("spoken", "")
        _check(master or not spoken.strip(), f"镜 {n} 有口播，缺少主音轨 audio_master")
        for field in (price, spoken, row["subtitle"], row["visual"]):
            trace.check_text(field)
        segments.append({"shot_number": n, "start": start, "end": end,
                         "output_start_frame": round(start * FPS), "output_end_frame": round(end * FPS),
                         "source": kind, "asset_id": b["asset_id"], "start_frame": a, "end_frame": z,
                         "proof_group": group, "claim_ids": b["claim_ids"], "purpose": b.get("purpose", ""),
                         "visual": row["visual"], "spoken": spoken, "subtitle": row["subtitle"], "price_text": price})
    _check(all(v >= 2 for v in groups.values()), "证明组至少包含两个连续实拍镜头")
    _check(set(prices) <= numbers, "报价镜号不存在")
    _check(abs(_seconds(data["target"]) - cursor) < 1e-6, "剪辑单总时长与目标不一致")
    return {"schema_version": 1, "render_sha256": data["render_sha256"], "sku_id": data["product"]["sku_id"],
            "fps": FPS, "frames": round(cursor * FPS), "audio_master": master, "sources": sources,
            "originals": data.get("originals", {}), "evidence": data.get("evidence", {}), "segments": segments}


def _run(args, *, cwd=None, timeout=60):
    try:
        result = subprocess.run(args, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True,
                                check=False, timeout=timeout, encoding="utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"{args[0]} 不可用或执行超时，请检查本机媒体工具") from exc
    if result.returncode:
        raise ValueError(f"{args[0]} 媒体读取或处理失败（退出码 {result.returncode}），"
                         "请检查文件、CUDA、NVENC、scale_cuda、pad_cuda 及 libass，未切换 CPU 视频编码")
    return result


def _input(path, image=False, cuda=False):
    options = ["-protocol_whitelist", "file"]
    if image:
        _check(path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}, "静图仅支持 PNG、JPEG 和 WebP")
        options += ["-f", "image2", "-pattern_type", "none"]
    else:
        options += ["-format_whitelist", _FORMATS]
    if cuda:
        options += ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda", "-noautorotate"]
    return options + ["-i", str(path)]


def _probe(path, image=False):
    fields = ("stream=codec_type,codec_name,width,height,duration,avg_frame_rate,r_frame_rate,"
              "nb_read_packets,sample_rate,channels,start_time,pix_fmt,sample_aspect_ratio"
              ":stream_side_data=rotation:format=duration")
    cmd = ["ffprobe", "-v", "error", "-of", "json", "-show_entries", fields, "-count_packets"]
    p = _run(cmd + _input(path, image=image))
    _check(not p.stderr.strip(), "ffprobe 发现损坏的媒体数据")
    obj = json.loads(p.stdout)
    out = {}
    for s in obj["streams"]:
        kind = s["codec_type"]
        if kind not in {"video", "audio"}:
            continue
        _check(kind not in out, "不支持多条视频或音轨，请明确选择单一素材")
        info = {"codec": s["codec_name"]}
        if not image:
            duration = float(s.get("duration") or obj.get("format", {}).get("duration", 0))
            _check(0 < duration <= 1800, "媒体时长未知或超过 30 分钟")
            info.update(duration=duration, start=float(s.get("start_time", 0)))
        if kind == "video":
            _check(0 < s["width"] <= 8192 and 0 < s["height"] <= 8192, "画面尺寸无效")
            rotation = next((int(row["rotation"]) % 360 for row in s.get("side_data_list", [])
                             if "rotation" in row), 0)
            _check(rotation in (0, 90, 180, 270), "视频旋转须为 90 度整数倍")
            info.update(width=s["width"], height=s["height"], pixels=s["pix_fmt"],
                        rotation=rotation, sar=s.get("sample_aspect_ratio", "1:1"))
            if not image:
                rate = Fraction(s["avg_frame_rate"])
                _check(1 <= rate <= 240 and abs(float(rate - Fraction(s["r_frame_rate"]))) < 0.01,
                       "源片须为固定帧率，变帧率素材请先按时间码校正")
                frames = int(s["nb_read_packets"])
                _check(abs(frames - duration * float(rate)) < 1.01, "视频实际帧数与时长不符")
                info.update(frames=frames, fps=float(rate))
        else:
            info.update(sample_rate=int(s["sample_rate"]), channels=s["channels"])
        out[kind] = info
    return out


def _measure(root, edit):
    sources = edit["sources"]
    media = {k: _probe(trace._file(root, v["path"]), v["role"] == "image") for k, v in sources.items()}
    master = edit["audio_master"]
    if master is not None:
        audio = media[master].get("audio")
        _check(audio and abs(audio["start"]) <= 1 / FPS
               and abs(audio["duration"] - edit["frames"] / FPS) <= 1 / FPS,
               "主音轨缺失、过短或过长，请将实际声长和留白对齐时间轴")
    for s in edit["segments"]:
        video = media[s["asset_id"]].get("video")
        _check(video, "画面素材无视频流")
        expected = sources[s["asset_id"]].get("expected_video")
        if expected:
            _check(all(video[key] == expected[key] for key in ("width", "height", "frames"))
                   and math.isclose(video["fps"], expected["fps"], abs_tol=1e-5),
                   f"镜 {s['shot_number']} 的回执视频与生成规格不符，请核对原片、帧数和尺寸")
        if s["source"] == "image":
            continue
        fps = video["fps"]
        count = s["output_end_frame"] - s["output_start_frame"]
        a, z = _interval(s, fps)
        _check(z <= video["frames"] and abs((z - a) / fps - count / FPS) <= 0.5 / fps + 1e-6,
               f"镜 {s['shot_number']} 源帧越界或不足以按原速匹配分镜时长")
    return media


def _interval(segment, fps):
    if segment["start_frame"] is None:
        count = segment["output_end_frame"] - segment["output_start_frame"]
        return 0, round(count * fps / FPS)
    return segment["start_frame"], segment["end_frame"]


def _clock(frame):
    # ASS 精度为百分之一秒，取下整保证该帧上已经切换文字。
    ticks = frame * 100 // FPS
    return f"0:{ticks // 6000:02d}:{ticks // 100 % 60:02d}.{ticks % 100:02d}"


def _wrap(text, limit):
    _check(not re.search(r"[{}\\\x00-\x1f]", text), "字幕或价格含控制字符或 ASS 指令")
    lines = [""]
    width = 0
    for c in text:
        size = 2 if unicodedata.east_asian_width(c) in "WFA" else 1
        if width + size > limit:
            lines.append("")
            width = 0
        width += size
        lines[-1] += c
    _check(len(lines) <= 2, "字幕或价格超过两行，请缩短文案，保留报价条件")
    return r"\N".join(lines)


def _layers(edit):
    # 固定 ASS 字体名，跨系统复验不依赖当前主机。其他平台由 libass 选择匹配字体。
    font = "Microsoft YaHei"
    lines = [f"""[Script Info]
ScriptType: v4.00+
PlayResX: {WIDTH}
PlayResY: {HEIGHT}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Sub,{font},52,&H00FFFFFF,&H00FFFFFF,&H281D1914,&H481D1914,-1,0,0,0,100,100,0,0,3,8,0,2,70,148,358,1
Style: Offer,{font},60,&H009FF5FF,&H00FFFFFF,&H101D1914,&H481D1914,-1,0,0,0,100,100,0,0,3,12,0,7,80,160,240,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"""]
    for s in edit["segments"]:
        start, end = _clock(s["output_start_frame"]), _clock(s["output_end_frame"])
        for i, (style, key, limit) in enumerate((("Sub", "subtitle", 28), ("Offer", "price_text", 23))):
            if s[key]:
                lines.append(f"Dialogue: {i},{start},{end},{style},,0,0,0,,{_wrap(s[key], limit)}")
    return "\n".join(lines) + "\n"


def _fit(video):
    turn = {0: "", 90: "transpose_cuda=cclock,", 180: "transpose_cuda=reversal,",
            270: "transpose_cuda=clock,"}[video["rotation"]]
    sar = video["sar"]
    width = video["width"] * (float(Fraction(sar.replace(":", "/"))) if sar not in ("N/A", "0:1") else 1)
    height = video["height"]
    if video["rotation"] in (90, 270):
        width, height = height, width
    scale = min(WIDTH / width, HEIGHT / height)
    w, h = (max(2, round(s * scale / 2) * 2) for s in (width, height))
    filters = turn + f"scale_cuda={w}:{h}:format=yuv420p:passthrough=0,"
    # FFmpeg 9 的 pad_cuda 在无需补边时会返回原帧，导致下游硬件上下文不匹配。
    if (w, h) != (WIDTH, HEIGHT):
        filters += f"pad_cuda={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2:color=0x101923,"
    return filters


def _encode(root, edit, media, folder):
    """同一素材只打开一次，所有画面片段共用一条明确指定的主音轨。"""
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-nostats", "-xerror", "-n",
           "-init_hw_device", "cuda=nv:0", "-filter_hw_device", "nv"]
    idx = {}
    filters = []
    for key, item in edit["sources"].items():
        idx[key] = len(idx)
        uses = [i for i, s in enumerate(edit["segments"]) if s["asset_id"] == key]
        image = item["role"] == "image"
        cmd += _input(trace._file(root, item["path"]), image=image, cuda=bool(uses and not image))
        if not uses:
            continue
        upload = "format=yuv420p,hwupload," if image else ""
        filters.append(f"[{idx[key]}:v:0]{upload}split={len(uses)}" + "".join(f"[src{i}]" for i in uses))
    for i, s in enumerate(edit["segments"]):
        length = s["output_end_frame"] - s["output_start_frame"]
        if s["source"] == "image":
            trim, rate = "", f"loop=loop={length - 1}:size=1:start=0"
        else:
            start, end = _interval(s, media[s["asset_id"]]["video"]["fps"])
            trim = f"trim=start_frame={start}:end_frame={end},setpts=PTS-STARTPTS,"
            rate = f"fps={FPS}:round=near"
        filters.append(f"[src{i}]{trim}{_fit(media[s['asset_id']]['video'])}"
                       f"hwdownload,format=yuv420p,{rate},trim=end_frame={length},"
                       f"settb=1/{FPS},setpts=N,setsar=1[v{i}]")
    segments = edit["segments"]
    refs = "".join(f"[v{i}]" for i in range(len(segments)))
    filters.append(f"{refs}concat=n={len(segments)}:v=1:a=0,ass=layers.ass[out]")
    cmd += ["-filter_complex", ";".join(filters), "-map", "[out]"]
    master = edit["audio_master"]
    if master:
        cmd += ["-map", f"{idx[master]}:a:0"]
        cmd += (["-c:a", "copy"] if media[master]["audio"]["codec"] == "aac"
                else ["-c:a", "aac", "-b:a", "192k"])
    else:
        cmd += ["-an"]
    cmd += ["-map_metadata", "-1", "-map_chapters", "-1", "-c:v", "h264_nvenc", "-preset", "p5",
            "-cq", "19", "-b:v", "0", "-r", str(FPS), "-fps_mode", "cfr",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", "out.mp4"]
    result = _run(cmd, cwd=folder, timeout=300)
    _check("h264_nvenc" in result.stderr, "未确认 NVENC 视频编码")
    _check(not re.search("failed to find any fallback|fontselect: failed|no usable font", result.stderr, re.IGNORECASE),
           "字幕字体缺字，请安装包含所需字符的中文字体后重试")


def _check_output(info, edit):
    v = info.get("video", {})
    target = edit["frames"] / FPS
    _check((v.get("codec"), v.get("width"), v.get("height"), v.get("pixels"), v.get("fps"),
            v.get("frames")) == ("h264", WIDTH, HEIGHT, "yuv420p", FPS, edit["frames"])
           and not v["rotation"] and v["sar"] == "1:1" and abs(v["duration"] - target) < 0.001
           and abs(v["start"]) < 1 / FPS, "成片画幅、帧数或时长不符")
    audio = info.get("audio")
    _check(bool(audio) == bool(edit["audio_master"]), "成片主音轨数量不符")
    if audio:
        _check(audio["codec"] == "aac" and abs(audio["duration"] - target) <= 1 / FPS
               and abs(audio["start"]) <= 1 / FPS and audio["sample_rate"] > 0 and audio["channels"] > 0,
               "成片主音轨与画面时间未对齐")


def _sound_intervals(edit, log):
    """只测声能，不能据此断言台词正确。静音区间与各镜分别求交集。"""
    silent = []
    begin = None
    for event, value in re.findall(r"silence_(start|end):\s*([-\d.]+)", log):
        if event == "start":
            begin = max(0.0, float(value))
        elif begin is not None:
            silent.append((begin, float(value)))
            begin = None
    if begin is not None:
        silent.append((begin, edit["frames"] / FPS))
    active = {}
    for segment in edit["segments"]:
        if segment["spoken"]:
            a = segment["output_start_frame"] / FPS
            z = segment["output_end_frame"] / FPS
            duration = z - a - sum(max(0, min(z, end) - max(a, start)) for start, end in silent)
            n = segment["shot_number"]
            _check(duration >= 0.1, f"镜 {n} 有口播但该段音轨静音，请回听并重配")
            active[n] = round(duration, 3)
    return active


def _inspect(path, edit):
    """用 GPU 从头解码至 EOF，确认封装帧数、实际可解码帧数与主轨。"""
    info = _probe(path)
    _check_output(info, edit)
    audio = info.get("audio")
    cmd = ["ffmpeg", "-hide_banner", "-xerror", "-nostats", "-nostdin", "-progress", "pipe:1",
           *_input(path, cuda=True), "-map", "0:v:0", "-vf", "scale_cuda=64:64:format=nv12", "-fps_mode", "passthrough"]
    if audio:
        cmd += ["-map", "0:a:0", "-af", "silencedetect=noise=-60dB:duration=0.1,volumedetect"]
    result = _run(cmd + ["-f", "null", "-"], timeout=120)
    counts = re.findall(r"^frame=\s*(\d+)", result.stdout, re.MULTILINE)
    _check(counts and int(counts[-1]) == edit["frames"] and "progress=end" in result.stdout,
           "成片未能完整解码或出现丢帧")
    if audio:
        level = re.search(r"max_volume:\s*([-\d.]+)\s*dB", result.stderr)
        _check(level and float(level[1]) > -60, "主音轨全静音或峰值低于 -60 dB")
        samples = re.findall(r"n_samples:\s*(\d+)", result.stderr)
        _check(samples and abs(int(samples[-1]) / (audio["sample_rate"] * audio["channels"])
                               - edit["frames"] / FPS) <= 1 / FPS + 1024 / audio["sample_rate"],
               "主音轨实际解码长度不符")
        audio["peak_db"] = float(level[1])
        if active := _sound_intervals(edit, result.stderr):
            audio["active_seconds"] = active
    return info


def _page(edit, paths):
    """逐段与整片共用实际成片，保留字幕、报价与声音。"""
    esc = html.escape
    current = paths["review"] == versions.REVIEW
    prefix = "../../" if current else "../../../"
    movie = (versions.url(paths["artifact"]) if current
             else "../../成片/" + quote(Path(paths["artifact"]).name))
    timeline = versions.url(paths["timeline"]) if current else "timeline.json"
    layers = versions.url(paths["layers"]) if current else "layers.ass"
    checks = "、".join(dual_review.WHOLE_CHECKS)
    cards, pictures = [], []
    images = {k: v["path"] for k, v in edit["sources"].items() if v["role"] == "image"}
    for asset_id, path in {**images, **edit["originals"]}.items():
        src = prefix + quote(path)
        pictures.append(f'<figure><a href="{src}"><img loading="lazy" src="{src}" alt="商品原图 · {esc(asset_id)}"></a>'
                        f'<figcaption>{esc(asset_id)}</figcaption></figure>')

    def evidence(cid):
        record = edit["evidence"].get(cid)
        if not record:
            return esc(cid)
        label = esc(f'{cid} · {record["text"]} · {record["locator"]}')
        path = record["path"]
        if Path(path).suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".pdf", ".txt", ".mp4", ".mov"}:
            return label + " · " + esc(path)
        return f'<a href="{prefix}{quote(path)}">{label}</a>'

    for i, s in enumerate(edit["segments"], 1):
        a, z = s["output_start_frame"] / FPS, s["output_end_frame"] / FPS
        source = {"capture": "实拍", "generated": "生成", "image": "原图"}[s["source"]]
        frames = (f' · 源帧 [{s["start_frame"]}, {s["end_frame"]})' if s["start_frame"] is not None else "")
        group = f' · 证明组 {esc(s["proof_group"])}' if s["proof_group"] else ""
        price = f'<p class="price">报价　<strong>{esc(s["price_text"])}</strong></p>' if s["price_text"] else ""
        src = prefix + quote(edit["sources"][s["asset_id"]]["path"])
        claims = " / ".join(evidence(cid) for cid in s["claim_ids"])
        cards.append(f"""<article class="panel" id="shot-{i}" data-claims="{int(bool(claims))}">
        <div class="heading"><h3>镜 {esc(s['shot_number'])}</h3><b>{esc(s['purpose'])}</b>
        <button data-start="{a:.6f}" data-end="{z:.6f}" disabled>
        {ui.icon('play')}<span class="sr">播放镜 {esc(s['shot_number'])}，</span>{a:g}–{z:g} 秒</button></div>
        <p class="source">{source} · <a href="{src}">{esc(s['asset_id'])}</a>{frames}{group}</p>
        <p class="visual">{esc(s['visual'])}</p><dl>
        <dt>口播</dt><dd>{esc(s['spoken']) or '—'}</dd><dt>字幕</dt><dd>{esc(s['subtitle']) or '—'}</dd>
        <dt>主张</dt><dd>{claims or '—'}</dd></dl>{price}</article>""")
    title = edit["sku_id"]
    content = f"""<div class="intro"><div><h1>{esc(title)}</h1>
    <p>{len(cards)} 镜　·　{edit['frames']/FPS:g} 秒　·　{edit['frames']} 帧　·　{FPS} fps　·　主音轨 {esc(edit['audio_master'] or '无声片')}</p></div>
    <a class="button" href="{movie}">{ui.icon('open')}打开 MP4</a></div>
    <div class="split"><section class="deck" aria-label="带货成片回看">
    <video id="movie" aria-label="带货成片" preload="metadata" playsinline controls src="{movie}"></video>
    <div class="tools" id="transport" hidden><button class="primary" id="all">{ui.icon('play')}播放整片</button>
    <button id="prev">{ui.icon('prev')}上一镜</button><button id="next">下一镜{ui.icon('next')}</button>{ui.speed()}</div>
    <div id="position" hidden><button id="locate">{ui.icon('list')}<span></span></button>
    <p class="feedback" role="status" id="feedback">点选时段可单独回看。</p></div>
    <noscript>请用播放器对照镜号和时间区间手动回看。</noscript>
    <p class="hint">整片核对{checks}。<br>逐镜看款式、标签、数量和手部动作。连续演示核对前因后果，报价须看全限定条件。</p></section>
    <section id="list"><h2 class="sr">审片资料与镜头</h2>
    <details id="assets" class="panel" open><summary>商品与证据</summary>
    <div class="refs"><a href="{prefix}02_项目/commerce/product.json">商品资料</a>
    <a href="{timeline}">剪辑单</a><a href="{layers}">字幕与报价</a></div>
    <div class="pictures">{''.join(pictures)}</div></details>
    <div id="shots"><h2>逐镜回看</h2><span role="status" id="matches"></span>
    <select aria-label="筛选镜头" id="filter" hidden><option value="all">全部镜头</option>
    <option value="price">含报价</option><option value="claims">含主张</option></select></div>
    {''.join(cards)}<p id="empty" hidden>没有匹配的镜头，请切回全部镜头。</p></section></div>
    <footer>内部审片 · 播放不代表批准。按 Shift + ← / → 切换筛选内的镜头。<br>剪辑版本 {esc(edit['render_sha256'][:16])}</footer>"""
    return ui.page("带货短片核验", title, content, meta="仅供审片", css=REVIEW_CSS,
                   marker=versions.MARKER if current else "",
                   nav='<a href="#assets">商品与证据</a><a href="#shots">逐镜回看</a>' +
                   (versions.HISTORY_LINK if current else ""),
                   script=ui.CONTROLS + REVIEW_JS.replace("__FPS__", str(FPS)))


REVIEW_CSS = """
@media(min-width:781px){.split{grid-template-columns:minmax(320px,.86fr) minmax(350px,1.14fr)}.deck video{height:55vh}}
#assets{padding:10px 18px}#assets summary{font-size:16px;font-weight:600;color:var(--text)}
.refs,.pictures,#shots,.heading,#position{display:flex;align-items:center;gap:8px 16px;flex-wrap:wrap}
.refs a{padding:8px 0;font-size:14px}.pictures:empty{display:none}figure{width:112px;margin:8px 0}figcaption{font-size:13px}
img{display:block;max-width:100%;height:100px;object-fit:contain;border-radius:6px}
#shots{margin:20px 0 10px}#filter,.heading button{margin-left:auto}#matches{font-size:13px;color:var(--muted)}
article{scroll-margin-top:16px}
article{margin-top:12px}article[aria-current=true]{border-color:var(--green);box-shadow:inset 3px 0 var(--green)}
article[aria-current=true] button{color:var(--light);border-color:var(--green);background:var(--tint)}
.heading b{font-size:14px;font-weight:500;color:var(--muted)}.source{font-size:13px;margin:6px 0 10px}.visual{color:var(--text)}
dl{display:grid;grid-template-columns:auto minmax(0,1fr);gap:6px 14px;margin-top:14px;font-size:14px}dt{color:var(--muted)}
.price{background:#322919;color:var(--warm);padding:8px 12px;border-radius:6px;margin-top:12px}
#position{margin-top:12px}#position p{margin:0;flex:1 1 180px}#locate{font-size:13px}.hint{line-height:1.8}
@media(max-width:1060px){.deck .speed{margin-left:0}.tools button{padding:8px}}
@media(max-width:500px){#transport{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}
.speed{justify-content:center}.heading{gap:8px}.heading b{order:3;width:100%}.heading b:empty{display:none}}
@media print{#position,#filter{display:none}article[hidden]{display:block!important}article{break-inside:avoid}}
"""
REVIEW_JS = """
const movie=$('#movie'), shots=$$('article'), filter=$('#filter'), clock=$('#feedback');
const prev=$('#prev'), next=$('#next'), locate=$('#locate');
const ranges=shots.map(row=>{
  const button=$('[data-start]',row);
  return {row,button,start:+button.dataset.start,end:+button.dataset.end,title:$('h3',row).textContent};
});
let current=null, segment=null, session=0, tick=0;
function adjacent(dir){
  const from=ranges.indexOf(current);
  for(let i=from+dir;i>=0&&i<ranges.length;i+=dir)if(!ranges[i].row.hidden)return ranges[i];
}
function update(){
  const count=shots.filter(row=>!row.hidden).length;
  $('#matches').textContent=count+' / '+shots.length+' 镜'+(current?.row.hidden?' · 当前镜在筛选外':'');
  $('#empty').hidden=count!==0;
  prev.disabled=!adjacent(-1);next.disabled=!adjacent(1);
  locate.disabled=!current;
  $('span',locate).textContent=current?'定位 '+current.title:'未选镜头';
}
function highlight(item){
  if(current===item)return;
  if(current)current.row.removeAttribute('aria-current');
  current=item;
  if(item)item.row.setAttribute('aria-current','true');
  update();
}
function changeFilter(){
  for(const row of shots)row.hidden=filter.value==='price'?!$('.price',row):filter.value==='claims'&&row.dataset.claims!=='1';
  update();
}
function fail(){
  session++;segment=null;
  message(clock,'无法播放，请用原生控件重试或打开 MP4 检查。',true);
}
function track(){
  const t=movie.currentTime;
  if(segment && !movie.seeking && t>=segment.end-.5/__FPS__){
    const done=segment;
    segment=null;session++;movie.pause();
    movie.currentTime=done.end-.5/__FPS__;
    const id=session;
    highlight(done);
    movie.addEventListener('seeked',()=>{
      if(id===session)message(clock,done.title+' 已播完 · 点时段可重播');
    },{once:true});
    return;
  }
  if(!segment && !(current && t>=current.start && t<current.end)){
    highlight(ranges.find(item=>t>=item.start&&t<item.end)||ranges[ranges.length-1]);
  }
}
function watch(){
  cancelAnimationFrame(tick);
  track();
  if(!movie.paused)tick=requestAnimationFrame(watch);
}
async function play(item){
  const id=++session;
  segment=item;highlight(item||ranges[0]);
  reveal(movie,item?.button);
  message(clock,item?'正在定位 '+item.title:'正在打开整片');
  try{
    movie.currentTime=item?item.start:0;
    await movie.play();
    if(id===session)message(clock,item?'单镜回看 · '+item.start+'–'+item.end+' 秒':'整片回看');
  }catch{if(id===session)fail();}
}
for(const item of ranges){
  item.button.disabled=false;
  item.button.onclick=()=>play(item);
}
filter.onchange=changeFilter;
locate.onclick=()=>{
  if(!current)return;
  if(current.row.hidden){filter.value='all';changeFilter();}
  current.button.focus({preventScroll:true});current.row.scrollIntoView({block:'start'});
};
prev.onclick=()=>play(adjacent(-1));next.onclick=()=>play(adjacent(1));
$('#all').onclick=()=>play(null);
movie.addEventListener('seeking',()=>{
  if(segment&&(movie.currentTime<segment.start-.001||movie.currentTime>=segment.end)){
    session++;segment=null;message(clock,'已移出单镜范围 · 切回整片');
  }
  track();
});
movie.addEventListener('playing',watch);
movie.addEventListener('timeupdate',track);
movie.addEventListener('ended',()=>{
  // 末镜回停或用户已切镜时，旧的整片结束事件可能仍在队列里。
  if(!movie.ended)return;
  if(segment){track();return;}
  session++;message(clock,'播放结束 · 可重新选择时段');
});
movie.addEventListener('error',fail);
for(const id of ['#position','#filter','#transport'])$(id).hidden=false;
speedControl([movie]);browse(prev,next);changeFilter();track();
if(movie.error)fail();
"""


def _files(edit, paths, *, legacy=False):
    render_page = _page
    if legacy:
        if __package__:
            from .review_legacy import commerce_page as render_page
        else:
            from review_legacy import commerce_page as render_page
    return {"timeline": json.dumps(edit, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
            "layers": _layers(edit), "review": render_page(edit, paths)}


def _receipt(edit, paths, files, artifact_hash, info, *, legacy=False):
    template = {} if legacy else {"page_version": 3 if paths["review"] == versions.REVIEW else 2}
    return {"schema_version": 1, **template, **paths, "backend": BACKEND, "render_sha256": edit["render_sha256"],
            "artifact_sha256": artifact_hash, "media": info,
            **{name + "_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest() for name, text in files.items()}}


def _review(edit, film):
    if film["status"] == "rejected":
        return versions.blocked("此版本已驳回。需要复查时，请打开历史与驳回版。")
    return _page(edit, {**versions.paths(film["render_sha256"], film["version"]), "artifact": film["path"]})


def change_status(root, verified, status):
    """已在任务及审批锁内验过片。移位时只更新展示链接，原合成收据保持不动。"""
    doc = versions.manifest(root)
    film = doc["film"]
    _check(verified["receipt_sha256"] == film["receipt_sha256"]
           and verified["artifact_sha256"] == film["sha256"] and verified["artifact"] == film["path"],
           "核验后成片发生变化，取消移位")
    if status != film["status"]:
        path = (versions.paths(film["render_sha256"], film["version"])["artifact"] if status == "candidate"
                else versions.destination(root, film["version"], status))
        updated = {**film, "status": status, "path": path}
        versions.activate(root, doc, updated, verified["edit"], _review(verified["edit"], updated))


@_public
def verify(root: Path, data: dict, *, quick=False, restore_page=False) -> dict:
    """快速模式重建并核对所有摘要；正式验收额外完整解码成片。"""
    root = root.resolve(strict=True)
    doc = versions.manifest(root)
    film = doc["film"] if doc else None
    if film:
        _check(film["render_sha256"] == data["render_sha256"], "改稿后当前成片已过期，请重新渲染")
        paths = versions.paths(film["render_sha256"], film["version"])
    else:
        paths = _paths(data["render_sha256"])
    artifact = film["path"] if film else paths["artifact"]
    path = _safe(root, paths["receipt"])
    _check(path.is_file(), "未找到当前版本的合成收据，请先渲染")
    receipt_hash = _hash(root, paths["receipt"])
    receipt = trace._json(path)
    edit = edit_list(root, data)
    _check_output(receipt["media"], edit)
    if edit["audio_master"]:
        _check(-60 < receipt["media"]["audio"]["peak_db"] <= 0, "主音轨收据峰值无效")
    legacy = "page_version" not in receipt
    files = _files(edit, paths, legacy=legacy)
    expected = _receipt(edit, paths, files, _hash(root, artifact), receipt["media"], legacy=legacy)
    _check(_digest(receipt) == _digest(expected), "剪辑、成片或合成收据发生变化")
    if film:
        _check(receipt.get("page_version") == 3 and receipt_hash == film["receipt_sha256"]
               and film["sha256"] == receipt["artifact_sha256"]
               and _digest(doc["shots"]) == _digest(versions.intervals(edit, film)),
               "当前版本时段、成片或回执摘要不符")
        final = state_io.short_master(root)
        _check(final == (root / artifact if film["status"] == "approved" else None), "主片位置与版本清单不符")
        # 原收据的审片页面按首次送审路径重建。复核当前页面时再将链接替换成清单登记的实际位置。
        expected.update(artifact=artifact, review_sha256=hashlib.sha256(_review(edit, film).encode()).hexdigest(),
                        version=film["version"], film_status=film["status"])
    for name in files:
        if name == "review" and restore_page and film:
            # 只有明确重建入口才能恢复已知的过期占位页。篡改、来源不明的页面仍保留并阻断。
            page = _safe(root, paths[name])
            if not page.exists() or page.read_text(encoding="utf-8") == versions.STALE:
                continue
        _check(_hash(root, paths[name]) == expected[name + "_sha256"], "审片页、剪辑单或字幕发生变化")
    if not quick:
        info = _inspect(root / artifact, edit)
        _check(info == receipt["media"] and _hash(root, artifact) == receipt["artifact_sha256"],
               "成片信息与合成收据不符")
    _check(_hash(root, paths["receipt"]) == receipt_hash, "合成收据在核对时变化")
    if restore_page and film:
        versions.write_page(root, versions.REVIEW, _review(edit, film))
    return {**expected, "receipt_sha256": receipt_hash}


def _render_version(root, data, edit, doc, media, apply):
    key = edit["render_sha256"]
    old = doc["film"] if doc else None
    same = old and key == old["render_sha256"]
    number = (old["version"] + int(not same)) if old else 1
    paths = versions.paths(key, number)
    if same:
        result = verify(root, data, quick=not apply)
        return {**result, "written": False, "reused": True, "inputs": media}
    targets = {key: _safe(root, path) for key, path in paths.items()}
    folder = targets["timeline"].parent
    _check(not folder.exists() and not targets["artifact"].exists() and not targets["receipt"].exists(),
           "版本已存在但未登记，拒绝覆盖")
    files = _files(edit, paths)
    if not apply:
        return {**paths, "written": False, "backend": BACKEND, "render_sha256": key,
                "edit": edit, "inputs": media, "version": number}
    targets["artifact"].parent.mkdir(parents=True, exist_ok=True)
    folder.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder.parent, prefix=".commerce-") as temp:
        staging = Path(temp)
        for name in ("timeline", "layers"):
            (staging / targets[name].name).write_bytes(files[name].encode("utf-8"))
        _encode(root, edit, media, staging)
        mp4 = staging / "out.mp4"
        info = _inspect(mp4, edit)
        sha = _hash(staging, mp4.name)
        receipt = _receipt(edit, paths, files, sha, info)
        _check(edit_list(root, data) == edit and doc == versions.manifest(root),
               "渲染期间输入或当前版本发生变化，未发布成片")
        for name in ("timeline", "layers", "receipt", "artifact"):
            _check(not _safe(root, paths[name]).exists(), "同版输出已存在，拒绝覆盖")
        folder.mkdir()
        moved = []
        try:
            state_io.write_json(staging / "receipt.json", receipt)
            for file, name in (("timeline.json", "timeline"), ("layers.ass", "layers"),
                               ("receipt.json", "receipt"), ("out.mp4", "artifact")):
                src = staging / file
                project_files._move(src, targets[name])
                moved.append((src, targets[name]))
            film = {"version": number, "path": paths["artifact"], "sha256": sha, "status": "candidate",
                    "render_sha256": key, "receipt": paths["receipt"], "receipt_sha256": _hash(root, paths["receipt"])}
            versions.activate(root, doc, film, edit, files["review"], new=True)
        except Exception:
            for src, target in reversed(moved):
                project_files._move(target, src)
            folder.rmdir()
            raise
    return {**verify(root, data, quick=True), "written": True, "reused": False}


@_public
def render(root: Path, data: dict, apply: bool = False) -> dict:
    """只在 apply=True 时渲染。相同版本重用已复验的产物，不覆盖损坏或无主文件。"""
    root = root.resolve(strict=True)
    edit = edit_list(root, data)
    paths = _paths(edit["render_sha256"])
    doc = versions.manifest(root)
    if doc or (state_io.project_path(root, "studio.json").is_file() and state_io.commerce_project(root)
               and not _safe(root, paths["receipt"]).exists()):
        return _render_version(root, data, edit, doc, _measure(root, edit), apply)
    targets = {key: _safe(root, path) for key, path in paths.items()}
    files = _files(edit, paths)
    media = _measure(root, edit)
    if not apply:
        return {**paths, "written": False, "backend": BACKEND, "render_sha256": edit["render_sha256"],
                "edit": edit, "inputs": media}
    meta = targets["receipt"]
    _safe(root, (meta.parent / ("." + meta.name + ".lock")).relative_to(root).as_posix())
    meta.parent.mkdir(parents=True, exist_ok=True)
    with state_io.write_lock(meta, timeout=360):
        if meta.exists():
            return {**verify(root, data), "written": False, "reused": True}
        review_dir = targets["review"].parent
        _check(not targets["artifact"].exists() and not review_dir.exists(), "版本已存在但无完整收据，拒绝覆盖")
        targets["artifact"].parent.mkdir(parents=True, exist_ok=True)
        review_dir.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=review_dir.parent, prefix=".commerce-") as temp:
            staging = Path(temp)
            for key, text in files.items():
                (staging / targets[key].name).write_bytes(text.encode("utf-8"))
            _encode(root, edit, media, staging)
            mp4 = staging / "out.mp4"
            info = _inspect(mp4, edit)
            receipt = _receipt(edit, paths, files, _hash(staging, mp4.name), info)
            _check(edit_list(root, data) == edit, "渲染期间素材发生变化，未发布成片")
            for path in paths.values():
                _check(not _safe(root, path).exists(), "同版输出已存在，拒绝覆盖")
            review_dir.mkdir()
            for key in files:
                (staging / targets[key].name).rename(targets[key])
            mp4.rename(targets["artifact"])
            state_io.write_json(meta, receipt)
        return {**verify(root, data, quick=True), "written": True, "reused": False}
