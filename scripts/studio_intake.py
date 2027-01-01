"""新作品的空目录与投放指引。用目录识别待投放状态，不写标志文件。"""
import os
import re
import stat
from pathlib import Path

if __package__:
    from .state_io import EXCLUDED_DIRS
else:
    from state_io import EXCLUDED_DIRS


NAMES = {"short": "短视频", "drama": "短剧", "commerce": "带货视频"}
ART = (("角色", "角色图、人物设定或服装参考"),
       ("场景", "场景图、环境参考或空间设定"),
       ("道具", "道具图和细节参考"))
AUDIO = ("音频", "配音、音乐、音效及已有录音")
SCRIPT = ("脚本资料", "选题、需求、文案、已有脚本或字幕（SRT、VTT、ASS）")
BOARDS = ("已有分镜", "已有分镜表、分镜图、宫格稿或动态分镜")
LICENSE = ("授权凭证", "可用素材、肖像和音乐的授权范围与期限")
FOOTAGE = ("实拍视频", "实拍原片或可用片段")
ASSETS = {
    "short": (SCRIPT, BOARDS, *ART, FOOTAGE, ("参考", "风格参考片、画面示例"), AUDIO, LICENSE),
    "drama": (*ART, AUDIO),
    "commerce": (("商品原图", "同一商品规格的正面、背面、细节和包装原图"),
                 ("实拍视频", "商品开箱、使用演示或实测原片"),
                 ("规格证明", "规格参数、商品说明及卖点依据"),
                 ("报价凭证", "标明价格、活动条件和有效期的凭证"),
                 LICENSE, ("品牌素材", "品牌标识、包装规范、品牌色及字体"),
                 AUDIO, ("风格参考", "只供参考的样片、画面风格"), SCRIPT, BOARDS),
}
INBOX = (("原著", "原著、故事梗概或改编素材"),
         ("已有剧本", "已有剧本、分集大纲、分场稿或字幕（SRT、VTT、ASS），按集标明文件名"),
         BOARDS, FOOTAGE, LICENSE, ("参考资料", "风格参考片、世界观资料或其他设定"))
SUPPORT_FOLDERS = {name for name, _ in ASSETS["commerce"]} - {"商品原图", "实拍视频"}
MEDIA = {
    "音频": {".wav", ".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wma", ".aif", ".aiff"},
    "视频": {".mp4", ".mov", ".webm", ".m4v", ".mkv", ".avi", ".mts", ".m2ts", ".wmv", ".mpg", ".mpeg"},
    "图片": {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".heic", ".avif", ".psd"},
    "字幕": {".srt", ".vtt", ".ass", ".ssa"},
}
# 只拦能由文件类型确定的错投。图文设定、凭证截图、带字幕的原片和参考包允许混合格式。
WRONG_FOLDER = {
    "音频": {"商品原图", "角色", "场景", "道具", "实拍视频", "已有分镜", "脚本资料", "已有剧本"},
    "视频": {"商品原图", "音频", "脚本资料", "已有剧本"},
    "图片": {"音频", "实拍视频"},
    "字幕": {"商品原图", "角色", "场景", "道具", "音频"},
}


def inputs(kind, layout):
    if kind == "drama":
        for folder, label in INBOX:
            yield f"{layout['inbox']}/{folder}", label
    for folder, label in ASSETS[kind]:
        yield f"{layout['assets']}/{folder}", label


def media_type(path):
    suffix = path.suffix.casefold()
    return next((media for media, extensions in MEDIA.items() if suffix in extensions), "")


