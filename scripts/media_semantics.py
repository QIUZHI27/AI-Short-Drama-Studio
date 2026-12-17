"""本地 CLIP 复核线索。相似度不表示通过概率，也不做人脸识别。

由媒体检查入口调用，复用其 CUDA 抽样张量。可选依赖仅在明确请求测量时导入。
"""
import hashlib
import json
import math
import re
from pathlib import Path

if __package__:
    from . import generation_trace as trace
    from .input_freeze import sha256_file
else:
    import generation_trace as trace
    from input_freeze import sha256_file

FULL = (0.0, 0.0, 1.0, 1.0)
MEAN = (0.48145466, 0.4578275, 0.40821073)
STD = (0.26862954, 0.26130258, 0.27577711)
LOCAL_ONLY = {"local_files_only": True, "trust_remote_code": False}
WEIGHTS = "model.safetensors"
MODEL_FILES = ("config.json", WEIGHTS, "vocab.json", "merges.txt", "tokenizer.json",
               "tokenizer_config.json", "special_tokens_map.json", "added_tokens.json")


class Invalid(ValueError):
    """仅包含可安全回显的固定说明。"""


class Unavailable(RuntimeError):
    """可选模型、运行环境或实际测量不可用。"""


def _number(x):
    return type(x) in (float, int) and (type(x) is int or math.isfinite(x))


def _roi(value):
    if not (isinstance(value, (list, tuple)) and len(value) == 4
            and all(_number(x) and 0 <= x <= 1 for x in value)
            and value[0] < value[2] and value[1] < value[3]):
        raise Invalid("ROI 须按左、上、右、下填写四个 0 到 1 的坐标，宽高须为正")
    return tuple(float(x) for x in value)


def _text(value):
    try:
        trace.check_text(value)
    except ValueError as exc:
        raise Invalid("锚点与标识必须为安全文本，不允许凭证") from exc
    if (not value or value != value.strip() or not value.isprintable()
            or re.search(r"[/\\]|^[A-Za-z]:", value)):
        raise Invalid("锚点与标识需为非空单行文本，不允许路径或网址")
    return " ".join(value.casefold().split())


def _reference_path(root, name):
    try:
        path = trace._file(root, name)
        if path.stat().st_nlink != 1:
            raise Invalid("拒绝硬链接参考图")
        return path
    except (OSError, ValueError, RuntimeError) as exc:
        raise Invalid("参考图须为项目内可读取的普通文件，不得使用链接") from exc


def validate_inputs(anchors=None, references=None, *, root=None):
    """可在解码前调用。提供 root 时同时核对参考文件，绝不加载模型。"""
    seen = set()
    for group, required, optional in (
        (anchors, {"label", "positive", "negative"}, {"roi"}),
        (references, {"label", "path"}, {"roi", "reference_roi"}),
    ):
        if group is None:
            continue
        if not isinstance(group, list):
            raise Invalid("anchors 和 references 必须是数组")
        for item in group:
            if not isinstance(item, dict) or not required <= item.keys() <= required | optional:
                raise Invalid("锚点或参考图缺少必填字段，或含有未知字段")
            label = _text(item["label"])
            key = ("path" in item, label)
            if key in seen:
                raise Invalid("同类证据的 label 不能重复")
            seen.add(key)
            _roi(item.get("roi", FULL))
            if "path" in item:
                _roi(item.get("reference_roi", FULL))
                try:
                    name = trace.relative_path(item["path"])
                except ValueError as exc:
                    raise Invalid("参考图必须使用安全的项目相对路径") from exc
                if Path(name).suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
                    raise Invalid("参考图仅支持单张 PNG、JPEG 或 WebP")
                if root is not None:
                    _reference_path(root, name)
            else:
                pair = [_text(item[k]) for k in ("positive", "negative")]
                if any(not text.isascii() or not re.search("[a-z]", text) for text in pair):
                    raise Invalid("中文描述请显式提供英文 positive 与 negative 对照，不自动翻译")
                if pair[0] == pair[1]:
                    raise Invalid("正反例描述不能相同")


def _validate_samples(samples):
    if not isinstance(samples, list) or not samples:
        raise Invalid("缺少可测量的抽样帧")
    previous, last = 0, -1
    for row in samples:
        if (not isinstance(row, dict) or row.get("rgb") is None or type(row.get("frame")) is not int
                or row["frame"] <= previous or not _number(row.get("time"))
                or row["time"] < 0 or row["time"] <= last):
            raise Invalid("抽样帧须有 RGB 数据，帧号从 1 开始，时间为非负秒，二者严格递增")
        previous, last = row["frame"], row["time"]
    if samples[0]["frame"] != 1:
        raise Invalid("缺少首帧，不能用后续帧冒充首帧")


