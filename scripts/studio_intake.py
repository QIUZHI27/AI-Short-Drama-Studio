"""新作品的空目录与投放指引。用目录识别待投放状态，不写标志文件。"""
import os
import re
import stat

if __package__:
    from .state_io import EXCLUDED_DIRS
else:
    from state_io import EXCLUDED_DIRS


NAMES = {"short": "短视频", "drama": "短剧", "commerce": "带货视频"}
ART = (("角色", "角色图、人物设定或服装参考"),
       ("场景", "场景图、环境参考或空间设定"),
       ("道具", "道具图和细节参考"))
AUDIO = ("音频", "配音、音乐、音效及已有录音")
SCRIPT = ("脚本资料", "选题、需求、文案或已有脚本")
ASSETS = {
    "short": (SCRIPT, *ART, ("实拍视频", "实拍原片或可用片段"), ("参考", "风格参考片、画面示例"), AUDIO),
    "drama": (*ART, AUDIO),
    "commerce": (("商品原图", "同一商品规格的正面、背面、细节和包装原图"),
                 ("实拍视频", "商品开箱、使用演示或实测原片"),
                 ("规格证明", "规格参数、商品说明及卖点依据"),
                 ("报价凭证", "标明价格、活动条件和有效期的凭证"),
                 ("授权凭证", "可用素材、肖像和音乐的授权范围与期限"),
                 AUDIO, ("风格参考", "只供参考的样片、画面风格"), SCRIPT),
}
INBOX = (("原著", "原著、故事梗概或改编素材"),
         ("已有剧本", "已有剧本、分集大纲或分场稿，按集标明文件名"),
         ("参考资料", "风格参考片、世界观资料或其他设定"))
SUPPORT_FOLDERS = {name for name, _ in ASSETS["commerce"]} - {"商品原图", "实拍视频"}


def inputs(kind, layout):
    if kind == "drama":
        for folder, label in INBOX:
            yield f"{layout['inbox']}/{folder}", label
    for folder, label in ASSETS[kind]:
        yield f"{layout['assets']}/{folder}", label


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
    counts = dict.fromkeys(destinations, 0)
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
                if category and (path.name.casefold() in EXCLUDED_DIRS or path.name.casefold().endswith("云端ai key")):
                    continue
                if not category:
                    present.add(rel)
                stack.append((path, rel if rel in destinations else category))
                continue
            meta = path.lstat()
            if not category or path.name == "studio.json" or not stat.S_ISREG(meta.st_mode):
                raise ValueError(f"请另选空文件夹或核对文件位置：{path}")
            if (not path.name.lower().startswith((".", "~$", "api_key"))
                    and not path.name.lower().endswith((".tmp", ".bak", ".lock", ".part", "~"))
                    and path.name.lower() not in ("desktop.ini", "thumbs.db")
                    and meta.st_size):
                counts[category] += 1
    guide = [{"relative": rel, "path": str(root / rel), "label": label, "count": counts[rel]}
             for rel, label in destinations.items()]
    return guide, planned - present