def media_header(path):
    """只核对投放区内的常见格式标记。无法确认的容器、短文件或无标记格式不推断。"""
    with path.open("rb", buffering=0) as stream:
        head = stream.read(64)
    if head.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a")):
        return "图片"
    if head.startswith(b"RIFF"):
        return {b"WAVE": "音频", b"WEBP": "图片", b"AVI ": "视频"}.get(head[8:12])
    if head.startswith((b"fLaC", b"ID3\x02", b"ID3\x03", b"ID3\x04")):
        return "音频"
    if head.startswith(b"OggS") and (b"OpusHead" in head or b"\x01vorbis" in head):
        return "音频"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"M4A ", b"M4B "):
            return "音频"
        if brand in (b"heic", b"heix", b"avif"):
            return "图片"
        if brand in (b"mp41", b"mp42", b"isom", b"M4V ", b"qt  "):
            # 仅能排除普通图片，不能断定容器内是否含视频轨。
            return "音视频"
    return None


def material_file(path, meta):
    """计数和错投核对使用相同的有效文件范围。"""
    name = path.name.casefold()
    return (meta.st_size and not name.startswith((".", "~$", "api_key"))
            and not name.endswith((".tmp", ".bak", ".lock", ".part", "~"))
            and name not in {"desktop.ini", "thumbs.db"})


def recommend(path, kind, layout, media=None):
    """只给原件归属建议。没有足够用途信息的图片先按参考图提示，不当作商品或角色原图。"""
    stem = path.stem.casefold()
    media = media or media_type(path)
    script = "已有剧本" if kind == "drama" else "脚本资料"
    reference = {"short": "参考", "commerce": "风格参考", "drama": "参考资料"}[kind]
    if media == "音频":
        folder = "音频"
    elif media == "字幕":
        folder = script
    elif re.search(r"分镜|宫格|storyboard|^sb$", stem):
        folder = "已有分镜"
    elif media in ("视频", "音视频"):
        folder = reference if re.search("参考|样片|对标", stem) else "实拍视频"
    elif re.search("授权|许可|版权", stem):
        folder = "授权凭证"
    elif kind == "commerce" and re.search("品牌|商标|logo|包装规范", stem):
        folder = "品牌素材"
    elif kind == "commerce" and re.search("报价|价格|促销|优惠", stem):
        folder = "报价凭证"
    elif kind == "commerce" and re.search("规格|参数|质检", stem):
        folder = "规格证明"
    elif kind == "drama" and (re.search("原著|原书|小说|梗概", stem)
                              or path.suffix.casefold() in {".epub", ".mobi", ".azw3"}):
        folder = "原著"
    elif re.search("参考|样片|对标", stem):
        folder = reference
    elif media == "图片":
        choices = ("商品原图",) if kind == "commerce" else ("角色", "场景", "道具")
        folder = next((c for c in choices if c in stem), reference)
    elif kind == "drama" and not re.search("剧本|脚本|大纲|分场|台词", stem):
        folder = reference
    else:
        folder = script
    target = next(Path(rel) for rel, _ in inputs(kind, layout) if Path(rel).name == folder)
    note = ""
    if media == "图片" and folder == reference:
        note = "，同款商品照片可放商品原图" if kind == "commerce" else "，也可按用途归入角色、场景或道具"
    return target / path.name, note


def brief_guide(guide):
    """正式建档时复用已有项目说明，链接相对管理目录，搬家后仍然可用。"""
    return ("\n## 素材投放位置\n\n已有资源按用途放入以下文件夹。每份保留一处，未使用的类别留空。\n\n"
            + "".join(f"- [{row['relative']}/](../{row['relative']}/)　{row['label']}\n" for row in guide))


def extra_directories(kind, layout, episodes):
    project = layout["project"]
    for name in (".studio", "_reviews", "_refs", "_eval", "_inputs"):
        yield f"{project}/{name}"
    if kind == "commerce":
        yield f"{project}/commerce"
    if kind == "drama":
        yield f"{project}/_novel"
        yield f"{layout['shots']}/审核"
        for ep in range(1, episodes + 1):
            yield f"{project}/_inputs/第{ep}集"
            yield f"{layout['publish']}/第{ep}集"
    for path, _ in inputs(kind, layout):
        yield path