def _digest(value):
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _inventory(folder, text):
    """仅接受标准的单文件 CLIP 权重，不解析适配器、分片路径或动态代码。"""
    if not folder or not isinstance(folder, (str, Path)) or str(folder).startswith(("//", "\\\\")):
        raise Unavailable("未指定本地 CLIP 模型目录")
    directory = Path(folder).resolve(strict=True)
    if not directory.is_dir() or (directory / "adapter_config.json").exists():
        raise Unavailable("需要本地标准 CLIP 模型目录，不加载适配器")
    files = {name: directory / name for name in MODEL_FILES if (directory / name).is_file()}
    if not {WEIGHTS, "config.json"} <= files.keys() or not files[WEIGHTS].stat().st_size:
        raise Unavailable("缺少 config.json 或 model.safetensors，仅有分词器不能推理")
    if text and "tokenizer.json" not in files and not {"vocab.json", "merges.txt"} <= files.keys():
        raise Unavailable("英文锚点需要同一目录下的 CLIP 分词器")
    cfg = trace._json(files["config.json"])
    if (not isinstance(cfg, dict) or cfg.get("model_type") != "clip"
            or any(k in cfg for k in ("auto_map", "quantization_config", "configuration_files"))):
        raise Unavailable("模型配置不属于受支持的标准 CLIP")
    return directory, files


def _geometry(width, height, roi, size):
    """先截取指定区域，再按 CLIP 规则短边缩放和中心裁正方形。记录实际视野。"""
    x0, y0, x1, y1 = roi
    x0, y0 = math.floor(x0 * width), math.floor(y0 * height)
    x1, y1 = math.ceil(x1 * width), math.ceil(y1 * height)
    w, h = x1 - x0, y1 - y0
    if min(w, h) < 2 or max(w, h) > 64 * min(w, h):
        raise Invalid("ROI 过小或过窄，请提供至少两像素宽高且可辨识的区域")
    rw, rh = w * size // min(w, h), h * size // min(w, h)
    left, top = (rw - size) // 2, (rh - size) // 2
    effective = [(x0 + left * w / rw) / width, (y0 + top * h / rh) / height,
                 (x0 + (left + size) * w / rw) / width, (y0 + (top + size) * h / rh) / height]
    return (x0, y0, x1, y1), (rh, rw), (top, left), [round(v, 7) for v in effective]


def _series(kind, label, roi, samples, values, **extra):
    """显式报告余弦和正负余弦差，保留每帧分数，最低分同分时取最早帧。"""
    if len(values) != len(samples) or not values:
        raise Unavailable("CLIP 返回的分数数量与抽样帧不一致")
    rows = []
    for sample, values_at_frame in zip(samples, values, strict=True):
        row = {"frame": sample["frame"], "time": sample["time"]}
        if any(not math.isfinite(x) or abs(x) > 1.00001 for x in values_at_frame):
            raise Unavailable("CLIP 相似度异常，不给出测量结果")
        scores = [max(-1.0, min(1.0, x)) for x in values_at_frame]
        if kind == "text":
            positive, negative = scores
            row.update(positive=positive, negative=negative, score=positive - negative)
        else:
            row["score"], = scores
        rows.append(row)
    return {"kind": kind, "label": label, "roi": list(roi), "frames": rows,
            "metric": "cosine_margin" if kind == "text" else "cosine",
            "worst": min(rows, key=lambda r: r["score"]), "mean": math.fsum(r["score"] for r in rows) / len(rows),
            **extra}


def _model(directory, device):
    from transformers import CLIPModel

    model, report = CLIPModel.from_pretrained(
        str(directory), use_safetensors=True, output_loading_info=True, **LOCAL_ONLY)
    # 早期 CLIP 序列位置缓冲区会随权重保存，现在由模型自行构造。
    buffers = {"text_model.embeddings.position_ids", "vision_model.embeddings.position_ids"}
    if (any(report.get(k) for k in ("missing_keys", "mismatched_keys", "error_msgs"))
            or set(report.get("unexpected_keys", ())) - buffers):
        raise Unavailable("CLIP 权重与配置不匹配，不能用随机补齐的参数测量")
    model = model.to(device).eval()
    if any(str(p.device) != device for p in model.parameters()):
        raise Unavailable("CLIP 参数未完整载入指定 CUDA 设备")
    return model


def _reference(root, name, torch, device):
    """Pillow 仅读取单张参考图的像素。裁剪、缩放和特征提取均在指定显卡。"""
    from PIL import Image, ImageOps

    path = _reference_path(root, name)
    stamp = trace._stamp(path)
    digest = sha256_file(path)
    try:
        with Image.open(path, formats=["PNG", "JPEG", "WEBP"]) as image:
            if getattr(image, "n_frames", 1) != 1:
                raise Invalid("参考图须为静态单图")
            rgb = ImageOps.exif_transpose(image).convert("RGB")
            pixels = torch.frombuffer(bytearray(rgb.tobytes()), dtype=torch.uint8)
            pixels = pixels.reshape(rgb.height, rgb.width, 3).to(device)
    except (OSError, Image.DecompressionBombError) as exc:
        raise Invalid("无法读取参考图，检查文件格式和像素尺寸") from exc
    if trace._stamp(path) != stamp:
        raise Invalid("读取中参考图已改动，请重新测量")
    return pixels, digest


def _unit(features, device):
    # Transformers 4 返回投影张量，5 返回带投影 pooler_output 的对象。
    features = getattr(features, "pooler_output", features)
    if str(features.device) != device or features.ndim != 2:
        raise Unavailable("未获得所选 CUDA 设备上的 CLIP 投影向量")
    vector = features.float()
    return vector / vector.norm(dim=-1, keepdim=True)


def _texts(directory, anchors, model, device):
    from transformers import CLIPTokenizer

    tokenizer = CLIPTokenizer.from_pretrained(str(directory), **LOCAL_ONLY)
    prompts = [a[key] for a in anchors for key in ("positive", "negative")]
    batch = tokenizer(prompts, padding=True, truncation=False, return_tensors="pt")
    cfg = model.config.text_config
    if batch["input_ids"].shape[1] > cfg.max_position_embeddings:
        raise Invalid("英文锚点超出模型上下文长度，请缩短后重试，不自动截断")
    tokens = {k: batch[k].to(device) for k in ("input_ids", "attention_mask")}
    ids = tokens["input_ids"]
    if (len(tokenizer) != cfg.vocab_size or ids.max().item() >= cfg.vocab_size or ids.min().item() < 0):
        raise Unavailable("分词器与 CLIP 的词表不匹配")
    if (ids[0::2] == ids[1::2]).all(dim=1).any().item():
        raise Invalid("有一对正反例分词后相同，请明确不同的可见特征")
    return _unit(model.get_text_features(**tokens), device)


def _images(torch, model, pixels, roi, size, mean, std, device):
    height, width, _ = pixels[0].shape
    (x0, y0, x1, y1), shape, (top, left), effective = _geometry(width, height, roi, size)
    chunks = []
    # 有界小批次，避免随样本数、区域数同时扩张视觉编码峰值。
    for index in range(0, len(pixels), 8):
        batch = torch.stack([p[y0:y1, x0:x1] for p in pixels[index:index + 8]])
        scaled = torch.nn.functional.interpolate(
            batch.permute(0, 3, 1, 2).float(), size=shape, mode="bicubic", align_corners=False, antialias=True)
        view = scaled[:, :, top:top + size, left:left + size].clamp(0, 255).round() / 255
        features = model.get_image_features(pixel_values=((view - mean) / std).to(model.dtype))
        chunks.append(_unit(features, device))
    return torch.cat(chunks), effective