def pending_kind(root, form, layout):
    """空骨架与已建档后丢失配置的工程分开处理。"""
    if form not in ("short", "drama"):
        return None
    project = root / layout["project"]
    if any(os.path.lexists(p) for p in (root / "studio.json", project / "studio.json",
                                        project / "brief.md", project / "project-status.md")):
        return None
    if not (project / "_inputs").is_dir() or not (project / ".studio").is_dir():
        return None
    kind = form
    if form == "short":
        business = project / "commerce"
        if any(os.path.lexists(business / name) for name in ("product.json", "plan.json")):
            return None
        if business.is_dir() or (root / layout["assets"] / "商品原图").is_dir():
            kind = "commerce"
    # 仍在投放时删除一个空分类，不应把剩余空目录判成已建档的旧工程。
    if any((root / path).is_dir() for path, _ in inputs(kind, layout)):
        return kind
    return None


def check_path(path):
    if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
        raise ValueError(f"投放位置不能是链接，请指定真实路径：{path}")


def check_root(root, layouts):
    for path in (*reversed(root.parents), root):
        check_path(path)
        if path.exists() and not path.is_dir():
            raise ValueError(f"作品路径必须是文件夹：{path}")
        if (path / "SKILL.md").is_file() and (path / "scripts/studio.py").is_file():
            raise ValueError("请指定工作室技能目录之外的作品文件夹")
        if path != root and ((path / "studio.json").is_file() or any(
                (path / layout["project"] / "studio.json").is_file()
                or ((path / layout["script"]).is_dir() and (path / layout["shots"]).is_dir())
                for layout in layouts)):
            raise ValueError(f"请在已有作品 {path} 之外指定独立文件夹")


def episode_count(root, layout, requested):
    """重跑可扩集，不因未指定集数或更小的数字遗忘已准备的分集。"""
    folder = root / layout["script"]
    check_path(folder)
    current = 0
    if folder.is_dir():
        for path in folder.iterdir():
            match = re.fullmatch(r"第(\d+)集", path.name)
            if match:
                current = max(current, int(match[1]))
    if requested is not None and requested < current:
        raise ValueError(f"已备至第{current}集，请核对集数，保留原目录")
    return requested if requested is not None else current or 1


def inspect(root, kind, layout, directories):
    """仅允许指定投放区有素材，遍历前检查链接，绝不读取或转移文件内容。"""
    destinations = dict(inputs(kind, layout))
    received = {rel: [] for rel in destinations}
    planned = set(directories)
    present = set()
    stack = [(root, None)] if root.is_dir() else []
    while stack:
        folder, category = stack.pop()
        for path in folder.iterdir():
            check_path(path)
            rel = path.relative_to(root).as_posix()
            if path.is_dir():
                if not category and rel not in planned:
                    raise ValueError(f"目录含其他内容，请另选空文件夹或核对位置：{path}")
                if category and path.name in ("02_项目", "02_项目文档", ".git"):
                    raise ValueError(f"投放区混入其他项目：{path}")
                if category and (path.name.casefold() in EXCLUDED_DIRS
                                 or path.name.casefold() in (".venv", "node_modules")
                                 or path.name.casefold().endswith("云端ai key")):
                    continue
                if not category:
                    present.add(rel)
                stack.append((path, rel if rel in destinations else category))
                continue
            meta = path.lstat()
            if (not category and path.name != "studio.json" and stat.S_ISREG(meta.st_mode)
                    and material_file(path, meta) and not any(
                        d.casefold().endswith("云端ai key") for d in path.relative_to(root).parts[:-1])):
                target, note = recommend(path, kind, layout)
                raise ValueError(f"文件在投放区外：{path}。若是本作原件，建议放入 {target.as_posix()}{note}。"
                                 "若是其他项目，请另选空文件夹")
            if not category or path.name == "studio.json" or not stat.S_ISREG(meta.st_mode):
                raise ValueError(f"请另选空文件夹或核对文件位置：{path}")
            if material_file(path, meta):
                received[category].append(rel)
    guide = [{"relative": rel, "path": str(root / rel), "label": label,
              "count": len(received[rel]), "files": sorted(received[rel])}
             for rel, label in destinations.items()]
    return guide, planned - present