def _measure(directory, device, samples, anchors, references, root):
    import torch

    if not torch.cuda.is_available() or int(device.split(":")[1]) >= torch.cuda.device_count():
        raise Unavailable("指定 CUDA 设备不可用，未切换到 CPU")
    pixels = [s["rgb"] for s in samples]
    for p in pixels:
        if (not isinstance(p, torch.Tensor) or str(p.device) != device or p.dtype != torch.uint8
                or p.ndim != 3 or p.shape[-1] != 3 or p.shape != pixels[0].shape):
            raise Invalid("抽样须为同一 CUDA 设备上的等尺寸 HWC 三通道 uint8 RGB 张量")
    model = _model(directory, device)
    cfg = model.config.vision_config
    size = cfg.image_size
    if type(size) is not int or not 1 <= size <= 1024:
        raise Unavailable("需要 CLIP 方形视觉输入配置")
    variant = {(768, 12): "B", (1024, 24): "L", (1280, 32): "H"}.get(
        (cfg.hidden_size, cfg.num_hidden_layers), str(cfg.hidden_size))
    evidence, cache = [], {}
    with torch.inference_mode():
        mean = torch.tensor(MEAN, device=device).view(1, 3, 1, 1)
        std = torch.tensor(STD, device=device).view(1, 3, 1, 1)

        def frame_features(roi):
            if roi not in cache:
                cache[roi] = _images(torch, model, pixels, roi, size, mean, std, device)
            return cache[roi]

        if len(samples) > 1:
            vectors, effective = frame_features(FULL)
            scores = (vectors[1:] @ vectors[:1].T).tolist()
            evidence.append(_series("continuity", "首帧与后续帧", FULL, samples[1:], scores,
                                    effective_roi=effective, baseline_frame=1, baseline_time=samples[0]["time"]))
        if anchors:
            texts = _texts(directory, anchors, model, device)
            for i, anchor in enumerate(anchors):
                roi = _roi(anchor.get("roi", FULL))
                vectors, effective = frame_features(roi)
                scores = (vectors @ texts[2 * i:2 * i + 2].T).tolist()
                evidence.append(_series("text", anchor["label"], roi, samples, scores,
                                        effective_roi=effective, anchor_sha256=_digest(anchor)))
        for ref in references:
            roi, reference_roi = _roi(ref.get("roi", FULL)), _roi(ref.get("reference_roi", FULL))
            vectors, effective = frame_features(roi)
            ref_pixels, digest = _reference(root, ref["path"], torch, device)
            target, ref_effective = _images(torch, model, [ref_pixels], reference_roi, size, mean, std, device)
            scores = (vectors @ target.T).tolist()
            evidence.append(_series("reference", ref["label"], roi, samples, scores,
                                    effective_roi=effective, reference_roi=list(reference_roi),
                                    reference_effective_roi=ref_effective, reference_sha256=digest))
    return {"model": f"CLIP-ViT-{variant}/{cfg.patch_size}", "input_size": size,
            "preprocessing": "openai-clip-bicubic-shortest-center-v1", "evidence": evidence}


def inspect_semantics(samples, *, model_dir=None, anchors=None, references=None, device="cuda:0", root=None):
    """返回只含结构化线索的测量结果。ok 仅表示测量完成，缺模型或失败绝不返回伪分数。"""
    result = {"ok": False, "status": "unavailable", "reason": "", "device": "", "model": "",
              "model_sha256": "", "weights_sha256": "", "evidence": []}
    try:
        validate_inputs(anchors, references, root=root)
        if references and root is None:
            raise Invalid("使用参考图时需要指定项目目录")
        if device == "cuda":
            device = "cuda:0"
        if not isinstance(device, str) or not re.fullmatch(r"cuda:(?:0|[1-9][0-9]*)", device):
            raise Unavailable("仅支持指定 CUDA 设备，未使用 CPU")
        result["device"] = device
        directory, files = _inventory(model_dir, bool(anchors))
        _validate_samples(samples)
        if len(samples) == 1 and not (anchors or references):
            raise Unavailable("只有一帧，无法执行首帧与后续帧对照")
        stamps = {name: trace._stamp(path) for name, path in files.items()}
        hashes = {name: sha256_file(path) for name, path in files.items()}
        measured = _measure(directory, device, samples, anchors, references or [], root)
        _, latest = _inventory(directory, bool(anchors))
        if stamps != {name: trace._stamp(path) for name, path in latest.items()}:
            raise Unavailable("测量期间模型目录内容已更改，请重新测量")
        result.update(ok=True, status="checked", model_sha256=_digest(hashes),
                      weights_sha256=hashes[WEIGHTS], **measured)
        if len(samples) == 1:
            result["continuity_unavailable"] = "只有一帧，未做首帧与后续帧对照"
    except Invalid as exc:
        result.update(status="invalid", reason=str(exc))
    except Unavailable as exc:
        result["reason"] = str(exc)
    except ImportError:
        result["reason"] = "本地语义检查依赖不可用，核对 torch、transformers、safetensors 和 Pillow"
    except OSError:
        result["reason"] = "未能读取本地 CLIP 模型或参考文件，请核对目录和权限"
    # safetensors 和 tokenizers 的原生扩展可直接抛出 Exception。此边界须拦截异常中的本机路径与模型内容。
    except Exception:  # noqa: BLE001
        result["reason"] = "CLIP 测量未完成，请核对 CUDA、显存、本地模型与分词文件"
    if not result["ok"]:
        result["reason"] = "语义未检查。" + result["reason"]
    return result
