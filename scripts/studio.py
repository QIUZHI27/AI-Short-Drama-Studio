#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""短剧工作室总控（ai-short-drama-studio）。

十段弹性路由：01 概念 → 02 角色 → 03 世界观 → 04 分场 → 05 剧本融合
→ 06 资产 → 07 表演 → 08 分镜提示词 → 09 出片 → 10 后期发布。
每段可单独进入（单阶段模式），也可顺序推进（全流程模式）；上游改动
只把下游标为可能过期，不自动重写。

用法:
    python scripts/studio.py route "用户原话" [--root 作品目录]
    python scripts/studio.py prepare <作品目录> --form short|drama [--profile commerce] [--json]
    python scripts/studio.py init <作品目录> [--title 标题] [--episodes N] [--form short --target 30]
    python scripts/studio.py status <作品目录> [--brief] [--episode N | --impact @素材名] [--json]
    python scripts/studio.py check <作品目录> [--brief] [--episode N | --require-review] [--json]
    python scripts/studio.py board <作品目录> [--check] [--require-review] [--out 看板.html]
    python scripts/studio.py files <作品目录> [--json] [--apply]
    python scripts/studio.py selftest

短片七目录、短剧十一目录由 project_directories 统一定义。
项目配置、控制文档、账本和看板放在 02_项目/ 或 02_项目文档/。

布局兼容（ponytail: 老项目不迁移，扫盘时自动判别；当最后一个 v2 项目迁走后
可删 detect_layout 的 v2 分支）:
    <项目>/第N集/{剧本.md,分镜/,成片/} + 素材/ + 场景板/

英文名兼容（2026-12-05 中文目录改造）：LAYOUT_V3_EN 为旧名映射，磁盘上存在
英文目录时自动使用英文名，新建项目一律用中文名。

退出码: 0=正常/检查通过, 1=检查有失败, 2=用法/路径错误
"""
import argparse
import contextlib
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

if __package__:
    from . import project_archive, project_files, studio_board, studio_guide, studio_intake, versions
    from .state_io import (PROJECT_FOLDERS, PROJECT_RECORDS, SHORT_DIRS, atomic_writer, file_revision, project_path,
                           short_dir, short_master, single_location, source_files, strict_json, write_json)
else:
    import project_archive
    import project_files
    import studio_board
    import studio_guide
    import studio_intake
    import versions
    from state_io import (PROJECT_FOLDERS, PROJECT_RECORDS, SHORT_DIRS, atomic_writer, file_revision, project_path,
                          short_dir, short_master, single_location, source_files, strict_json, write_json)

HERE = Path(__file__).resolve().parent
STUDIO_NAME = "studio.json"
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
SB_EXTS = {".json"}
# 分镜目录里的非分镜 JSON：账本/清单/派生索引都不当分镜校验（2026-12-06）
NON_STORYBOARD_JSON = {"当前版本清单.json", "studio.json", "_manifest.json", "_ledger.json", "_impact.json", "_inputs.json",
                       "_continuity.json"}
VIDEO_EXTS = {".mp4", ".mov", ".webm"}
EP_RE = re.compile(r"^第(\d+)集$")
CONFIG_DEFAULTS = {
    "schema": 3,
    "form": "drama",
    "title": "",
    "aspect": "9:16",
    "model": "seedance-2.5",
    "episodes": 1,
    "scene_plate": None,
    "voices": {},
    "notes": "",
}
# 注意：layout 不进默认值——进了默认值会让老项目的 studio.json 被误判成 v3

# 三种形态（2026-12-06）：
#   drama   短剧    多集叙事，集级子目录，逐集解锁
#   short   短视频  单条 ≤60s，扁平目录，一次交付
#   replica 视频复刻 治理层只识别，执行器在外部技能（shot-cut-calibrator +
#           viggle-first-pass-automation + viggle-remake-prompt），本仓不接管
FORMS = ("drama", "short", "replica")
SCRIPT_NAMES = {"drama": "剧本.md", "short": "脚本.md", "replica": None}

# 复刻形态的固定目录（外部技能 init 建好，本仓只读不建）
REPLICA_DIRS = {
    "input": "00_输入",
    "cuts": "01_切片",
    "prompts": "02_提示词",
    "pass1": "03_一采",
    "review": "04_审核",
    "tasks": "05_任务记录",
    "pass2": "06_二采",
    "refs": "07_人物替换",
    "keys": "08_云端AI key",
}
# 复刻七步（AGENTS.md 定版）：每步有可判定的产物
REPLICA_STEPS = (
    ("cuts", "切镜", "01_切片", "切片预览经用户认可（_ledger 或 project.json 的 cuts_reviewed）"),
    ("prompts", "提示词", "02_提示词", "每段一份六段式英文，段名独占一行"),
    ("pass1", "一采", "03_一采", "逐段出片，按段号命名"),
    ("assemble1", "一采接缝", "04_审核/一采成片.mp4", "总帧数 == 源片总帧"),
    ("dualtrack", "双轨审核", "04_审核/双轨审核.html", "整片 + 逐片两轨都看"),
    ("pass2", "二采", "06_二采", "只对已审通过的一采做"),
    ("assemble2", "二采接缝", "06_二采/批次/二采成片.mp4", "最终交付物"),
)

# ---- 十段阶段表 ----
# key 是稳定标识（机读、看板着色、selftest 断言都用它）；label 是中文段名。
# 前五段是创作段（v3 新增 01-04 与 07），后五段对应 v2 的五工位。
STAGE_SEQ = (
    ("concept", "概念锚定"),
    ("characters", "角色圣经"),
    ("world", "世界观设定"),
    ("treatment", "分场大纲"),
    ("script", "剧本融合"),
    ("assets", "资产与场景板"),
    ("performance", "表演层"),
    ("storyboard", "分镜与提示词"),
    ("video", "出片与台账"),
    ("post", "后期与发布"),
)
STAGE_KEYS = tuple(k for k, _ in STAGE_SEQ)

# 短视频形态沿用同一套阶段键，只有末段与首段改名（脚本台/发布台）
STAGE_NAMES = {
    "drama": dict(STAGE_SEQ),
    "short": dict(STAGE_SEQ,
                  concept="脚本概念", script="脚本台", assets="素材台", post="发布台"),
}

# v2 五工位名（旧项目看板与话术仍用这些词）
V2_STAGE_NAMES = ("剧本台", "角色与场景台", "分镜台", "出片台", "后期台")

# 七目录布局：阶段 → 目录（相对项目根）。中文名 + 序号，2026-12-05 起新建项目用这套。
# 序号与十段路由对齐：01 概念/02 角色/03 世界观 共用「故事」、04 分场 05 剧本共用「剧本」、
# 06 资产、07 表演、08 分镜提示词 共用「分镜」「提示词」、09/10 出片发布。
LAYOUT_V3 = {
    "project": PROJECT_FOLDERS["drama"],
    "inbox": "01_原始素材投放区",
    "story": "03_故事",
    "script": "04_剧本",
    "assets": "05_资产",
    "performance": "06_表演",
    "shots": "07_分镜",
    "prompts": "08_提示词",
    "plates": "09_场景板",
    "publish": "10_发布",
    "keys": "11_云端AI key",
}
# 短视频形态独立骨架（2026-12-06 用户要求「短剧与短视频完全隔离」）：
# 7 目录，与短剧的 11 个顶层目录**零重名**——脚本仅凭目录名即可判形态，
# 不再依赖 studio.json 的 form 字段。单条交付只保留真正用得上的层：
# 脚本.md 自带分镜表，故无独立「故事/表演/场景板/提示词」层。
LAYOUT_SHORT = {
    "project": PROJECT_FOLDERS["short"],
    "inbox": "01_资产",
    # 概念和角色并进项目，提示词可随脚本或单独放入子目录。
    "story": "02_项目",
    "script": "03_脚本",
    "assets": "01_资产",
    "performance": "02_项目",
    "shots": "04_分镜",
    "prompts": "03_脚本/提示词",
    "plates": "__none__",
    **SHORT_DIRS,
}
# 短视频形态真正要建的目录（别名项不重复建）
SHORT_TOP_DIRS = tuple(LAYOUT_SHORT[key] for key in ("assets", "project", "script", "shots", *SHORT_DIRS))
DRAMA_TOP_DIRS = tuple(sorted(LAYOUT_V3.values()))
# 旧英文目录名：磁盘上存在时沿用，保证老项目不被误判与漏读。
LAYOUT_V3_EN = {
    "project": "00_project",
    "inbox": "00_inbox",
    "story": "01_story",
    "script": "02_script",
    "assets": "03_assets",
    "performance": "04_performance",
    "shots": "05_shots",
    "prompts": "06_prompts",
    "plates": "场景板",
}
# 旧中文带序名（2026-12-05 首版，00/00 重复序号）：磁盘存在时沿用，避免刚建的项目失效
LAYOUT_V3_CN_DUP00 = {
    "project": "00_项目文档",
    "inbox": "00_原始素材投放区",
    "story": "01_故事",
    "script": "02_剧本",
    "assets": "03_资产",
    "performance": "04_表演",
    "shots": "05_分镜",
    "prompts": "06_提示词",
    "plates": "07_场景板",
}
# 无序号中文名（2026-12-05 首版改造）：磁盘存在时同样沿用
LAYOUT_V3_CN_PLAIN = {
    "project": "项目文档",
    "inbox": "原始素材投放区",
    "story": "故事",
    "script": "剧本",
    "assets": "资产",
    "performance": "表演",
    "shots": "分镜",
    "prompts": "提示词",
    "plates": "场景板",
}
# v2 布局回退路径：素材目录与集目录都挂在根上
LAYOUT_V2 = {"assets": "素材", "plates": "场景板"}


def is_short_layout(root: Path, cfg=None):
    """磁盘上是否为短视频独立骨架（2026-12-06 起）。

    判据：`03_脚本/` 与 `04_分镜/` 同时存在。这两个目录名短剧侧不产出，
    所以能单凭目录名认出来，不依赖 studio.json。
    旧短视频项目（共用七目录名）没有这两个，返回 False，走老路径兼容。
    """
    return (root / LAYOUT_SHORT["script"]).is_dir() and (root / LAYOUT_SHORT["shots"]).is_dir()


def resolve_layout(root: Path, cfg=None):
    """按磁盘实况解析目录名：短视频独立骨架 > 新带序 > 旧带序(00重复) > 无序号中文 > 旧英文。

    规则：任一端点目录（项目文档系 或 剧本系）存在即认定该套命名。
    多套都存在时按上述优先级取第一套，不混读。
    2026-12-06：短视频形态改独立骨架后，先判它，避免与短剧七目录混读。
    """
    if is_short_layout(root, cfg):
        return {**LAYOUT_SHORT, **{k: short_dir(root, k) for k in SHORT_DIRS}}
    candidates = (LAYOUT_V3, LAYOUT_V3_CN_DUP00, LAYOUT_V3_CN_PLAIN, LAYOUT_V3_EN)
    for names in candidates:
        if (root / names["project"]).is_dir() or (root / names["script"]).is_dir():
            return dict(names)
    return dict(LAYOUT_V3)


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def detect_layout(root: Path, cfg=None):
    """判项目布局：v3=七目录，v2=旧多集目录。

    判据顺序：studio.json 的 schema 字段（v2 项目显式落 v2）→ layout 字段
    （新项目建时写明）→ 磁盘特征（中文或英文七目录任一存在即 v3）。
    """
    cfg = cfg or {}
    if int(cfg.get("schema") or 0) <= 2:
        return "v2"
    layout = cfg.get("layout")
    if layout in ("v3", "v2"):
        return layout
    names = resolve_layout(root, cfg)
    if (root / names["project"]).is_dir() or (root / names["script"]).is_dir():
        return "v3"
    return "v2"


def layout_paths(root: Path, cfg=None):
    """返回本项目实际使用的目录路径表（v3 七目录或 v2 回退）。"""
    if detect_layout(root, cfg) == "v3":
        names = resolve_layout(root, cfg)
        return {k: root / v for k, v in names.items()}
    return {"inbox": root / "01_原始素材投放区",
            "project": root / "02_项目文档",
            "assets": root / LAYOUT_V2["assets"],
            "plates": root / LAYOUT_V2["plates"]}


def episode_dirs(root: Path):
    out = []
    if not root.is_dir():
        return out
    for p in root.iterdir():
        m = EP_RE.match(p.name)
        if p.is_dir() and m:
            out.append((int(m.group(1)), p))
    return sorted(out)


def episode_nums(root: Path, cfg=None):
    """集号来源：v3 取剧本、分镜和提示词目录的并集；v2 从项目根 第N集 取。

    两处都有时取并集，避免刚迁移到一半的项目漏集。
    """
    nums = {n for n, _ in episode_dirs(root)}
    if detect_layout(root, cfg) == "v3":
        names = resolve_layout(root, cfg)
        for key in ("script", "shots", "prompts"):
            nums.update(n for n, _ in episode_dirs(root / names[key]))
    return sorted(nums)


def unit_dirs(root: Path, cfg, num, *, names=None):
    """单集的全部阶段目录（v3）或同一目录（v2，各段共用）。

    v3 下每段一个目录，返回字典；v2 下所有段指向同一个 第N集/ 目录，
    下游代码只认 has-mapping，不必分支。
    """
    if names is None:
        names = resolve_layout(root, cfg) if detect_layout(root, cfg) == "v3" else {}
    if names:
        return {
            "story": root / names["story"] / f"第{num}集",
            "script": root / names["script"] / f"第{num}集",
            "performance": root / names["performance"] / f"第{num}集",
            "shots": root / names["shots"] / f"第{num}集",
            "prompts": root / names["prompts"] / f"第{num}集",
        }
    old = root / f"第{num}集"
    return {"story": old, "script": old, "performance": old,
            "shots": old, "prompts": old}


def units(root: Path, cfg):
    """工位推进单位：短剧=每集一个，短视频=整个项目一条。

    每个单位带齐十段用到的全部路径，下游扫盘只看这里的字段。
    """
    if (cfg.get("form") or "drama") == "short":
        if detect_layout(root, cfg) == "v3":
            names = resolve_layout(root, cfg)
            sp = root / names["script"]
            return [{"label": "本片", "num": 1, "dir": sp,
                     "script": single_location(root, sp / SCRIPT_NAMES["short"]),
                     "story": root / names["story"],
                     "performance": root / names["performance"],
                     "shots": root / names["shots"],
                     "prompts": root / names["prompts"],
                     "sbd": root / names["shots"]}]
        return [{"label": "本片", "num": 1, "dir": root,
                 "script": root / SCRIPT_NAMES["short"],
                 "story": root, "performance": root,
                 "shots": root, "prompts": root, "sbd": root}]

    out = []
    # 一次扫描内布局一致，避免为每一集反复查询同样的顶层目录。
    names = resolve_layout(root, cfg) if detect_layout(root, cfg) == "v3" else {}
    for num in episode_nums(root, cfg):
        d = unit_dirs(root, cfg, num, names=names)
        out.append({"label": f"第{num}集", "num": num, "dir": d["script"],
                    "script": d["script"] / SCRIPT_NAMES["drama"],
                    "story": d["story"], "performance": d["performance"],
                    "shots": d["shots"], "prompts": d["prompts"],
                    "sbd": shots_dir(root, cfg, d, v3=bool(names))})
    return out


def shots_dir(root: Path, cfg, d, *, v3=None):
    """分镜文件所在目录（含 sb.json / 视频段 / 成片）。

    v3 直接用 05_shots/第N集；v2 是 第N集/分镜。显式算出来避免
    靠目录名猜布局——新旧布局的集目录名都以「第」开头，猜不准。
    """
    if v3 is None:
        v3 = detect_layout(root, cfg) == "v3"
    if v3:
        return d["shots"]
    return d["script"] / "分镜"


class ConfigError(ValueError):
    """已有配置无法使用，禁止静默切换到默认工程。"""


def load_config(root: Path):
    cfg = dict(CONFIG_DEFAULTS)
    f = project_path(root, STUDIO_NAME)
    if f.is_file():
        try:
            data = strict_json(f.read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict) or data.get("form", "drama") not in FORMS:
                raise ValueError("需要 JSON 对象，form 仅支持 drama / short / replica")
            cfg.update(data)
            for key in ("schema", "episodes"):
                cfg[key] = int(cfg[key] or 0)
            if cfg.get("scene_plate") and not isinstance(cfg["scene_plate"], str):
                raise ValueError("scene_plate 须为路径字符串")
        except (ValueError, TypeError, OverflowError, OSError, RecursionError) as exc:
            raise ConfigError(f"请先修复 {f}：{exc}") from exc
    else:
        cfg["form"] = detect_form_by_dirs(root) or "drama"
        if pending_intake(root, cfg["form"]) == "commerce":
            cfg["profile"] = "commerce"
    if cfg.get("profile") == "commerce" and cfg["form"] != "short":
        raise ConfigError("commerce 仅用于单条短视频，不能覆盖短剧或复刻")
    if os.path.lexists(root / "02_项目/commerce") and cfg.get("profile") != "commerce":
        raise ConfigError("发现带货计划但 studio.json 未标明 profile=commerce，请先核对工程配置")
    if not cfg.get("title"):
        cfg["title"] = root.name
    return cfg


def save_config(root: Path, cfg: dict):
    f = project_path(root, STUDIO_NAME)
    write_json(f, cfg)
    return f


def _substantive(text):
    """位置、镜号、纯标点和占位词都不能独自证明已写稿。"""
    if not isinstance(text, str):
        return False
    body = text.strip(" \t\r\n[]【】()（）*_-.…，。:：")
    return (any(c.isalpha() for c in body)
            and not re.fullmatch(r"待填(?:写)?|待补(?:充)?|待定|待设计|占位(?:符)?|TODO|FIXME|TBD|XXX", body, re.I))


def script_ready(p: Path):
    if not p.is_file() or p.is_symlink():
        return False
    if __package__:
        from .validate_storyboard import read_text_any
    else:
        from validate_storyboard import read_text_any
    try:
        text = read_text_any(p)
    except (OSError, ValueError):
        return False
    # 带货脚本的空模板有十余行标题与表头，按行数会误报已写完。
    for line in re.sub(r"<!--.*?-->", "", text, flags=re.S).splitlines():
        line = line.strip()
        if line.startswith(("#", "（本集剧本：", "（本文件=短端口播稿")) or "|" in line:
            continue
        if _substantive(line):
            return True
    return "|" in text and _has_storyboard_table(p, script_text=text)


def list_files(d: Path, exts=("",)):
    """进度与引用检查使用同一份目录排除表，避免备份、审核截图和系统文件冒充产物。"""
    if not d.is_dir() or d.is_symlink() or getattr(d, "is_junction", lambda: False)():
        return []
    return [p for p in source_files(d, tuple(exts))
            if not p.name.startswith((".", "~$"))
            and p.name.casefold() not in {"thumbs.db", "desktop.ini"}
            and not p.name.casefold().endswith((".tmp", ".bak", ".lock", ".part", "~"))
            and p.is_file()]


def storyboard_jsons(shots: Path):
    """分镜 JSON：v3 在 05_shots/第N集/，v2 在 第N集/分镜/。传目录即可。"""
    return sorted(p for p in shots.glob("*.json")
                  if p.name not in NON_STORYBOARD_JSON and p.is_file())


def _board_ready(path):
    """只用于进度。保留空白或损坏的文件给 check 定位原件。"""
    if path.suffix.lower() != ".json":
        return True  # Markdown 已由 _has_storyboard_table 筛选。
    if __package__:
        from .validate_storyboard import load
    else:
        from validate_storyboard import load
    try:
        data = load(path)
    except (OSError, ValueError, RecursionError):
        return False
    shots = data.get("shots") if isinstance(data, dict) else None
    return isinstance(shots, list) and any(
        isinstance(shot, dict) and _substantive(shot.get("prompt_text")) for shot in shots)


def prompt_sources(root, cfg, unit):
    """状态与机检共用稿件清单。旧布局的整集目录不等于提示词目录。"""
    v3 = detect_layout(root, cfg) == "v3"
    if v3 and unit["prompts"].name != "__none__":
        for path in sorted(unit["prompts"].glob("*")):
            if path.is_file() and path.suffix.lower() in (".md", ".txt"):
                yield path, "--table" if _has_prompt_table(path) else "--text"
    if cfg.get("form") != "short":
        return
    shots = unit["sbd"] if v3 else root / "07_分镜"
    for path in [unit["script"], *sorted(shots.glob("*.md"))]:
        if path.is_file() and _has_prompt_table(path):
            yield path, "--table"


def _has_prompt_table(path):
    if __package__:
        from .lint_prompt import extract_from_table
    else:
        from lint_prompt import extract_from_table
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return True  # 交给子检查报出具体读错，不能静默漏检。
    return bool(extract_from_table(text))


def _has_storyboard_table(path: Path, *, script_text=None):
    """仅识别分镜范围内的数据行。口播正文可算已写脚本，不能替代画面。"""
    if __package__:
        from . import short_plan
        from .lint_prompt import VISUAL_COLUMNS
    else:
        import short_plan
        from lint_prompt import VISUAL_COLUMNS
    try:
        text = path.read_text(encoding="utf-8-sig") if script_text is None else script_text
    except (OSError, UnicodeError):
        return False
    shot_ids = {"镜号", "镜头号", "分镜号", "shot"}
    scoped = any(short_plan.BOARD_RE.search(h) and not short_plan.EXAMPLE_RE.search(h)
                 for h in short_plan.HEAD_RE.findall(text))
    table_rows = set()
    for number, headers, cells in short_plan.storyboard_rows(text):
        table_rows.add(number)
        if script_text is not None and any(h in {"口播", "台词", "旁白", "对白"} and _substantive(c)
                                           for h, c in zip(headers, cells)):
            return True
        visual = VISUAL_COLUMNS.intersection(headers)
        if not (visual or scoped or shot_ids.intersection(headers)):
            continue
        content = visual or {h for h in headers if h not in shot_ids
                             and not short_plan.TIME_HEADER_RE.fullmatch(h)
                             and not short_plan.DURATION_HEADER_RE.fullmatch(h)}
        if any(h in content and _substantive(c) for h, c in zip(headers, cells)):
            return True
    # 无表头的旧稿以时间区间开头，可能只有一行。
    for number, line in short_plan.storyboard_lines(text):
        if number in table_rows:
            continue
        cells = short_plan.table_cells(line)
        if (cells and short_plan.SHOT_LINE_RE.fullmatch(cells[0])
                and any(_substantive(cell) for cell in cells[1:])):
            return True
    return False


def short_storyboard_root(root: Path, cfg=None):
    """短片主稿跟随脚本台，另收分镜目录内的 JSON 与有实际分镜表的 Markdown。"""
    cfg = {**(load_config(root) if cfg is None else cfg), "form": "short"}
    unit = units(root, cfg)[0]
    shots = unit["sbd"] if detect_layout(root, cfg) == "v3" else root / "07_分镜"
    docs = [*sorted(shots.glob("*.md")), unit["script"]]
    return storyboard_jsons(shots) + [p for p in docs if p.is_file() and _has_storyboard_table(p)]


def _track_videos(shots: Path, name: str):
    """和双轨审核页一样只取当层视频，兼容旧集目录下的分镜层。"""
    for d in (shots / name, shots / "分镜" / name):
        if d.is_dir():
            vids = sorted(p for p in d.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXTS)
            if vids:
                return vids
    return []


def video_segments(shots: Path):
    return _track_videos(shots, "视频段")


def final_videos(shots: Path):
    return _track_videos(shots, "成片")


def _times(files):
    # 秒级快照。忽略解压后异常的纪元时间，不从相同显示时间推断先后。
    return [t for p in files if (t := int(p.stat().st_mtime)) > 946684800]


def fmt_time(ts):
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def publish_files(root: Path, cfg=None):
    """发布包文件：按实际布局取目录（短视频 06_发布 或旧 05_发布 / 短剧 10_发布 / v2 发布）。"""
    names = resolve_layout(root, cfg or {})
    if "final" in names:
        return list_files(root / names["publish"])
    cands = [names.get("publish"), "10_发布", "发布"]
    for name in cands:
        if not name:
            continue
        d = root / name
        if d.is_dir():
            return list_files(d)
    return []


def doc_ready(p: Path, min_lines=2):
    """文档段产物判定：存在、非空、且不是模板占位。

    比剧本判定松——上游创作段没有固定小节要求，只判「写了没有」，
    内容质量仍由 review-rubric 的人工项兜。
    """
    if not p.is_file():
        return False
    try:
        text = p.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    body = [ln for ln in text.splitlines() if ln.strip()]
    if len(body) < min_lines:
        return False
    head = "\n".join(body[:6])
    return not re.search(r"（填|待填|TODO|XXX|占位）", head)


def stage_docs(root: Path, cfg, key):
    """上游三段（概念/角色/世界观）的产物路径；v3 在 01_story，v2 无此段。"""
    if detect_layout(root, cfg) != "v3":
        return None
    names = {"concept": "synopsis.md", "characters": "characters.md",
             "world": "worldbuilding.md"}
    return root / resolve_layout(root, cfg)["story"] / names[key]


def detect_replica(root: Path):
    """判复刻项目：有 00_输入/ 且 project.json 或 01_切片/ 存在。

    复刻项目的目录由外部技能 init 建立，与本仓七目录完全不同名，故用独立判据，
    不参与 detect_layout 的 v2/v3 判断。
    """
    if not (root / REPLICA_DIRS["input"]).is_dir():
        return False
    return (root / "project.json").is_file() or (root / REPLICA_DIRS["cuts"]).is_dir()


def _replica_cuts(root, cuts_dir, manifest):
    """相对路径只按作品、清单和切片目录解析，清单损坏时不能靠目录里的旧片补齐。"""
    if not manifest.is_file():
        return [p.stem for p in cuts_dir.glob("*.mp4") if p.is_file() and p.name != "source24.mp4"
                and not p.name.endswith(".part.mp4")]
    data = strict_json(manifest.read_text(encoding="utf-8-sig"))
    rows = data.get("segments") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not rows:
        raise ValueError("没有切片清单")
    files = {}
    for row in rows:
        name = row.get("path") if isinstance(row, dict) else None
        if not isinstance(name, str) or not name:
            raise ValueError("切片路径无效")
        path = next((p for d in (root, manifest.parent, cuts_dir) if (p := d / name).is_file()), None)
        if not path or path.name == "source24.mp4" or path.resolve() in files:
            raise ValueError("切片缺失或重复")
        label = row.get("label") or path.stem
        if not isinstance(label, str) or label in files.values():
            raise ValueError("切片编号无效或重复")
        files[path.resolve()] = label
    return list(files.values())


def _second_pass(folder):
    """有云端批次指针时只认当批次的当前输出，不能把旧版、临时片和重试计成新段。"""
    pointer = folder / "当前批次.json"
    if pointer.is_file():
        current = strict_json(pointer.read_text(encoding="utf-8-sig"))
        batch_id = current.get("batch_id") if isinstance(current, dict) else None
        if not isinstance(batch_id, str) or not re.fullmatch("[a-f0-9]{64}", batch_id):
            raise ValueError("当前批次无效")
        batch_dir = folder / "批次" / batch_id[:20]
        data = strict_json((batch_dir / "batch.json").read_text(encoding="utf-8-sig"))
        jobs = data.get("jobs") if isinstance(data, dict) else None
        if not isinstance(jobs, dict) or not jobs or not all(isinstance(job, dict) for job in jobs.values()):
            raise ValueError("任务记录缺失")
        labels = set()
        for label, job in jobs.items():
            if job.get("status") != "complete" or not isinstance(job.get("output"), str):
                continue
            name = Path(job["output"]).name
            if re.fullmatch(re.escape(label) + r"\.v\d+\.mp4", name) and (batch_dir / "片段" / name).is_file():
                labels.add(label)
        final = batch_dir / "二采成片.mp4"
        return labels, final, bool(data.get("final")) and final.is_file() and len(labels) == len(jobs)
    # 现有本地形态与旧云端形态。多个目录中的同名片段只计一次。
    locations = [folder, folder / "批次"]
    location = next((d for d in locations if (d / "二采成片.mp4").is_file()), folder)
    final = location / "二采成片.mp4"
    labels = {re.sub(r"\.v\d+$", "", p.stem) for d in (*locations, *(d / "片段" for d in locations))
              for p in d.glob("*.mp4") if p.is_file() and p.name != final.name and not p.name.endswith(".part.mp4")}
    return labels, final, final.is_file()


def collect_replica(root: Path):
    """复刻形态的进度采集：七步各判存在性，不读执行器内部状态。

    只做治理层识别——切片质量、一采像不像、接缝好不好都不在这里判，
    那些归外部技能与人工审核。本函数只回答「七步走到哪一步了」。
    """
    proj = root / "project.json"
    meta = {}
    warnings = []
    if proj.is_file():
        try:
            meta = strict_json(proj.read_text(encoding="utf-8-sig"))
            if not isinstance(meta, dict) or not isinstance(meta.get("source_info", {}), dict):
                raise TypeError("复刻项目记录结构异常")
        except (TypeError, ValueError, OSError, RecursionError):
            meta = {}
            warnings.append("project.json 无法读取，先核对复刻工程记录，审核状态暂不采信。")

    # 步骤产物判定
    cuts_dir = root / REPLICA_DIRS["cuts"]
    # 切段清单以 cuts.json 为准（2026-12-06 实测修）：切镜工具会在 01_切片/ 同时留下
    # source24.mp4（24fps 规范化中间片）与 *.npy 分析文件，直接 glob("*.mp4") 会把
    # 中间片算成一段（实测出现「2 段」但只切出 1 段）。
    cuts_json = root / "分析" / "剪切" / "cuts.json"
    if not cuts_json.is_file():
        cuts_json = cuts_dir / "cuts.json"
    try:
        cut_files = _replica_cuts(root, cuts_dir, cuts_json)
    except (ValueError, OSError, RecursionError):
        cut_files = []
        warnings.append("cuts.json 无效或片段缺失、重复，先核对切片清单。")
    cuts_ok = meta.get("cuts_reviewed") is True

    pr_dir = root / REPLICA_DIRS["prompts"]
    pr_files = {p.stem for p in pr_dir.glob("*.txt") if p.is_file()} & set(cut_files)

    p1_dir = root / REPLICA_DIRS["pass1"]
    p1_files = {p.stem for p in p1_dir.glob("*.mp4") if p.is_file()} & set(cut_files)

    rev_dir = root / REPLICA_DIRS["review"]
    asm1 = rev_dir / "一采成片.mp4"
    dual = rev_dir / "双轨审核.html"

    p2_dir = root / REPLICA_DIRS["pass2"]
    try:
        p2_files, asm2, assembled = _second_pass(p2_dir)
        p2_files.intersection_update(cut_files)
    except (ValueError, OSError, RecursionError):
        p2_files, asm2, assembled = set(), p2_dir / "二采成片.mp4", False
        warnings.append("当前批次.json 或对应的 batch.json 无法读取，暂不统计旧批次。")

    steps = [
        {"key": "cuts", "name": "切镜", "done": bool(cut_files) and cuts_ok,
         "detail": f"{len(cut_files)} 片" + ("" if cuts_ok else "（未审）")},
        {"key": "prompts", "name": "提示词", "done": bool(cut_files) and len(pr_files) >= len(cut_files),
         "detail": f"{len(pr_files)}/{len(cut_files)} 份"},
        {"key": "pass1", "name": "一采", "done": bool(cut_files) and len(p1_files) >= len(cut_files),
         "detail": f"{len(p1_files)}/{len(cut_files)} 段"},
        {"key": "assemble1", "name": "一采接缝", "done": asm1.is_file(),
         "detail": asm1.name if asm1.is_file() else "未接缝"},
        {"key": "dualtrack", "name": "双轨审核", "done": dual.is_file() and meta.get("status") in
         ("stage1_approved", "stage2_running", "stage2_done", "delivered"),
         "detail": f"状态 {meta.get('status') or '未知'}"},
        {"key": "pass2", "name": "二采", "done": bool(cut_files) and len(p2_files) >= len(cut_files),
         "detail": f"{len(p2_files)}/{len(cut_files)} 段"},
        {"key": "assemble2", "name": "二采接缝", "done": assembled,
         "detail": asm2.name if assembled else "未接缝"},
    ]
    done_n = sum(1 for s in steps if s["done"])
    nxt = next((s for s in steps if not s["done"]), None)
    info = {
        "form": "replica",
        "project": str(root),
        "title": str(meta["id"])[:8] if meta.get("id") else root.name,
        "source": meta.get("source", ""),
        "status": meta.get("status", ""),
        "steps": steps,
        "done": done_n,
        "total": len(steps),
        "next": nxt,
        "segments": len(cut_files),
        "has_audio": bool(meta.get("source_info", {}).get("has_audio")),
        "warnings": warnings,
    }
    targets = {key: path for key, _, path, _ in REPLICA_STEPS}
    preview = next((cuts_dir / name for name in ("片段预览.html", "切片审核.html")
                    if (cuts_dir / name).is_file()), cuts_dir)
    targets.update(cuts=preview.relative_to(root).as_posix(),
                   assemble2=asm2.relative_to(root).as_posix(), delivery=asm2.relative_to(root).as_posix())
    info["guide"] = studio_guide.replica_guide(info, targets)
    if warnings:
        broken = {"project.json": "project.json", "cuts.json": cuts_json.relative_to(root).as_posix(),
                  "当前批次.json": "06_二采/当前批次.json"}[warnings[0].split()[0]]
        info["guide"].update(kind="repair", title="先核对复刻记录", reason=warnings[0], target=broken)
    return info


def detect_form_by_dirs(root: Path):
    """仅凭顶层目录名判形态（2026-12-06，完全隔离后可用）。

    返回 'drama' / 'short' / 'replica' / None（判不出）。
    优先级：复刻（00_输入 + project.json）> 短视频（03_脚本 + 04_分镜）> 短剧（03_故事 或 04_剧本）。
    旧短视频项目（共用七目录名）会落到 'drama'——这是已知的向后兼容行为，
    靠 studio.json 的 form 字段纠偏；新项目不再有此问题。
    """
    if detect_replica(root):
        return "replica"
    if is_short_layout(root):
        return "short"
    if (root / LAYOUT_V3["story"]).is_dir() or (root / LAYOUT_V3["script"]).is_dir():
        return "drama"
    return None


def _source_materials(root, paths, form):
    """仅统计投放原件。按文件名或所属文件夹的明确集号关联，不读取、搬动原稿。"""
    if paths["project"].name != PROJECT_FOLDERS[form]:
        return {}
    inbox = paths["inbox"]
    if inbox.is_symlink() or getattr(inbox, "is_junction", lambda: False)():
        return {}
    groups = {"script": "脚本资料" if form == "short" else "已有剧本", "board": "已有分镜"}
    if form == "drama":
        groups["novel"] = "原著"
    result = {}
    for key, name in groups.items():
        folder = inbox / name
        episodes = set()
        count = 0
        for path in list_files(folder):
            if (not studio_intake.material_file(path, path.stat())
                    or name in studio_intake.WRONG_FOLDER.get(studio_intake.media_type(path), ())):
                continue
            count += 1
            numbered = (form == "drama" and key != "novel"
                        and re.search(r"第(\d+)集", path.relative_to(folder).as_posix()))
            episodes.add(int(numbered[1]) if numbered else None)
        if count:
            result[key] = (folder.relative_to(root).as_posix(), count, episodes)
    return result


def _creative_media(paths, form, shop):
    """投放原件只统计可用画面和声音。单独放在资产根的旧版素材仍可识别。"""
    assets = paths["assets"]
    support = set()
    if shop:
        support = studio_intake.SUPPORT_FOLDERS
    elif form == "short":
        support = {"脚本资料", "已有分镜", "音频", "授权凭证", "参考"}
    media = studio_intake.MEDIA
    visuals, audio = [], []
    for path in list_files(assets, media["图片"] | media["音频"] | media["视频"]):
        category = path.relative_to(assets).parts[0] if path.parent != assets else ""
        kind = studio_intake.media_type(path)
        if category and (category in studio_intake.WRONG_FOLDER.get(kind, ())
                         or not studio_intake.material_file(path, path.stat())):
            continue
        if kind == "音频":
            audio.append(path)
        elif category not in support:
            visuals.append(path)
    inbox = paths["inbox"]
    if (form == "drama" and not inbox.is_symlink()
            and not getattr(inbox, "is_junction", lambda: False)()):
        visuals.extend(p for p in list_files(inbox / "实拍视频", media["视频"])
                       if studio_intake.material_file(p, p.stat()))
    return visuals, audio


def collect(root: Path):
    cfg = load_config(root)
    form = cfg.get("form") or "drama"
    if form == "replica":
        return collect_replica(root)
    pending = pending_intake(root, form)
    names = STAGE_NAMES[form]
    paths = layout_paths(root, cfg)
    us = units(root, cfg)
    eps = episode_nums(root, cfg)
    cfg_episodes = int(cfg.get("episodes") or 0)
    if form == "drama" and cfg_episodes < len(eps):
        cfg["episodes"] = len(eps)

    per, artifacts, version_gaps = [], [], []
    legacy = detect_layout(root, cfg) == "v2"
    sources = {} if legacy else _source_materials(root, paths, form)
    paths.setdefault("publish", root / ("10_发布" if (root / "10_发布").is_dir() else "发布"))
    for u in us:
        sbd = u["sbd"]
        issue = ""
        segs = video_segments(sbd)
        master = short_master(root) if form == "short" and is_short_layout(root) else None
        finals = [master] if master else final_videos(sbd)
        if versions.exists(sbd) and cfg.get("profile") != "commerce":
            try:
                state = versions.inspect(sbd)
                segs, finals = state["segments"], state["whole"]
                version_gaps.extend(f"{sbd.name} · {g}" for g in state["gaps"])
                issue = "；".join(state["gaps"])
            except (ValueError, OSError, RecursionError) as exc:
                segs, finals = [], []
                issue = f"无法核验送审版，{exc}"
                version_gaps.append(f"{sbd.name} · {issue}")
            if master not in finals:
                master = None
        elif cfg.get("profile") != "commerce" and not legacy and (
                len(final_videos(sbd)) > 1 or master and final_videos(sbd)
                or (sbd / "_ledger.json").is_file() or (sbd.parent / "_ledger.json").is_file()
                or project_path(root, "_review_ledger.jsonl").is_file()):
            if __package__:
                from . import dual_review
            else:
                import dual_review
            state = dual_review.collect(sbd)
            if state.get("other") or any("指纹" in g or "对应路径" in g for g in state["gaps"]):
                issue = "；".join(state["gaps"])
                if issue:
                    version_gaps.append(f"{sbd.name} · {issue}")
            segs, finals = state["segments"], state["whole"]
            if master not in finals:
                master = None
        if not finals and form == "drama" and legacy:
            finals = final_videos(u["dir"])
        artifacts.append((segs, finals))
        boards, unfinished = [], []
        candidates = storyboard_jsons(sbd) if form == "drama" else short_storyboard_root(root, cfg)
        for path in candidates:
            (boards if _board_ready(path) else unfinished).append(str(path.relative_to(root)))
        originals = {k: folder for k, (folder, _, numbers) in sources.items()
                     if None in numbers or u["num"] in numbers}
        per.append({
            "label": u["label"],
            "num": u["num"],
            "script": script_ready(u["script"]),
            "treatment": doc_ready(u["story"] / "treatment.md"),
            # 存相对路径字符串而非 Path：--json 走 json.dumps，Path 不可序列化
            "acting": [str(p.relative_to(root)) for p in sorted(u["performance"].glob("acting*.md"))
                       if doc_ready(p)] if u["performance"].is_dir() else [],
            "prompts": [str(p.relative_to(root)) for p, mode in prompt_sources(root, cfg, u)
                        if doc_ready(p, min_lines=1) and (mode != "--table" or _has_storyboard_table(p))],
            "storyboard": boards,
            "unfinished_boards": unfinished,
            "originals": originals,
            "plates": [str(p.relative_to(root)) for p in list_files(sbd, IMAGE_EXTS)],
            "segments": len(segs),
            **({"version_issue": issue} if issue else {}),
            "segment_dir": segs[0].parent.relative_to(root).as_posix() if segs else "",
            "final": len(finals),
            "delivery": master.relative_to(root).as_posix() if master else "",
            "final_dir": finals[0].parent.relative_to(root).as_posix() if finals else "",
        })

    asset_dir = paths["assets"]
    shop = (cfg.get("profile") or pending) == "commerce"
    asset_files, audio_files = _creative_media(paths, form, shop)
    plate_dir = paths["plates"]
    plate_files = list_files(plate_dir)
    pub = publish_files(root, cfg)
    total = len(us) if us else 1
    stages = []

    # ---- 01-04 创作段 ----
    # 短视频形态默认不强制（单条不需要正式分场与角色圣经）；写了就算数。
    optional = form == "short"
    shared_docs = []
    for key, word in (("concept", "概念锚定"), ("characters", "角色圣经")):
        f = stage_docs(root, cfg, key)
        if f is None:
            stages.append(stage(key, 0, 1, "v2 布局无此段（上游在 onlyshot-drama）",
                                names, status="skip"))
        elif doc_ready(f):
            shared_docs.append(f)
            stages.append(stage(key, 1, 1, f"{f.relative_to(root)} 已就位", names))
        elif optional:
            stages.append(stage(key, 0, 1, f"短视频形态可选（{f.relative_to(root)}）",
                                names, status="skip"))
        else:
            stages.append(stage(key, 0, 1, f"待写 {f.relative_to(root)}", names))

    fw = stage_docs(root, cfg, "world")
    if fw is None:
        stages.append(stage("world", 0, 1, "v2 布局无此段（可选）", names, status="skip"))
    elif doc_ready(fw):
        shared_docs.append(fw)
        stages.append(stage("world", 1, 1, f"{fw.relative_to(root)} 已就位", names))
    else:
        # 世界观始终可选：现实题材可跳过，不阻塞下游
        stages.append(stage("world", 0, 1, "可选段（复杂世界规则才写）", names, status="skip"))

    tr_done = sum(1 for x in per if x["treatment"])
    if detect_layout(root, cfg) != "v3":
        stages.append(stage("treatment", 0, 1, "v2 布局无此段（上游在 onlyshot-drama）",
                            names, status="skip"))
    elif optional:
        stages.append(stage("treatment", tr_done, total,
                            "短视频形态可选（分场大纲）" if not tr_done
                            else f"{tr_done}/{total} 集有分场大纲", names,
                            status=None if tr_done else "skip"))
    else:
        stages.append(stage("treatment", tr_done, total,
                            f"{tr_done}/{total} 集有分场大纲" if us else "尚无集目录", names))

    # ---- 05 剧本融合（原剧本台）----
    script_done = sum(1 for x in per if x["script"])
    unit_word = {"drama": "集剧本", "short": "条脚本"}.get(form, "产物")
    stages.append(stage("script", script_done, total,
                        f"{script_done}/{total} {unit_word}就位"
                        if us else f"尚无 {SCRIPT_NAMES[form]}", names))

    # ---- 06 资产与场景板 ----
    audio = f" · 音频 {len(audio_files)} 件" if audio_files else ""
    if asset_files or plate_files:
        extra = f" · 场景板 {len(plate_files)} 件" if plate_files else ""
        stages.append(stage("assets", 1, 1,
                            f"素材 {len(asset_files)} 件{extra}{audio}", names))
    else:
        need = "商品原图或实拍视频" if shop else "画面素材"
        stages.append(stage("assets", 0, 1, f"{asset_dir.name}/ 尚缺{need}{audio}", names))

    # ---- 07 表演层（可选段）----
    act_done = sum(1 for x in per if x["acting"])
    # 提示语随形态：短视频没有独立表演层（并进脚本），不能沿用 v2 的措辞误导
    if (cfg.get("form") or "drama") == "short":
        act_note = "短视频形态无独立表演层（表演并入 03_脚本）"
    else:
        act_note = "v2 布局无此段（表演并进分镜提示词）"
    if detect_layout(root, cfg) != "v3" or optional:
        stages.append(stage("performance", act_done, total,
                            f"{act_done}/{total} 集有表演稿" if act_done else act_note,
                            names, status=None if act_done else "skip"))
    else:
        stages.append(stage("performance", act_done, total,
                            f"{act_done}/{total} 集有表演稿" if us else "尚无集目录",
                            names, status=None if act_done else "skip"))

    # ---- 08 分镜与提示词 ----
    sb_done = sum(1 for x in per if x["storyboard"])
    plate_done = sum(1 for x in per if x["plates"])
    pr_done = sum(1 for x in per if x["prompts"])
    sb_word = {"drama": "分镜 JSON", "short": "分镜表"}.get(form, "分镜")
    detail8 = (f"{sb_done}/{total} {sb_word} · {plate_done} 份定稿图"
               if us else "尚无分镜目录")
    if pr_done:
        detail8 += f" · {pr_done} 集提示词稿"
    stages.append(stage("storyboard", sb_done, total, detail8, names))

    # ---- 09 出片与台账 ----
    seg_total = sum(x["segments"] for x in per)
    vid_done = sum(1 for x in per if x["segments"] > 0)
    # 账本视图：有 _ledger.json 时按审核状态细分，而不是只数文件（2026-12-06）
    warnings = []
    if not legacy and paths["project"].name == PROJECT_FOLDERS[form]:
        known = PROJECT_RECORDS | {"desktop.ini", "Thumbs.db"}
        loose = sum(1 for p in root.iterdir() if p.is_file() and not p.name.startswith(".") and p.name not in known)
        if loose:
            warnings.append(f"作品根目录有 {loose} 个待归类文件，可用 studio.py files 盘点，不会自动移动。")
    warnings.extend(version_gaps)
    ledger_bits = ledger_overview(root, us, warnings)
    if form == "short" and not seg_total:
        # 单条形态常直接把逐镜片段放 成片/；出片台与发布台用同一判据，避免两处打架
        seg_total = sum(x["final"] for x in per)
        vid_done = 1 if seg_total else 0
    detail9 = (f"{seg_total} 段视频 · {vid_done}/{total} 有产出"
               if us else "尚无成片目录")
    if ledger_bits:
        detail9 += f" · {ledger_bits}"
    # 双轨审核进度（2026-12-06）：整片轨/逐段轨分别就绪才可交付
    dual_bits = dual_track_overview(us, per)
    if dual_bits:
        detail9 += f" · {dual_bits}"
    stages.append(stage("video", vid_done, total, detail9, names))

    # ---- 10 后期与发布 ----
    if form == "short":
        # 旧项目未设独立交付目录时继续统计整片轨。新项目须有独立主片。
        needs_master = "final" in paths and (
            paths["final"].is_dir() or (paths["project"] / STUDIO_NAME).is_file()
            or (root / SHORT_DIRS["publish"]).is_dir() or (root / SHORT_DIRS["keys"]).is_dir())
        has_final = any(x["delivery"] if needs_master else x["final"] for x in per)
        post_done = int(has_final and bool(pub))
        if post_done:
            detail = f"成片已出 · 发布包 {len(pub)} 件"
        elif has_final:
            detail = f"成片已出 · 待补 {paths['publish'].name}/ 封面文案、标签、评论引导"
        elif any(x["final"] for x in per):
            detail = f"整片候选待核对 · 通过后仅保留一份完整 MP4 在 {paths['final'].name}/"
        else:
            detail = "尚无成片，发布包未开始"
    else:
        post_done = sum(1 for x in per if x["final"] > 0)
        detail = (f"已出 {post_done}/{total} 集成片" if us else "尚无成片")
    business = None
    if cfg.get("profile") == "commerce" and not pending:
        if __package__:
            from . import commerce
        else:
            import commerce
        business = commerce.check(root, "release", quick=True)
        if not business.get("script_ready"):
            stages[4] = stage("script", 0, 1, business["message"], names)
        playable = bool(business.get("artifact") and business.get("artifact_sha256")
                        and not business.get("rejected") and business.get("film_status") != "rejected")
        if not playable:
            stages[8] = stage("video", 0, 1, "待核对带货成片和当前剪辑单", names)
            per[0].update(final=0, delivery="", final_dir="")
        else:
            count = business.get("shot_count", 0)
            stages[8] = stage("video", 1, 1, f"当前整片 · {count} 个审片时段", names)
            per[0].update(final=1, final_dir=Path(business["artifact"]).parent.as_posix(),
                          review_ranges=count)
        post_done = int(business["ok"])
        if post_done and needs_master:
            # 复核签名对应的交付实体，保留旧版双文件工程的兼容检查。
            delivery = per[0]["delivery"]
            if not delivery or commerce.trace.hash_file(root, delivery) != business["artifact_sha256"]:
                post_done = 0
                business["delivery_issue"] = "主片与发布包指纹不符" if delivery else "尚未归档核准主片"
                business["message"] += " · " + business["delivery_issue"]
        detail = "带货交付 · " + business["message"]
    stages.append(stage("post", post_done, total, detail, names))

    next_stage = pick_next(stage_list=stages)
    if business and not business.get("script_ready"):
        next_stage = stages[4]
    warnings.extend(impact_warnings(root, us, per, artifacts, shared_docs, asset_files + audio_files + plate_files))

    for key, (folder, count, _) in sources.items():
        index = {"script": 4, "board": 7, "novel": 0}[key]
        stages[index]["detail"] += f" · 已收 {folder}/ {count} 件"
    info = {
        "project": str(root),
        "form": form,
        "layout": detect_layout(root, cfg),
        "title": cfg["title"],
        "aspect": cfg.get("aspect", ""),
        "model": cfg.get("model", ""),
        "episodes": len(eps) if form == "drama" else 1,  # short/replica 都是单条
        "configured_episodes": cfg["episodes"],
        **({"target_seconds": cfg.get("target_seconds"), "delivery_required": needs_master}
           if form == "short" else {}),
        "publish_files": len(pub),
        **({"profile": "commerce", "commerce": business} if business else {}),
        "stages": stages,
        "next": next_stage,
        "warnings": warnings,
        "cost": cost_summary(root),
        "episodes_detail": per,
    }
    if pending:
        info["awaiting_materials"] = True
        if pending == "commerce":
            info["profile"] = "commerce"
    studio_guide.prepare(info, us, paths)
    if cfg.get("intake_scope") == "provided":
        info["guide"]["reason"] = "本次只用用户已给内容，目录中其他文件须先核对授权和使用范围。" + info["guide"]["reason"]
    if batch := project_archive.active(root):
        step = {"kind": "archived", "stage": "post", "title": "项目已原位封存",
                "target": paths["shots"].relative_to(root).as_posix(), "reason": "可继续审片。恢复制作前请核验清单，预览恢复操作。",
                "argv": studio_guide.command(root, "archive", "--restore", batch)}
        info.update(archive_id=batch, guide=step, next=None)
        for ep in per:
            ep["step"] = step
    return info


def pick_next(stage_list):
    """推荐下一段。

    单阶段模式的前提：用户可能跳着做。若某段仍 pending 但下游已经 done，
    说明下游是用户主动跳着做的，不该把焦点强行拉回最前面那段（那会诱导
    用户从 01 重跑）。所以取「第一个未完成且下游还没开工」的段；
    全部未完成时仍从 01 起。
    """
    pending = [i for i, s in enumerate(stage_list) if s["status"] in ("pending", "active")]
    if not pending:
        return None
    for i in pending:
        later_done = any(s["status"] == "done" for s in stage_list[i + 1:])
        if not later_done:
            return stage_list[i]
    return None


def stage(key, done, total, detail, names, status=None):
    if total <= 0:
        total = 1
    if status is None:
        if done >= total:
            status = "done"
        elif done > 0:
            status = "active"
        else:
            status = "pending"
    return {"key": key, "name": names[key],
            "done": done, "total": total, "status": status, "detail": detail}


def ledger_overview(root: Path, us, warnings=None):
    """账本摘要（2026-12-06）：把 _ledger.json 的审核状态压成一行给 09 段用。

    返回 '已通过 3 · 待审 1' 这类片段；无账本或读不出时返回空串，不影响原有扫盘。
    只读，不改任何文件；与 ledger_check.py 同源口径。
    """
    if __package__:
        from .ledger_check import GATE_VALUES, structure_error
    else:
        from ledger_check import GATE_VALUES, structure_error

    totals = {"approved": 0, "pending": 0, "revise": 0,
              "abandoned": 0, "adopted": 0, "shots": 0}
    found = False
    for u in us:
        if u.get("sbd") and versions.exists(u["sbd"]):
            continue
        for d in dict.fromkeys((u.get("sbd"), u.get("dir"))):
            if not d:
                continue
            lp = Path(d) / "_ledger.json"
            if not lp.is_file():
                continue
            try:
                data = strict_json(lp.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict) and data.get("kind") not in (None, "episode_ledger"):
                    continue
                if structure_error(data) or data.get("kind") != "episode_ledger":
                    raise ValueError("分集账本结构异常")
            except (ValueError, OSError, RecursionError):
                if warnings is not None:
                    warnings.append(f"{lp.relative_to(root).as_posix()} 无法读取或结构异常，未计入审核进度。")
                continue
            found = True
            for ep in data.get("episodes") or []:
                for sh in ep.get("shots") or []:
                    totals["shots"] += 1
                    gate = sh.get("gate") if isinstance(sh.get("gate"), dict) else {}
                    dec = gate.get("decision")
                    if dec == "approved":
                        ref = sh.get("adopted") if isinstance(sh.get("adopted"), dict) else {}
                        path = ref.get("path")
                        matching = [v for v in (sh.get("versions") or []) if isinstance(v, dict)
                                    and v.get("path") == path and v.get("version") == ref.get("version")]
                        if not isinstance(path, str) or not path or len(matching) != 1 or matching[0].get("visual_review") != "approve":
                            dec = "pending"
                        else:
                            fp = Path(d) / path if path.startswith("视频段/") else root / path
                            digest = matching[0].get("sha256", ref.get("sha256"))
                            if (not fp.is_file() or not fp.resolve().is_relative_to(root.resolve())
                                    or not digest or versions.trace.sha256_file(fp) != digest):
                                dec = "pending"
                    if dec in GATE_VALUES:
                        totals[dec] += 1
                    if dec == "approved" and sh.get("adopted"):
                        totals["adopted"] += 1
            break
    if not found:
        return ""
    parts = []
    if totals["approved"]:
        parts.append(f"已通过 {totals['approved']}")
    if totals["pending"]:
        parts.append(f"待审 {totals['pending']}")
    if totals["revise"]:
        parts.append(f"待改 {totals['revise']}")
    if totals["abandoned"]:
        parts.append(f"已弃 {totals['abandoned']}")
    if totals["adopted"]:
        parts.append(f"已采用 {totals['adopted']}")
    return " · ".join(parts)


def dual_track_overview(us, episodes=None):
    """双轨审核就绪度（2026-12-06）：按**单位**（每集/本片）独立判，不跨集相加。

    跨集相加会把两集状态串味——第 1 集成片 + 第 2 集只有视频段，加总后
    显示「双轨就绪」，实际第 2 集缺片。所以这里逐单位判，全齐才算就绪。

    返回 '双轨就绪' / '双轨 N/M 齐 · 第X集缺成片…' / ''（无分镜目录）。
    只读，不写文件；页面生成归 dual_review.py。
    """
    def mp4s(d):
        if not d or not Path(d).is_dir():
            return 0
        return len([p for p in Path(d).glob("*")
                    if p.is_file() and p.suffix.lower() in VIDEO_EXTS])

    seen = False
    ready, gaps = 0, []
    for index, u in enumerate(us):
        dirs = [Path(d) for d in (u.get("sbd"), u.get("dir")) if d and Path(d).is_dir()]
        if not dirs:
            continue
        seen = True
        whole_n = episodes[index]["final"] if episodes else sum(mp4s(d / "成片") for d in dirs)
        seg_n = episodes[index]["segments"] if episodes else sum(mp4s(d / "视频段") for d in dirs)
        label = u.get("label") or "本片"
        if whole_n and seg_n:
            ready += 1
        elif seg_n:
            gaps.append(f"{label}缺成片")
        elif whole_n:
            gaps.append(f"{label}缺片段")
        else:
            gaps.append(f"{label}皆缺")
    if not seen:
        return ""
    if not gaps:
        return "双轨就绪"
    more = f" 等 {len(gaps)} 集" if len(gaps) > 3 else ""
    return f"双轨 {ready}/{len(us)} 齐 · " + "、".join(gaps[:3]) + more


def impact_warnings(root, units, episodes, artifacts, shared_docs, assets):
    """仅在同集比较扫描到的真实上下游产物。文件时间只能提示复核，不能认定必须重做。"""
    out = []
    common = _times(shared_docs)
    asset_time = max(_times(assets), default=0)
    for unit, ep, (segs, finals) in zip(units, episodes, artifacts, strict=True):
        concept = common + (_times([unit["story"] / "treatment.md"]) if ep["treatment"] else [])
        script = _times([unit["script"]]) if ep["script"] else []
        boards = _times(root / p for p in ep["storyboard"] + ep["unfinished_boards"] + ep["plates"]
                        if root / p != unit["script"])
        prompts = _times(root / p for p in ep["prompts"])
        segment = _times(segs)
        final = _times(finals)

        def compare(start, end, before, after, label=ep["label"]):
            if start and end and start > end:
                out.append(f"{label} · {before}最新改动 {fmt_time(start)} 晚于{after} "
                           f"{fmt_time(end)}，请核对{after}是否需要更新。")

        compare(max(concept, default=0), max(script, default=0), "上游创作段", "剧本")
        compare(max(script, default=0), min(boards, default=0), "稿件", "分镜")
        compare(max(boards + prompts, default=0), min(segment, default=0), "分镜", "视频段")
        compare(max(segment, default=0), max(final, default=0), "视频段", "成片")
        compare(asset_time, max(final, default=0), "共用资产", "成片")
    return out


def cost_summary(root: Path):
    """读 _tasks.jsonl 的成本汇总。无台账返回 None（老项目兼容）。

    台账不是门禁，是账本：只读、只汇总，不写盘、不判失败。
    """
    if __package__:
        from .task_ledger import load_state, summarize
    else:
        from task_ledger import load_state, summarize
    state, bad = load_state(root)
    return summarize(state, bad) if state or bad else None


def print_guide(info):
    step = info["guide"]
    scope = f"第{step['episode']}集 · " if "episode" in step else ""
    print(f"下一步  {scope}{step['title']}")
    print(f"  {step['reason']}")
    print(f"  位置  {step['target']}")
    shell = "PowerShell" if os.name == "nt" else "终端"
    print(f"  {shell}  {studio_guide.display(step['argv'])}")


def print_status_replica(info):
    """复刻形态状态输出：七步流程，不套十段路由。

    与十段的区别：复刻没有「创作」段（源片已定），七步全是执行与审核，
    且第 4/7 步（两次接缝）与第 5 步（双轨审核）是硬要求，缺一不可。
    """
    print(f"视频复刻 · {info['title']}")
    print(f"项目：{info['project']}")
    src = info.get("source") or "（未记录源片）"
    print(f"形态 视频复刻 · 源片 {src} · {info['segments']} 段 · "
          f"状态 {info['status'] or '未记录'}\n")
    print_guide(info)
    print(f"\n{'步':<4}{'环节':<14}{'进度':<8}说明")
    marks = {True: "完成", False: "待做"}
    for i, s in enumerate(info["steps"], 1):
        print(f"{i:<4}{s['name']:<14}{marks[s['done']]:<8}{s['detail']}")
    print()
    nxt = info.get("next")
    if nxt:
        print(f"当前焦点：{nxt['name']}（{nxt['detail']}）")
        if nxt["key"] in ("assemble1", "dualtrack", "assemble2"):
            print("  注意：第 4/7 步（两次接缝）与第 5 步（双轨审核）是硬要求，不能省略。")
    else:
        print("七步全部完成。")
    print("执行器：切镜 shot-cut-calibrator · 一采/二采 viggle-first-pass-automation · "
          "提示词 viggle-remake-prompt（均在本仓之外）")


def print_status(info):
    # 复刻形态：七步视图，不与十段路由混排（2026-12-06）
    if info.get("form") == "replica":
        print_status_replica(info)
        return
    form_label = {"drama": "短剧", "short": "短视频"}.get(info["form"], info["form"])
    print(f"{'短剧' if info['form'] == 'drama' else '短视频'}工作室 · 《{info['title']}》")
    print(f"项目：{info['project']}")
    scope = f"{info['episodes']} 集" if info["form"] == "drama" else "单条"
    if info["form"] == "short":
        layout_note = "短视频独立目录" if is_short_layout(Path(info["project"])) else "旧七目录（可迁）"
    else:
        layout_note = "七目录" if info.get("layout") == "v3" else "旧多集布局"
    print(f"形态 {form_label} · 画幅 {info['aspect']} · 模型 {info['model']} · "
          f"{scope} · 布局 {layout_note}\n")
    print_guide(info)
    print(f"\n{'段':<4}{'阶段':<16}{'进度':<10}{'状态':<8}说明")
    label = {"done": "完成", "active": "进行中", "pending": "待开始", "skip": "可跳过"}
    for i, s in enumerate(info["stages"], 1):
        prog = f"{s['done']}/{s['total']}"
        print(f"{i:<4}{s['name']:<16}{prog:<10}{label[s['status']]:<8}{s['detail']}")
    if info.get("layout") == "v3":
        print("入口：全流程从 01 起；手上已有资料就从能支持的那段进，不必补前序。")
    c = info.get("cost")
    if c:
        if __package__:
            from .task_ledger import budget_warning, format_cost
        else:
            from task_ledger import budget_warning, format_cost
        line = "成本：" + format_cost(c)
        if c["pending"]:
            line += f" · 待回执 {c['pending']} 镜"
        print("\n" + line)
        if warning := budget_warning(c):
            print("  " + warning)
        if c["bad_lines"]:
            print(f"  警告：{c['bad_lines']} 条异常记录未计入，请核对台账")
    if info["warnings"]:
        print("\n改稿提示：")
        for w in info["warnings"]:
            print(f"  - {w}")
    # 审查记录软提示：不阻断，只提醒有产物但没审查记录
    reviews = project_path(root_of(info), "_reviews")
    if root_of(info).is_dir() and any(s["status"] == "done" for s in info["stages"]):
        if not reviews.is_dir() or not any(reviews.glob("*.md")):
            print("\n审查：本集尚无审查记录（按 references/review-rubric.md 逐范围勾，"
                  f"写进 {reviews.relative_to(root_of(info)).as_posix()}/）")
    # 原著索引软提示：有索引但未覆盖全部章节
    novel = load_novel_index(root_of(info))
    if novel and novel.get("unread"):
        nums = "、".join(str(x) for x in novel["unread"][:8])
        print(f"\n原著：已分析 {novel.get('read_range','')}，"
              f"尚有 {len(novel['unread'])} 章未分析（{nums}）——分批用 "
              f"novel_index.py index --chapters 补")


def root_of(info):
    return Path(info["project"])


def load_novel_index(root: Path):
    """读 _novel/index.json；无则 None。只读，不建。"""
    p = project_path(root, "_novel") / "index.json"
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return None


def run_check(root: Path, jobs=4, cfg=None, incremental=False, media_reports=(), require_review=False, episode=None):
    root = root.resolve()
    media_reports = tuple(dict.fromkeys(media_reports))
    cfg = load_config(root) if cfg is None else cfg
    form = cfg.get("form") or "drama"
    paths = layout_paths(root, cfg)
    us = units(root, cfg)
    if form == "short" and is_short_layout(root):
        short_master(root)  # 空目录是制作中，多版本混放则不能通过检查。
    checks = []
    if episode is not None:
        if form != "drama" or require_review:
            raise ConfigError("仅短剧制作检查可按集定位，定稿联合验收覆盖整个作品。")
        us = [u for u in us if u["num"] == episode]
        if not us:
            raise ConfigError(f"未找到第{episode}集，请先用 status 核对集目录。")
    py = sys.executable
    seen_boards = set()

    for u in us:
        # 剧本路径给 validate_storyboard 做 C11 场景覆盖对账（同集剧本同目录）
        script_for_c11 = u["script"] if u["script"].is_file() else None
        for sb in storyboard_jsons(u["sbd"]):
            seen_boards.add(sb)
            cmd = [py, str(HERE / "validate_storyboard.py"), str(sb), "--no-log", "--json"]
            if script_for_c11:
                cmd += ["--script", str(script_for_c11)]
            checks.append((f"validate_storyboard {sb.relative_to(root)}", cmd))
        for pr, mode in prompt_sources(root, cfg, u):
            checks.append((f"lint_prompt {pr.relative_to(root)}",
                           [py, str(HERE / "lint_prompt.py"), mode, str(pr),
                            "--line", "general", "--json"]))
    if form == "short":
        for sb in short_storyboard_root(root, cfg):
            if sb.suffix.lower() == ".json" and sb not in seen_boards:
                checks.append((f"validate_storyboard {sb.relative_to(root)}",
                               [py, str(HERE / "validate_storyboard.py"), str(sb),
                                "--no-log", "--json"]))

    if paths["assets"].is_dir():
        checks.append(("check_refs 素材与 @引用",
                       [py, str(HERE / "check_refs.py"), str(root), "--json"]))

    # 剧本段门禁：结构、占位、@清单、台词时长预算
    if form == "drama":
        if not us:
            checks.append(("check_script 未找到任何集目录", None))
        for u in us:
            f = u["script"]
            if f.is_file():
                checks.append((f"check_script {f.relative_to(root)}",
                               [py, str(HERE / "check_script.py"), str(f), "--json"]))
            else:
                checks.append((f"check_script {f.relative_to(root)}（缺 {SCRIPT_NAMES['drama']}）",
                               None))

    for u in us:
        for d in (u["sbd"], u["sbd"] / "视频段"):
            if (d / "_manifest.json").is_file():
                checks.append((f"manifest verify {d.relative_to(root)}",
                               [py, str(HERE / "manifest.py"), "verify", str(d), "--json"]))

    plate = cfg.get("scene_plate")
    if plate:
        p = root / plate
        if p.is_file():
            checks.append(("check_scene_plates 场景板",
                           [py, str(HERE / "check_scene_plates.py"), str(p)]))
        else:
            checks.append(("check_scene_plates 场景板（配置文件缺失）", None))

    # 短视频特有门禁：口播字数必须落在目标时长的可听区间
    if form == "short":
        target = cfg.get("target_seconds")
        script = us[0]["script"] if us else root / SCRIPT_NAMES["short"]
        if script.is_file():
            cmd = [py, str(HERE / "short_plan.py"), "--script", str(script), "--json"]
            if target is not None:
                cmd += ["--target", str(target)]
            checks.append(("short_plan 口播时长预算", cmd))
        else:
            checks.append(("short_plan 口播时长预算（缺 脚本.md）", None))

    continuity = project_path(root, "_continuity.json")
    if continuity.exists() or continuity.is_symlink():
        checks.append(("continuity 跨镜连续性",
                       [py, str(HERE / "continuity.py"), "check", str(root), "--json"]))

    if require_review:
        # 逐镜验收包含生成输入与回执核对，不能并行再读另一版本的任务台账。
        review_index = len(checks)
        ledgers = (project_path(root, "_tasks.jsonl"), project_path(root, "_review_ledger.jsonl"))
        ledgers += tuple(p for u in us for p in (
            u["sbd"] / versions.NAME, u["sbd"] / "sb.json", u["script"]) if p is not None)
        before_review = tuple(map(file_revision, ledgers))
        checks.append(("review_ledger 逐镜视觉验收",
                       [py, str(HERE / "review_ledger.py"), "gate", str(root), "--json"]))
    elif project_path(root, "_tasks.jsonl").is_file():
        checks.append(("generation_trace 生成输入与回执",
                       [py, str(HERE / "generation_trace.py"), "verify", str(root), "--json"]))

    for report_id in media_reports:
        checks.append((f"media_qc 实片报告 {report_id[:12]}",
                       [py, str(HERE / "media_qc.py"), "verify", str(root),
                        "--report-id", report_id, "--require-current", "--json"]))

    # 派生索引过期检测：_impact.json 存在但比相关产物旧 → 告警（不进失败集）
    impact_file = project_path(root, "_impact.json")
    stale_impact = None
    if impact_file.is_file():
        impact_mtime = impact_file.stat().st_mtime
        newest_src = 0.0
        for u in us:
            for p in u["sbd"].glob("*"):
                if p.is_file() and p.suffix.lower() in (SB_EXTS | IMAGE_EXTS):
                    newest_src = max(newest_src, p.stat().st_mtime)
        if newest_src > impact_mtime:
            stale_impact = ("_impact.json 已过期（分镜有更新）——"
                            f"重跑 python scripts/impact_graph.py build {root}")

    if cfg.get("profile") == "commerce":
        # 报价和权利随时间失效。此项不进入增量缓存。
        checks.append(("commerce 带货阶段核验",
                       [py, str(HERE / "commerce.py"), "check", str(root), "--stage", "auto", "--json"]))
    if incremental:
        if __package__:
            from . import check_cache
        else:
            import check_cache
        results, stats = check_cache.execute(root, checks, jobs, _execute_checks)
    else:
        results = _execute_checks(root, checks, jobs)

    # 视觉子进程可能早于其他检查结束。汇总时不能继续返回已被撤回的通过回执。
    if require_review and results[review_index]["ok"] and before_review != tuple(map(file_revision, ledgers)):
        msg = "联合检查期间任务或审片账本发生变化，请重新验收"
        failed = _failed(checks[review_index][0], 1, msg)
        failed["findings"].append({"level": "FAIL", "rule": "R04", "msg": msg, "file": "", "line": 0,
                                   "fix": "待任务和审片登记完成后重新检查"})
        results[review_index] = failed
    if not require_review and cfg.get("profile") != "commerce":
        for u in us:
            if versions.exists(u["sbd"]):
                try:
                    gaps = versions.inspect(u["sbd"])["gaps"]
                except (OSError, ValueError, RecursionError) as exc:
                    gaps = [str(exc)]
                if gaps:
                    name = f"versions 送审版核验 {u['label']}"
                    checks.append((name, None))
                    failure = _failed(name, 1, "；".join(gaps))
                    failure["findings"].append({"level": "FAIL", "rule": "R05", "msg": "；".join(gaps),
                                                "file": versions.NAME, "line": 0, "fix": "请核对送审文件与改稿内容"})
                    results.append(failure)
    passed = sum(1 for r in results if r["ok"])
    plan = studio_guide.repair_plan(root, checks, results, paths, us, require_review, media_reports)
    if episode is not None:
        plan["argv"] += ["--episode", str(episode)]
    return {"project": str(root), "results": results, "repair": plan,
            **({"episode": episode, "scope": "episode_with_project_checks"} if episode is not None else {}),
            "ok": bool(results) and passed == len(results),
            "summary": {"total": len(results), "passed": passed,
                        "failed": len(results) - passed},
            "warnings": [stale_impact] if stale_impact else [],
            **({"cache": stats} if incremental else {})}


BATCH_CHECKS = {"validate_storyboard.py", "check_script.py", "lint_prompt.py"}
MAX_BATCH = 32


def _execute_checks(root, checks, jobs):
    """短任务复用进程，其余维持独立执行。按原计划下标还原报告顺序。"""
    if jobs == 1 or len(checks) < 2:
        return [_run_child(root, check) for check in checks]
    grouped, batches = [], []
    for i, (_, cmd) in enumerate(checks):
        if cmd and Path(cmd[1]).name in BATCH_CHECKS:
            grouped.append(i)
        else:
            batches.append([i])
    if grouped:
        # 预留一个槽位给全项目引用检查。小项目无需额外启动批处理进程。
        lanes = max(1, jobs - int(bool(batches)))
        size = min(MAX_BATCH, (len(grouped) + lanes - 1) // lanes)
        batches.extend(grouped[i:i + size] for i in range(0, len(grouped), size))

    def run(indices):
        if len(indices) == 1:
            return [_run_child(root, checks[indices[0]])]
        return _run_batch(root, [checks[i] for i in indices])

    results = [None] * len(checks)
    with ThreadPoolExecutor(max_workers=min(jobs, len(batches))) as pool:
        for indices, rows in zip(batches, pool.map(run, batches)):
            for i, row in zip(indices, rows, strict=True):
                results[i] = row
    return results


def _run_batch(root, checks):
    """每个物理行一条回执。进程中断保留已完成项，剩余项退回独立只读检查。"""
    requests = [(Path(cmd[1]).name, cmd[2:]) for _, cmd in checks]
    timed_out = False
    try:
        # 批处理只使用标准库，跳过当前环境的第三方 site 初始化。
        child = subprocess.run([sys.executable, "-S", str(HERE / "check_worker.py"), "--stdin"],
                               cwd=str(root), input=json.dumps(requests).encode("ascii"),
                               capture_output=True, timeout=180)
        output = child.stdout
    except subprocess.TimeoutExpired as exc:
        output = exc.stdout or b""
        timed_out = True
    except OSError:
        output = b""

    results = []
    for (name, cmd), line in zip(checks, output.splitlines()):
        try:
            code, stdout, stderr = json.loads(line)
            if type(code) is not int or not isinstance(stdout, str) or not isinstance(stderr, str):
                break
        except (ValueError, TypeError):
            break
        results.append(_child_result(name, cmd, code, stdout, stderr))
    if timed_out and len(results) < len(checks):
        results.append(_failed(checks[len(results)][0], 124, "批次超时（180s）"))
    results.extend(_run_child(root, check) for check in checks[len(results):])
    return results


def _failed(name, code, message):
    return {"name": name, "ok": False, "exit": code, "findings": [], "output": message}


def _run_child(root, check):
    name, cmd = check
    if cmd is None:
        return _failed(name, 2, "缺少必需文件")
    try:
        # 只对已核对的标准库脚本关闭 site，其他工具仍保留其环境依赖。
        if len(cmd) > 1 and Path(cmd[1]).name in BATCH_CHECKS | {
                "check_refs.py", "short_plan.py", "manifest.py", "continuity.py"}:
            cmd = [cmd[0], "-S", *cmd[1:]]
        cp = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=180)
    except subprocess.TimeoutExpired:
        return _failed(name, 124, "超时（180s）")
    except OSError as exc:
        return _failed(name, 2, str(exc))

    return _child_result(name, cmd, cp.returncode, cp.stdout or "", cp.stderr or "")


def _child_result(name, cmd, code, stdout, stderr):
    output = (stdout + stderr).strip()[-1200:]
    findings = []
    if "--json" in cmd and code in (0, 1):
        try:
            data = strict_json(stdout)
        except (ValueError, RecursionError):
            data = None
        if (not isinstance(data, dict) or not isinstance(data.get("findings"), list)
                or any(not isinstance(f, dict) for f in data["findings"])
                or (code == 0 and any(f.get("level") == "FAIL" for f in data["findings"]))
                or data.get("ok") is not (code == 0)):
            return _failed(name, 4, f"子检查返回的 JSON 无效或与退出码不一致：{output}")
        findings = data["findings"]
    return {"name": name, "ok": code == 0, "exit": code,
            "findings": findings, "output": output}


def print_check(res, brief=False):
    if "cache" in res:
        stats = res["cache"]
        print(f"增量检查：命中 {stats['hits']} 项，未命中 {stats['misses']} 项，跳过缓存 {stats['bypassed']} 项")
    if not res["results"]:
        print("没有可机检的产物（先到分镜台产出分镜 JSON，或先备素材）。")
        return
    summary = res["summary"]
    plan = res["repair"]
    title = "定稿联合检查" if plan["require_review"] else "制作检查"
    if "episode" in res:
        title = f"第{res['episode']}集制作检查（含项目共用检查）"
    print(f"{title}  {summary['passed']}/{summary['total']} 项通过 · "
          f"{summary['failed']} 项失败 · {plan['warning_count']} 条提醒")
    for i, item in enumerate(plan["items"]):
        if i and not brief:
            break
        mark = ("先修" if i == 0 else "待修") if item["level"] == "FAIL" else "提醒"
        print(f"  {mark}  {item['title']} {'、'.join(item['rules'])} · {studio_guide.location(item)}")
        if item["level"] == "FAIL":
            print("        " + item["fix"])
            if brief:
                findings = res["results"][item["index"]]["findings"]
                msg = next((f.get("msg") for f in findings if f.get("level") == "FAIL"), "")
                if msg:
                    print(f"        详情  {str(msg)[:180]}")
    if not res["ok"]:
        print("  复查  " + studio_guide.display(plan["argv"]))
    if brief:
        for w in res.get("warnings") or []:
            print(f"警告：{w}")
        return
    for i, r in enumerate(res["results"], 1):
        mark = "PASS" if r["ok"] else "FAIL"
        print(f"[{i}/{len(res['results'])}] {mark}  {r['name']}（exit {r['exit']}）")
        if r["findings"]:
            for f in r["findings"]:
                where = f"第{f['line']}行 " if f.get("line") else ""
                fix = f" → {f['fix']}" if f.get("fix") else ""
                print(f"    [{f.get('level')} {f.get('rule')}] {where}{f.get('msg')}{fix}")
        elif not r["ok"] and r["output"]:
            for ln in r["output"].splitlines()[-12:]:
                print(f"    {ln}")
    print(f"\n汇总：{'本次检查通过' if res['ok'] else '存在失败项，按上面输出修到 PASS'}（{len(res['results'])} 项）")
    for w in res.get("warnings") or []:
        print(f"警告：{w}")


def cmd_board(args):
    root = Path(args.root).resolve()
    if not root.is_dir():
        return usage_error(args, f"项目目录不存在：{root}")
    out = Path(args.out).absolute() if args.out else project_path(root, ".studio") / "board.html"
    if out.suffix.lower() not in (".html", ".htm") or out.is_symlink() or out.is_dir():
        return usage_error(args, "请使用独立的 .html 或 .htm 文件作为看板输出路径。")
    if out.is_file() and out.stat().st_size:
        with out.open("rb") as stream:
            head = stream.read(16384)
        if not studio_board.is_board(head):
            return usage_error(args, f"保留已有文件，请用 --out 指定其他看板路径：{out}")
    info = collect(root)
    if info.get("awaiting_materials"):
        return usage_error(args, "正在等待素材投放，请用 status 查看提示，正式建档后再生成看板。")
    require_review = getattr(args, "require_review", False)
    if info["form"] == "replica" and require_review:
        return usage_error(args, "复刻须由外部技能完成双轨审核，请使用普通看板查看进度。")
    report = None
    if info["form"] != "replica" and (getattr(args, "check", False) or require_review):
        report = run_check(root, require_review=require_review)
        info["inspection"] = {k: report[k] for k in ("ok", "summary", "repair", "warnings")}
    page = render_board(info)
    out.parent.mkdir(parents=True, exist_ok=True)
    with atomic_writer(out) as tmp:
        tmp.write(page)
    print(f"看板已生成：{out}")
    if report:
        print_check(report, brief=True)
        return 0 if report["ok"] else 1
    if info["form"] == "replica":
        print("七步产物快照，切片确认和双轨审核由外部技能与用户完成。")
    else:
        print("本次未机检。需要检查结果时在 board 命令后加 --check。")
    return 0


def render_board(info):
    return studio_board.render_board(info)


BRIEF_TEMPLATE = """# 项目 Brief

一句话需求：
受众：
目标平台：
目标时长：
内容类型：
视觉方向：
预算或生成次数限制：
不能出现的内容：
"""

STATUS_TEMPLATE = """# 项目状态（由路由维护）

项目名称：{title}
运行模式：待判断
目标阶段：待判断
当前状态：未开始
用户指定的权威输入：无
已确认文件：无
最近一次产出：无
可能过期的下游：无
最近一次人工确认：无
修订记录：无

## 规则

- 一次只执行一个阶段。
- 允许从任意阶段开始，也允许主动切回上游修订。
- 未经用户明确要求和确认，不改掉其他阶段已确定内容；切换和修订必须记录版本及影响范围。
- 模板不包含任何示例故事、角色、剧本或资产。
"""

ROUTING_TEMPLATE = """# 当前路由（由路由维护）

运行模式：待判断
当前阶段：待判断
当前状态：未开始
当前唯一输出：待判断
本阶段允许读取：待判断
本阶段方法来源：待判断
建议下一步：待判断

## 可选入口

- 从零开始：01 概念锚定
- 已有故事：02 角色 / 04 分场 / 05 剧本融合
- 已有最终剧本：06 资产与场景板
- 已有场景与角色：07 表演层
- 已有镜头目标与资产参考：08 分镜与提示词

## 路由原则

- 一次只执行一个阶段。
- 用户可明确切换到任意阶段，不强迫补齐无关前序。
- 未经用户明确要求和确认，不改掉其他阶段已确定内容；用户可主动回退和修订。
- 修订上游后，只把真正受影响的下游标记为可能过期。
"""


# 云端 Key 文件（2026-12-06）：与复刻形态 08_云端AI key/ 下的四个空文件同名
CLOUD_KEY_DIR = "11_云端AI key"
CLOUD_KEY_FILES = (
    "api_key_RH 国内站.txt",
    "api_key_RH 国外站 .txt",
    "api_key_chenyu.txt",
    "api_key_zzai.txt",
)


EPISODE_STAGES = ("story", "script", "performance", "shots", "prompts")
SHOT_DIRS = ("视频段", "成片", "审核", "审核/审核记录", "历史版本", "历史版本/片段", "历史版本/整片",
              "废弃", "首帧", "音频", "音频/BGM")


def project_directories(form, episodes=1):
    """两个建档入口与带货变体共用目录表。短剧场景板全剧共享，分镜按集存放。"""
    if form == "short":
        yield from SHORT_TOP_DIRS
        yield LAYOUT_SHORT["project"] + "/history"
        yield LAYOUT_SHORT["prompts"]
        for sub in SHOT_DIRS:
            yield LAYOUT_SHORT["shots"] + "/" + sub
        return
    yield from DRAMA_TOP_DIRS
    yield LAYOUT_V3["project"] + "/history"
    for ep in range(1, episodes + 1):
        for key in EPISODE_STAGES:
            yield f"{LAYOUT_V3[key]}/第{ep}集"
        for sub in SHOT_DIRS:
            yield f"{LAYOUT_V3['shots']}/第{ep}集/{sub}"


def pending_intake(root, form):
    layout = LAYOUT_SHORT if form == "short" else LAYOUT_V3
    return studio_intake.pending_kind(root, form, layout)


def intake_plan(root, form, profile, episodes, *, create=False):
    """准备与正式建档使用同一张目录表。先核对全树，目录齐全后才给投放指引。"""
    layout = LAYOUT_SHORT if form == "short" else LAYOUT_V3
    kind = profile or form
    studio_intake.check_root(root, (LAYOUT_SHORT, LAYOUT_V3))
    if form == "drama":
        episodes = studio_intake.episode_count(root, layout, episodes)
        if not 1 <= episodes <= 1000:
            raise ValueError("请核对集数，单次准备支持 1 至 1000 集")
    else:
        episodes = 1
    directories = [*project_directories(form, episodes),
                   *studio_intake.extra_directories(kind, layout, episodes)]
    guide, missing = studio_intake.inspect(root, kind, layout, directories)
    created = len(missing)
    if missing and create:
        for rel in directories:
            if rel in missing:
                (root / rel).mkdir(parents=True, exist_ok=True)
        guide, missing = studio_intake.inspect(root, kind, layout, directories)
    if missing:
        raise ValueError("投放目录尚未齐全，请先运行 prepare 核对并补齐目录")
    return {"ok": True, "root": str(root), "form": form, "profile": profile,
            "episodes": episodes, "directories": directories, "created": created, "guide": guide}


def check_intake(plan, scope, target):
    """只确认当次看到的路径、版本和用途。重复内容由 files 共用的 SHA-256 盘点识别。"""
    root = Path(plan["root"])
    form = plan["form"]
    layout = LAYOUT_SHORT if form == "short" else LAYOUT_V3
    audit = project_files.inspect(root, form, layout)
    plan["audit"] = {key: audit[key] for key in ("duplicates", "conflicts", "misplaced", "review")}
    issues = list(audit["conflicts"])
    issues.extend("内容相同，请只保留一处投放：" + "、".join(group["paths"])
                  for group in audit["duplicates"])
    issues.extend(f"{item['path']}：{item['reason']}" + (f" → {item['target']}" if item["target"] else "")
                  for item in audit["misplaced"])
    files = [rel for item in plan["guide"] for rel in item["files"]]
    if scope == "none" and files:
        issues.append("投放区已有文件。如需使用请回复“已放好”，如只用对话内容请回复“只用已给内容”。")
    plan["issues"] = issues
    if scope:
        versions = [(name, file_revision(root / name)) for name in files]
        data = [str(root), root.stat().st_ino, form, plan["profile"], plan["episodes"],
                target if form == "short" else None, scope, versions]
        plan["intake_id"] = hashlib.sha256(json.dumps(data).encode()).hexdigest()


def intake_receipt(plan, scope):
    total = sum(row["count"] for row in plan["guide"])
    intent = {"none": "暂无素材", "provided": "只用已给内容，目录中原件不自动采用",
              "ready": "已放好，按约定用途核对原件"}[scope]
    summary = f"收件 {total} 份。{intent}。"
    lines = ["", "## 建档收件清单", "", summary,
             "收件不代表已授权、已定稿或已审片。待核对使用范围、授权与版本。原稿原位保留，工作稿只记录改编结果或引用。"]
    for row in plan["guide"]:
        if row["count"]:
            lines += ["", f"### {row['relative']}（{row['count']} 份）", ""]
            # Markdown 缩进代码块避免文件名中的链接和 HTML 被解释。
            lines.extend("    " + json.dumps(rel, ensure_ascii=False)[1:-1] for rel in row["files"])
    for item in plan["audit"]["review"]:
        lines.append("\n待核对用途：" + item["reason"])
    return summary, "\n".join(lines) + "\n"


def cmd_prepare(args):
    root = Path(os.path.abspath(args.root))
    if not str(args.root).strip() or (args.form == "short" and args.episodes is not None) or (
            args.form == "drama" and (args.profile or args.target is not None)):
        raise ValueError("请指定独立作品目录。短视频可指定时长和带货模式，短剧可指定总集数")
    if args.target is not None and not 0 < args.target <= 60:
        raise ValueError("短视频目标时长须在 (0,60] 秒内")
    # 回应只能核对已经准备好的目录，避免把另一处空路径误当成确认。
    report = intake_plan(root, args.form, args.profile, args.episodes, create=not args.materials)
    kind = args.profile or args.form
    report["target_seconds"] = args.target
    check_intake(report, args.materials, args.target)
    report["next_step"] = "await_materials"
    if report["issues"]:
        report["next_step"] = "resolve_materials"
        message = "请先核对以下问题，已保留原件。处理后重新回复“已放好”。"
    elif not args.materials:
        message = "只放手头已有的资料，每份放一次。放好后回复“已放好”，也可回复“暂无素材”或“只用已给内容”。"
    elif args.materials == "ready" and not any(row["count"] for row in report["guide"]):
        message = "投放区还没有可用文件，请核对路径或说明暂无素材。"
    elif args.form == "drama" and args.episodes is None:
        report["next_step"] = "confirm_episodes"
        message = "请确认短剧总集数，按确认数量补齐目录后建档。"
    elif args.form == "short" and args.target is None:
        report["next_step"] = "confirm_target"
        message = "请确认单条目标时长（不超过 60 秒）。"
    else:
        report["next_step"] = "verify_materials"
        message = "核对实际资料与本次使用范围后再建档。"
        argv = studio_guide.command(root, "init", "--from-prepared", "--form", args.form,
                                    "--materials", args.materials, "--intake-id", report["intake_id"])
        if args.form == "short":
            argv += ["--target", str(args.target)]
        else:
            argv += ["--episodes", str(args.episodes)]
        if args.profile:
            argv += ["--profile", args.profile]
        report["init"] = argv
    if args.form == "drama" and args.episodes is None and not args.materials:
        message = f"已备至第{report['episodes']}集，总集数确定后可继续补齐。" + message
    report["message"] = message
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"{studio_intake.NAMES[kind]}目录已核对，共 {len(report['directories'])} 个文件夹，新增 {report['created']} 个。")
        print(root)
        for item in report["guide"]:
            print(f"- {item['label']} → {item['path']}（已有 {item['count']} 个文件）")
            for rel in item["files"]:
                print(f"  · {rel}")
        print(message)
        for issue in report["issues"]:
            print(f"- {issue}")
        if "init" in report:
            print(studio_guide.display(report["init"]))
    return 0


def create_skeleton(root, form, episodes, *, profile=None, controls=None):
    """先检查全部写入位置，再补缺。已有原稿和项目控制文件只用一份。"""
    project_archive.require_open(root)
    names = LAYOUT_SHORT if form == "short" else LAYOUT_V3
    other = "drama" if form == "short" else "short"
    if (root / PROJECT_FOLDERS[other]).exists() and not (root / names["project"]).is_dir():
        raise ValueError(f"已有 {PROJECT_FOLDERS[other]}，请先核对作品形态，禁止混建")
    for name in sorted(PROJECT_RECORDS | {".studio", "_reviews", "_eval", "_novel", "_refs"}):
        project_path(root, name)
    dirs = [root / d for d in project_directories(form, episodes)]
    templates = {single_location(root, root / names["project"] / k): v
                 for k, v in (controls or {}).items()}
    if form == "short":
        script = single_location(root, root / names["script"] / SCRIPT_NAMES["short"])
        if profile and script.parent == root:
            raise ValueError("带货工程需先核对根目录脚本，避免另建一份")
        if not profile:
            templates[script] = (
                "# 短视频脚本\n\n"
                "（本文件=短端口播稿与分镜工作稿。原稿留在 01_资产/脚本资料/，已有分镜留在 01_资产/已有分镜/。"
                "出场人物和场景按素材名引用，参考图按用途放入 01_资产/角色、场景或道具，原始录音放入 01_资产/音频/。）\n")
    else:
        for ep in range(1, episodes + 1):
            folder = f"第{ep}集"
            templates[root / names["script"] / folder / SCRIPT_NAMES["drama"]] = (
                f"# {folder} 剧本\n\n（本集剧本：按剧情节点切分，每集有独立的钩子与收尾。"
                "已有原稿留在 01_原始素材投放区/已有剧本/，核对本集版本后整理工作稿。出场角色和场景按素材名引用。）\n")
            templates[root / names["shots"] / folder / "尾帧.md"] = (
                f"# {folder} 尾帧描述\n\n（本集成片末帧画面一句话描述，供下一集首镜衔接引用。）\n")
    for path in dirs + list(templates):
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            raise ValueError(f"建档位置不能是链接：{path}")
        if path.exists() and not (path.is_file() if path in templates else path.is_dir()):
            raise ValueError(f"建档位置类型冲突：{path}")
    for path in dirs:
        path.mkdir(parents=True, exist_ok=True)
    for path, body in templates.items():
        if not path.exists():
            with path.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(body)


def project_form(root):
    """分流与写盘前检查。不把空目录或损坏配置当作短剧。"""
    if root.exists() and not root.is_dir():
        raise ValueError("作品路径必须是目录")
    disk = detect_form_by_dirs(root)
    config = project_path(root, STUDIO_NAME)
    if is_short_layout(root) and (detect_replica(root) or (root / LAYOUT_V3["script"]).is_dir()):
        raise ValueError("目录中混有多种作品骨架，请先核对作品路径")
    if not config.is_file():
        if disk:
            return disk
        if episode_dirs(root) or any((root / layout["script"]).is_dir()
                                     for layout in (LAYOUT_V3_EN, LAYOUT_V3_CN_DUP00, LAYOUT_V3_CN_PLAIN)):
            return "drama"
        return None
    try:
        cfg = json.loads(config.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError("请先修复 studio.json") from exc
    if not isinstance(cfg, dict) or cfg.get("form", "drama") not in FORMS:
        raise ValueError("studio.json 的形态无效")
    form = cfg.get("form", "drama")
    if (is_short_layout(root) and form != "short") or (disk == "replica" and form != disk):
        raise ValueError("配置与项目目录不一致，请核对作品路径")
    return form


_COUNT = r"[\d零一二两三四五六七八九十百]+"


def _count(token):
    """总集数、时长和版本数共用。无法确定的写法交给用户核实。"""
    token = token.replace("两", "二")
    if token.isdecimal():
        return int(token) if len(token) < 7 else 0
    digits = "零一二三四五六七八九"
    if re.fullmatch("[一二三四五六七八九]百(?:零[一二三四五六七八九]|[一二三四五六七八九]十[一二三四五六七八九]?)?", token):
        return digits.index(token[0]) * 100 + (_count(token[2:].lstrip("零")) if token[2:] else 0)
    if re.fullmatch("[一二三四五六七八九]?十[一二三四五六七八九]?", token):
        a, b = token.split("十")
        return (digits.index(a) if a else 1) * 10 + (digits.index(b) if b else 0)
    return digits.index(token) if len(token) == 1 and token in digits else 0


def _seconds(text):
    """优先首个明确时长。分镜和分场里的“分”不能当作分钟。"""
    number = rf"(?:{_COUNT}(?:\.\d+)?|半)"
    match = re.search(rf"({number})(分钟|分(?={number}秒|半)|秒|seconds?|sec|s\b)", text)
    if not match:
        return None

    def value(token):
        if token == "半":
            return 0.5
        return float(token) if re.fullmatch(r"\d+(?:\.\d+)?", token) else float(_count(token))

    duration = value(match[1])
    tail = text[match.end():]
    if match[2].startswith("分"):
        extra = re.match(rf"({number})秒", tail)
        return duration * 60 + (value(extra[1]) if extra else 30 if tail.startswith("半") else 0)
    return duration + (0.5 if tail.startswith("半") else 0)


def _version_count(text):
    # “一条片做两个版本”是两版。优先读明确的版本数，避免把“第十三版”当成“三版”。
    number = r"(?<![第\d零一二两三四五六七八九十])(\d+|[零一二两三四五六七八九十]+)"
    match = re.search(number + r"(?:版|个版本|个不同版本|[种个]不同风格)", text)
    if not match and re.search(r"a[/、]b|ab测试", text):
        return 2
    if not match:
        match = re.search(number + r"(?:条|款视频|个带货视频)", text)
    if not match:
        return 1
    return _count(match[1])


def _commerce_scope(text):
    """排除仅调研、选品和静态素材请求，保留同一句里的明确视频交付。"""
    positive = re.sub(r"(?:不要|不用|无需|不需要|不必|别|不)(?:再)?(?:拍摄?|制作|做|生成|出)?"
                      r"(?:带货|卖货|电商|商品)?(?:短?视频|短片|口播|分镜|脚本)", "", text)
    production = re.search(r"(?:然后|再|并|同时|接着|，|,)(?:帮我|给我)?(?:拍摄?|制作|做|生成|写|剪)"
                           r".{0,24}(?:视频|口播|脚本|分镜|短片|短剧|带货片)", positive)
    if not production and (
            re.search(r"调研.{0,18}(github|仓库|开源|项目)|(?:方案|项目|功能)怎么接入|带货.{0,12}(接入方案|融合方案|代码维护)", text)
            or (re.search("带货|电商|商品视频|卖货", text) and re.search(
                r"(?:github|开源|仓库).{0,18}(?:分析|接入|调研|对比|提案|研究)|"
                r"(?:调研|分析|查一下|研究).{0,30}(?:营销|打法|策略|运营|怎么样|做得如何)|"
                r"^(?:请|帮我|请帮我)?(?:调研|仅分析|只分析|仅调研|只调研)", text))):
        return "项目调研或维护"
    if not production and re.search("只做选品|仅做选品|只选品|仅选品", positive):
        return "仅选品需求"
    if not re.search("视频|口播|脚本|分镜|短片|短剧|带货片|原片|运镜", positive):
        if re.search("商品主图|商品详情图|电商主图|详情页|产品主图|商品图", positive):
            return "仅商品图片需求，可用 ecom-prompt-sop"
        if "选品" in positive:
            return "仅选品需求"
    return None


def _inspection(text):
    """只识别明确的查询。否定的检查与明确要求修改的稿件仍按创作意图分流。"""
    if re.search(r"(?:不要|不用|无需|别|不)(?:再|只)?(?:查|检查|看|核对|验收)", text):
        return None
    if re.search(r"(?:做|拍|写)(?:一条|一个|一部).{0,30}(?:短视频|短剧|口播|短片|广告)", text):
        return None
    if re.search(r"待回执|没(?:有)?回执|未回执|查账|查.{0,6}(?:回执|在途|待核销)", text):
        return "recover"
    if re.search(r"发布授权|能(?:不能)?发布了吗|可以发了吗|可以发布吗|能发了吗|能不能发布", text):
        return "release"
    if re.search(r"联合验收|定稿前.{0,4}(?:核验|检查|验收)|验收门禁|能交付了吗|可以交付吗", text):
        return "verify"
    if re.search(r"漏审|没审|未审|待审镜头|审片进度|审片缺口|哪些镜头.{0,8}(?:审|通过)", text):
        return "review"
    if re.search(r"(?:盘点|查找|检查|整理|核对|查一下).{0,12}(?:重复文件|文件重复|目录结构|文件存放|散落|文件归类|文件位置)", text):
        return "files"
    if re.search(r"(?:只|先|重新|跑|做|项目|作品|出片前|全量|只读|请|帮我|^)(?:跑|做)?(?:检查|机检|复查)|"
                 r"查错|检查一下|检查结果|机检|^复查", text):
        return "check"
    if re.search(r"重写|改写|修改|续写", text):
        return None
    if re.search(r"进度|做到哪|进行到哪|下一步(?:做什么|是什么|怎么做|[？?]?$)|查看状态|接下来做什么|"
                 r"双轨审核页|(?:看|打开|查看|^)(?:项目|制作)?看板", text):
        return "status"
    return None


def _inspection_plan(result, root, intent, text):
    # 本仓对复刻只识别七步，不用十段门禁代替外部审核。
    if result["form"] == "replica":
        intent = "status"
    elif intent == "release" and not result.get("profile"):
        intent = "verify"
    script, op, *flags = {
        "recover": ("task_ledger", "recover"),
        "review": ("review_ledger", "gate"),
        "release": ("commerce", "check", "--stage", "release"),
        "verify": ("studio", "check", "--require-review"),
        "files": ("studio", "files"),
        "check": ("studio", "check"),
        "status": ("studio", "status", "--brief"),
    }[intent]
    episode = re.search(rf"第({_COUNT})集", text)
    if episode and intent in ("status", "check") and result["form"] == "drama":
        flags += ["--episode", str(_count(episode[1]))]
    result.update(stage="resume", mode="single", intent=intent, read_only=True,
                  entry=f"{script}.py {op}",
                  command=studio_guide.command(root, op, *flags, "--json", script=script))
    if intent in ("release", "verify"):
        result["notice"] = "只核对当前版本，不执行发布。对外发布仍需明确授权。"
    if "看板" in text:
        board = project_path(root, ".studio") / "board.html"
        result["board"] = {"path": str(board), "exists": board.is_file(), "snapshot": True}
    return result


def route_request(request, root=None):
    """只给出调用目标，写盘、确认和生成由 Agent 按任务范围处理。"""
    def ask(reason):
        return {"action": "clarify", "reason": reason}

    root = Path(root).absolute() if root else None
    try:
        existing = project_form(root) if root else None
        previous = load_config(root).get("profile") if existing else None
        pending = pending_intake(root, existing) if existing else None
        archived = project_archive.active(root) if existing in ("short", "drama") else None
    except (OSError, ValueError) as exc:
        return ask(str(exc))
    text = re.sub(r"\s+", "", request.lower())
    if not text:
        return ask("需要制作或修改什么？")
    reason = _commerce_scope(text)
    if reason:
        return {"action": "skip", "reason": reason}
    no = r"(?:不要|不用|不必|不需要|无需|不|别|非)(?:做|拍|走|加)?"
    negative = bool(re.search(no + r"(?:带货|电商|卖货)", text))
    # 选择不挂车与取消商品宣传是两个决定。单独“不挂车”也不能触发带货模式。
    text = re.sub(no + r"(?:挂车|挂商品卡)", "", text)
    selling = not negative and bool(re.search(
        r"带货|卖货|挂车|商品卡|商品(?:图)?(?:演示|展示|口播|种草|短?视频|广告)|电商|tiktokshop|shoppablevideo|productvideo", text))
    if previous == "commerce" and negative:
        return ask("当前为带货工程，请指定独立普通短视频目录，以免跳过商品核验。")
    if re.search(r"安装|部署|修复代码|优化.{0,12}(?:路由|触发|工作流|使用体验)|怎么使用|有什么区别|如何安装|写.{0,5}单元测试", text):
        return {"action": "skip", "reason": "工具维护或咨询"}
    text = re.sub(r"(?:不要|不用|不做|不必|别|无需|不是|不)(?:做|走|用|再|要)?(?:视频复刻|复刻|换人|短剧|短视频|多集|重做下游|出片|生成)", "", text)
    inspect = _inspection(text)
    wants_archive = re.search(r"归档|封存|解封", text) and not re.search(r"(?:别|不要|不必|无需|不)(?:再)?(?:归档|封存|解封)", text)
    if wants_archive and (not existing or pending):
        return ask("请指定已建档作品的根文件夹。文件归档还需待处理文件的相对路径。")
    if archived and re.search(r"审片|审看|看(?:片段|整片|成品)|双轨审核", text) and not inspect:
        inspect = "status"
    if inspect and not existing and (root or re.search(r"作品|镜头|剧集|短剧|短视频|分镜|出片|复刻|审片|回执", text)):
        return ask("请指定已有作品目录，用来查看进度或检查，不会新建作品。")
    seconds = _seconds(text)
    episodes = re.search(rf"(?<![上下第\d零一二两三四五六七八九十百])({_COUNT})(?:集|episodes?)", text)
    serial = re.search(r"多集|跨集|分集|第[零一二三四五六七八九十百两\d]+集|[两二三四五六七八九十百\d]+集|连续剧|扩成系列|shortdrama|\d+episodes?", text)
    replica = re.search(r"复刻|切镜|拆镜|换人|换角|换脸|人物替换|角色替换|换成我的|保留.{0,5}运镜|运镜保留|一采|二采|viggle|remake|replace.{0,10}(actor|person)", text)
    short = selling or re.search(r"短视频|口播|短片|单条|一条(?!分镜|提示词)|发布台|shortvideo|reel", text)
    drama = re.search(r"短剧|漫剧|动态漫|剧集", text)
    if not existing and not replica and not serial and not drama and not re.search(
            r"视频|口播|短片|发布台|脚本|竖屏|广告|分镜|提示词|剧本|角色卡|切镜|拍片|出片|第\d+场|shortvideo|reel|productvideo|带货片", text):
        return {"action": "skip", "reason": "无工作室制作意图"}
    if replica and re.search(r"复刻.{0,5}(菜谱|食谱|网页|网站|界面|代码)|球赛换人|比赛换人", text) and not re.search("视频|镜头|原片", text):
        return {"action": "skip", "reason": "非视频复刻"}
    if not existing and re.search("继续|恢复|接着", text) and re.search("一采|二采|换人|复刻", text):
        return ask("请指定已有复刻项目目录，以便恢复台账。")
    if replica and serial:
        return ask("要按原片复刻，还是制作连续剧集？请分别指定作品目录。")
    if existing and not (serial or replica or drama or re.search("短视频|短片|扩成系列", text)
                         or (selling and re.search("带货视频|商品视频|卖货视频|带货片|productvideo", text))):
        intent = existing
    elif replica:
        intent = "replica"
    elif serial:
        intent = "drama"
    elif drama and not re.search("一条|单条|短视频", text):
        intent = "drama"
    elif short or (seconds is not None and re.search(r"视频|脚本|广告|竖屏", text)):
        intent = "short"
    else:
        intent = None
    if not existing or pending:
        # 用户给的是范围时，先准备目录，不能把范围的上限当成已确认参数。
        interval = re.search(rf"{_COUNT}(?:秒|分钟|集)?(?:至|到|[-~～—]){_COUNT}(秒|分钟|集)", text)
        if interval and interval[1] == "集":
            if not re.search(rf"{_COUNT}集", text[:interval.start()]):
                episodes = None
        elif interval and not re.search(rf"{_COUNT}(?:秒|分钟)", text[:interval.start()]):
            seconds = None
        if re.search(rf"{_COUNT}分之{_COUNT}(?:秒|分钟)", text):
            seconds = None
    if intent == "short" and seconds is not None and not 0 < seconds <= 60:
        return ask("单条短视频须在 60 秒内，是否调整时长或改为分集？")
    if intent == "drama" and episodes and _count(episodes[1]) < 1:
        return ask("请核对总集数。")
    if existing and intent and intent != existing:
        return ask(f"当前为 {existing}，需求指向 {intent}，请指定新的作品目录或澄清本次范围。")
    form = intent or existing
    if not form:
        if re.search(r"分镜|提示词|剧本|脚本|视频|角色卡|切镜|短剧|拍片|出片|第\d+场", text):
            return ask("这是多集短剧、单条短视频，还是基于原片复刻？也可指定已有作品目录。")
        return {"action": "skip", "reason": "无工作室制作意图"}
    result = {"action": "route", "form": form, "existing": bool(existing and not pending),
              "skill": "ai-short-drama-studio"}
    if form == "short" and (selling or previous == "commerce"):
        if existing and previous != "commerce":
            return ask("已有普通短片。请明确启用带货检查（commerce.py enable 先预览）或另建带货工程。")
        count = _version_count(text)
        if count < 1:
            return ask("请给出正整数版本数。")
        result.update(profile="commerce", variant_count=count)
        if count > 1:
            result["campaign"] = "先做基准片，经审核后用 commerce.py variants 预览扩版"
    if existing and (not pending or inspect):
        result["status"] = studio_guide.command(root, "status", "--json")
        if inspect:
            return _inspection_plan(result, root, inspect, text)
        if archived or (existing != "replica" and wants_archive):
            flags = ("--restore", archived) if archived else ("--project",)
            if re.search(r"文件|素材|草稿|片段|清单|记录|列表|查看归档|恢复归档", text):
                flags = ("--list",)
            preview = studio_guide.command(root, "archive", *flags, "--json")
            result.update(mode="single", stage="archive", next_step="preview_archive",
                          read_only=True, command=preview, archive=preview,
                          reason="仅预览。文件须逐项指定，办理封存或恢复前核对范围。")
            return result
    if result.get("profile") == "commerce" and re.search(r"复盘|对比.{0,25}(?:成交|点击|转化)", text):
        result.update(stage="report", mode="single", entry="commerce.py report", required=["活动目录", "聚合 CSV"])
        return result
    if form == "replica":
        if (re.search(r"(?:只|仅).{0,4}(切镜|切片|拆镜)", text)
                or (not existing and re.search("切镜|拆镜", text) and not re.search("复刻|换人|替换|一采|二采", text))):
            result.update(skill="shot-cut-calibrator", stage="cuts", entry="shot_cut.py analyze")
        elif re.search(r"(?:只|仅).{0,5}提示词", text):
            result.update(skill="viggle-remake-prompt", stage="prompts", entry="SKILL.md")
        else:
            result.update(skill="viggle-first-pass-automation",
                          stage="resume" if existing else "init",
                          entry="swap_project.py status" if existing else "swap_project.py init",
                          required=[] if existing else ["源视频", "1–6 张替换参考图"])
        skill = result["skill"]
        home = Path.home()
        profile = Path(os.environ.get("CODEX_HOME") or home / ".codex").expanduser()
        if profile.resolve() != (home / ".codex").resolve():
            # 独立配置只查自己的技能，避免意外执行默认用户的同名脚本。
            roots = [profile / "skills"]
        else:
            roots = [home / ".agents" / "skills"]
            sibling = HERE.parent.parent
            # 从旧副本启动时也不能将它的同级目录当作依赖来源。
            if sibling.name == "skills" and sibling.parent.resolve() != profile.resolve():
                roots.insert(0, sibling)
        entry = result["entry"]
        relative = Path("SKILL.md") if entry == "SKILL.md" else Path("scripts") / entry.split()[0]
        for directory in dict.fromkeys(roots):
            target = directory / skill / relative
            if target.is_file():
                result["executor"] = str(target)
                break
        else:
            result["dependency"] = f"请从当前技能目录定位 {skill}，未安装时停止并报告"
        return result
    stages = (("storyboard", "分镜|提示词|storyboard"), ("post", "发布|封面|后期|字幕"),
              ("performance", "表演|走位"), ("assets", "素材|资产|场景板"),
              ("treatment", "分场|大纲"), ("characters", "角色卡|角色设定"),
              ("world", "世界观"), ("script", "脚本|剧本|口播|第.{1,4}场"),
              ("video", "出片|生成视频"), ("concept", "概念|梗概"))
    scope = re.split(r"只做|只写|仅做|仅写|为准[，,]?", text)[-1] or text
    result["stage"] = next((k for k, pattern in stages if re.search(pattern, scope)),
                           "resume" if result["existing"] else "concept")
    result["mode"] = ("revise" if re.search(r"回到|修改|改稿|重写|场改", text)
                      else "single" if re.search(r"只|仅", text)
                      else "handoff" if re.search(r"上传|为准|已有", text)
                      else "full" if re.search(r"全流程|从零|从头", text) else "single")
    if result["mode"] == "full":
        result["stage"] = "concept"
    if not result["existing"]:
        kind = result.get("profile") or form
        multi = result.get("variant_count", 1) > 1
        if not root or (multi and root.name != "A"):
            name = ("带货视频的基准片 A" if multi else studio_intake.NAMES[kind])
            hint = ("多版活动需要以 A 命名基准片文件夹，例如「活动名/A」。" if multi else "")
            result.update(next_step="ask_root", question=(
                f"{hint}请指定这次{name}的根文件夹，发一个新路径或空文件夹的完整路径即可。"
                "我会先建好所需的空文件夹，再告诉你每类素材放在哪里。"))
            return result
        if form == "short" and seconds is None:
            result["before_init"] = "素材投放后确认单条目标秒数"
        if form == "drama" and not episodes:
            result["before_init"] = "素材投放后确认总集数并按需补齐目录"
        argv = studio_guide.command(root, "prepare", "--json", "--form", form)
        if form == "short" and seconds:
            argv += ["--target", str(seconds)]
        if result.get("profile") == "commerce":
            argv += ["--profile", "commerce"]
        if form == "drama" and episodes:
            argv += ["--episodes", str(_count(episodes[1]))]
        result.update(next_step="prepare", prepare=argv)
    return result


def init_replica_hint(root: Path):
    """复刻项目不由本仓 init：目录属外部技能，这里只做引导，不建空骨架。

    建空骨架会与外部技能的 init 冲突（两套 00_输入/ 同名不同内容），
    所以本函数只打印正确命令，不写任何文件。
    """
    print(f"视频复刻形态不由本仓初始化：{root}")
    print()
    print("复刻项目的目录与账本由外部技能建立，本仓只做治理层识别（status/看板）。")
    print("正确入口：")
    print("  1. 换人建档 viggle-first-pass-automation → swap_project.py init --project <目录> --video <源片> --references <参考图>")
    print("  2. 确认映射后 mapping → cut → 用户确认后 accept-cuts；仅拆镜用 shot-cut-calibrator")
    print("  3. 提示词  viggle-remake-prompt  → 六段式英文")
    print()
    print("init 完成后，用本脚本查看七步进度：")
    print(f"  python scripts/studio.py status {root}")
    print()
    print("本仓不接管切镜/一采/提示词/接缝的执行逻辑——那四个能力在外部技能里，")
    print("重复实现会导致两套代码同步成本（AGENTS.md 已定：复刻非本仓发布物）。")
    return 0


def cmd_init(args):
    root = Path(os.path.abspath(args.root))
    form = args.form or "drama"
    profile = getattr(args, "profile", None)
    if profile and (form != "short" or args.aspect != "9:16"):
        print("带货模式仅支持 --form short 和 --aspect 9:16", file=sys.stderr)
        return 2

    # 复刻形态不走七目录：目录由外部技能 init 建立（2026-12-06）
    if form == "replica":
        return init_replica_hint(root)

    try:
        # 保留用户指定的路径，先查链接，防止投放后目录被重定向到其他位置。
        for path in (*reversed(root.parents), root):
            studio_intake.check_path(path)
        existing = project_form(root)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if existing and existing != form:
        print(f"已有 {existing} 项目，禁止混建 {form}，请另选新目录", file=sys.stderr)
        return 2
    if args.episodes < 1 or (form == "short" and (args.episodes != 1 or not 0 < args.target <= 60)):
        print("集数须为正，短视频只允许单条且目标时长须在 (0,60] 秒内", file=sys.stderr)
        return 2
    cfg_file = project_path(root, STUDIO_NAME)
    already = cfg_file.is_file()
    cfg = load_config(root) if existing else {}
    pending = pending_intake(root, existing) if existing and not already else None
    scope = getattr(args, "materials", None)
    token = getattr(args, "intake_id", None)
    if (getattr(args, "from_prepared", False) or scope or token) and not pending:
        raise ValueError("指定位置不再是待投放工程，请核对原作品目录和建档状态。")
    goal = f"目标时长：{args.target:g} 秒" if form == "short" else f"总集数：{args.episodes} 集"
    brief = BRIEF_TEMPLATE.replace("目标时长：", goal).replace("内容类型：", "内容类型：" + studio_intake.NAMES[profile or form])
    receipt = ""
    if pending:
        if pending != (profile or form):
            raise ValueError("请沿用准备目录时的作品形态和带货模式，禁止混建")
        plan = intake_plan(root, form, profile, args.episodes)
        check_intake(plan, scope, args.target)
        if plan["issues"]:
            raise ValueError("请先核对投放资料：" + "；".join(plan["issues"]))
        if not scope or not token or token != plan["intake_id"] or (
                scope == "ready" and not any(row["count"] for row in plan["guide"])):
            raise ValueError("投放内容或参数变化，或未确认收件。请重新运行 prepare --materials 核对后使用返回的建档命令。")
        receipt, details = intake_receipt(plan, scope)
        brief += studio_intake.brief_guide(plan["guide"])
        brief += details
    if profile and existing and (not (already or pending) or cfg.get("profile") != profile):
        print("不覆盖旧工程，已有短片请先用 commerce.py enable 预览", file=sys.stderr)
        return 2
    if existing:
        profile = cfg.get("profile")
        expected_layout = LAYOUT_SHORT if form == "short" else LAYOUT_V3
        if detect_layout(root, cfg) == "v2" or resolve_layout(root, cfg) != expected_layout:
            print(f"识别到旧布局，保留原目录和文件：{root}")
            print_guide(collect(root))
            return 0
    if profile and any(p.is_symlink() or (hasattr(p, "is_junction") and p.is_junction())
                       for p in [cfg_file, *(root / d for d in SHORT_TOP_DIRS), root / "02_项目/commerce"]):
        print("不能在链接目录内初始化带货工程", file=sys.stderr)
        return 2
    status = STATUS_TEMPLATE.format(title=cfg.get("title") or args.title or root.name)
    if receipt:
        status = status.replace("已确认文件：无", f"收件状态：{receipt}详见 brief.md。\n已确认文件：待核定用途与授权")
    controls = {
        "brief.md": brief,
        "project-status.md": status,
        "routing.md": ROUTING_TEMPLATE,
    }
    create_skeleton(root, form, args.episodes, profile=profile, controls=controls)

    if not already:
        cfg = dict(CONFIG_DEFAULTS)
        cfg.update({"form": form, "title": args.title or root.name,
                    "aspect": args.aspect, "model": args.model,
                    "episodes": args.episodes, "created": now(), "layout": "v3"})
        if form == "short":
            cfg["target_seconds"] = args.target
        if profile:
            cfg["profile"] = profile
        if pending:
            cfg["intake_scope"] = scope
        save_config(root, cfg)

    if profile:
        if __package__:
            from .commerce_script import init_templates
        else:
            from commerce_script import init_templates
        init_templates(root, new_project=not already)
        print("带货工程 · 按投放资料核对商品、授权与证据，工作室在 02_项目/commerce/ 整理记录和镜头计划。")

    kind = "短视频工作室" if form == "short" else "短剧工作室"
    print(f"{kind}已就绪：{root}")
    if already:
        print(f"已有 {STUDIO_NAME}，保留原配置{'' if form == 'drama' else '（形态以配置为准）'}，只补齐目录。")
    info = collect(root)
    if form == "short":
        seconds = info.get("target_seconds")
        duration = f"{seconds:g}" if isinstance(seconds, (float, int)) else seconds
        print(f"目标时长 {duration} 秒" if duration else "尚未设置目标时长")
    else:
        print(f"已识别 {info['episodes']} 集")
    print("项目需求 ", project_path(root, "brief.md").relative_to(root).as_posix())
    print_guide(info)

    # 可选：初始化时顺带建原著结构索引
    novel = getattr(args, "novel", "")
    if novel:
        sys.path.insert(0, str(HERE))
        try:
            from novel_index import build_index, index_path
            src = Path(novel)
            data = build_index(src)
            out = index_path(root)
            out.parent.mkdir(parents=True, exist_ok=True)
            write_json(out, data)
            n = sum(len(c.get("points") or []) for c in data["chapters"])
            print(f"原著索引：{data['chapter_count']} 章 · {data['chars']} 字 · "
                  f"情节点 {n} 个 → {out.relative_to(root)}")
        except (FileNotFoundError, ValueError, OSError, ImportError) as e:
            print(f"原著索引未建（{e}）——可稍后单独跑 novel_index.py index")
    return 0


def usage_error(args, message):
    if getattr(args, "json", False):
        print(json.dumps({"ok": False, "error": message}, ensure_ascii=False))
    else:
        print(message, file=sys.stderr)
    return 2


def managed_project(args):
    root = Path(os.path.abspath(args.root))
    for path in (*reversed(root.parents), root):
        studio_intake.check_path(path)
    form = project_form(root)
    if form not in ("short", "drama") or pending_intake(root, form):
        raise ValueError("请指定已正式建档的短视频、短剧或带货作品目录")
    names = resolve_layout(root, load_config(root))
    config = project_path(root, STUDIO_NAME)
    project_files._ordinary(root, config)
    if (not config.is_file() or names["project"] != PROJECT_FOLDERS[form]
            or not (root / names["project"]).is_dir() or not (root / names["shots"]).is_dir()):
        raise ValueError("请指定使用中文独立目录且配置完整的作品")
    return root, names


def cmd_keys(args):
    root, names = managed_project(args)
    project_archive.require_open(root)
    folder = root / names["keys"]
    files = [folder / name for name in CLOUD_KEY_FILES]
    for path in files:
        project_files._ordinary(root, path)
        if os.path.lexists(path) and not path.is_file():
            raise ValueError(f"占位文件路径冲突：{path}")
    folder.mkdir(exist_ok=True)
    made = 0
    for path in files:
        if not path.exists():
            path.touch(exist_ok=False)
            made += 1
    print(f"{folder} 新建 {made} 个空占位文件，已有文件不读取、不覆盖。")
    return 0


def cmd_archive(args):
    root, names = managed_project(args)

    def check_tasks():
        cost = cost_summary(root) or {}
        if any(cost.get(k) for k in ("bad_lines", "pending", "unsettled_superseded")):
            raise ValueError("项目存在异常或待核销任务，请先核对回执后归档")

    report = project_archive.run(root, names, args, check_tasks)
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else project_archive.describe(report))
    return 0


def cmd_files(args):
    entry = Path(args.root)
    if entry.is_symlink() or getattr(entry, "is_junction", lambda: False)():
        return usage_error(args, "请直接指定作品目录，不经链接整理")
    root = entry.resolve()
    form = project_form(root)
    if form not in ("drama", "short"):
        return usage_error(args, "请指定已有的短剧或短视频作品目录")
    if args.apply and pending_intake(root, form):
        return usage_error(args, "正在等待素材投放，请先按清单核对，正式建档后再整理。")
    if args.apply:
        project_archive.require_open(root)
    cfg = load_config(root)
    names = resolve_layout(root, cfg)
    if (detect_layout(root, cfg) != "v3"
            or (form == "short" and not is_short_layout(root)) or (form == "drama" and names != LAYOUT_V3)):
        return usage_error(args, "仅支持中文独立目录。旧共用骨架短片请先预演 migrate_short_layout.py")
    if not any((root / names[k]).is_dir() for k in ("script", "shots")):
        return usage_error(args, "未找到作品脚本或分镜目录")
    report = project_files.inspect(root, form, names, refs=getattr(args, "refs", False))
    missing = [names[k] for k in ("project", "script", "shots") if not (root / names[k]).is_dir()]
    if missing and args.apply:
        return usage_error(args, "只允许预览。请先核对并补齐目录：" + "、".join(missing))
    if args.apply and report["ok"] and report["moves"]:
        project_files.organize(root, names, report)
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else project_files.summary(report))
    return 0 if report["ok"] else 1


def cmd_status(args):
    root = Path(args.root).resolve()
    if not root.is_dir():
        return usage_error(args, f"项目目录不存在：{root}")
    # --impact：直接答「改了 X 要重出什么」，依赖图优先于 mtime 粗判
    if getattr(args, "impact", ""):
        sys.path.insert(0, str(HERE))
        try:
            from impact_graph import load_impact, query, format_query
        except ImportError as e:
            print(f"影响面模块不可用：{e}")
            return 2
        data = load_impact(root)
        if data is None:
            build = studio_guide.command(root, "build", script="impact_graph")
            return usage_error(args, "_impact.json 缺失或损坏，请重建索引 " + studio_guide.display(build))
        res = query(data, args.impact)
        if res is None:
            msg = f"未找到引用：{args.impact}（刚改过分镜则先重跑 impact_graph build）"
            print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False) if args.json else msg)
            return 1
        print(format_query(res) if not args.json
              else json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    info = collect(root)
    episode = getattr(args, "episode", None)
    if episode is not None:
        ep = next((e for e in info.get("episodes_detail", []) if e["num"] == episode), None)
        if info["form"] != "drama" or not ep:
            msg = ("只有短剧支持按集定位" if info["form"] != "drama" else
                   f"未找到第{episode}集。请核对集目录，可用集号：" +
                   ("、".join(str(e["num"]) for e in info["episodes_detail"]) or "无"))
            return usage_error(args, msg)
        info["focus_episode"] = episode
        if not info.get("archive_id"):
            info["guide"] = studio_guide.guide(info, ep)
    if args.json:
        if getattr(args, "brief", False):
            info = {k: info[k] for k in ("project", "form", "title", "profile", "focus_episode", "archive_id", "guide")
                    if k in info}
        print(json.dumps(info, ensure_ascii=False, indent=2))
    elif getattr(args, "brief", False) or episode is not None:
        print(f"《{info['title']}》 · {root}")
        print_guide(info)
    else:
        print_status(info)
    return 0


def cmd_check(args):
    root = Path(args.root).resolve()
    incremental = getattr(args, "incremental", False)
    require_review = getattr(args, "require_review", False)
    if not root.is_dir():
        return usage_error(args, f"项目目录不存在：{root}")
    # 复刻形态没有十段机检项：它的校验在外部技能与 ledger_check 之外（2026-12-06）
    # 形态判定与 collect 同口径：配置优先，目录启发式只在无 studio.json 时兜底
    cfg = load_config(root)
    has_cfg = project_path(root, STUDIO_NAME).is_file()
    if not has_cfg and pending_intake(root, cfg["form"]):
        return usage_error(args, "正在等待素材投放，请用 status 查看提示，正式建档后再机检。")
    if cfg.get("form") == "replica" or (
            not has_cfg and cfg.get("form") != "short" and detect_replica(root)):
        if getattr(args, "episode", None) is not None:
            return usage_error(args, "只有短剧支持按集定位")
        if require_review:
            return usage_error(args, "复刻使用外部技能的双轨审核，不能用 --require-review 代替")
        if args.json:
            print(json.dumps({"project": str(root), "form": "replica", "skipped": True,
                              "ok": None, "results": [],
                              "summary": {"total": 0, "passed": 0, "failed": 0},
                              **({"cache": {"hits": 0, "misses": 0, "bypassed": 0}} if incremental else {}),
                              "warnings": ["复刻由外部技能和人工审核，本次未执行十段机检"]},
                             ensure_ascii=False, indent=2))
            return 0
        print(f"视频复刻项目：{root}")
        print("复刻不走十段机检。可用的检查：")
        print("  python scripts/ledger_check.py <目录>     # 若项目内有 _ledger.json")
        print("  python scripts/input_freeze.py check <目录>  # 输入快照一致性")
        print("切片质量、一采像不像、接缝是否达标由外部技能与人工审核判定。")
        return 0
    res = run_check(root, jobs=getattr(args, "jobs", 4), cfg=cfg, incremental=incremental,
                    media_reports=getattr(args, "media_report", ()), require_review=require_review,
                    episode=getattr(args, "episode", None))
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print_check(res, brief=getattr(args, "brief", False))
    return 0 if res["ok"] else 1


def selftest():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "测试短剧"
        args = argparse.Namespace(root=str(root), title="测试短剧", episodes=2,
                                  aspect="9:16", model="seedance-2.5",
                                  form="drama", target=60)
        assert cmd_init(args) == 0
        assert (root / "02_项目文档" / STUDIO_NAME).is_file()

        # 七目录骨架与控制文件
        for d in ("02_项目文档", "01_原始素材投放区", "03_故事", "04_剧本", "05_资产",
                  "06_表演", "07_分镜", "08_提示词", "09_场景板", "10_发布"):
            assert (root / d).is_dir(), d
        # 显式断言：短剧形态也必须有 10_发布（2026-12-06 修：此前只在 short 分支建）
        assert (root / "10_发布").is_dir(), "短剧形态缺 10_发布/"
        # 占位文件按需创建，建档时只留空目录。
        key_dir = root / CLOUD_KEY_DIR
        assert key_dir.is_dir(), "短剧形态缺 11_云端AI key/"
        assert not list(key_dir.iterdir())
        assert cmd_keys(args) == 0
        for kname in CLOUD_KEY_FILES:
            kf = key_dir / kname
            assert kf.is_file(), f"缺 Key 文件 {kname}"
            assert kf.stat().st_size == 0, f"新建的 Key 应为空：{kname}"
        for f in ("brief.md", "project-status.md", "routing.md"):
            assert (root / "02_项目文档" / f).is_file(), f
        assert (root / "02_项目文档" / "history").is_dir()
        assert collect(root)["layout"] == "v3"

        info = collect(root)
        assert [s["key"] for s in info["stages"]] == list(STAGE_KEYS)
        assert len(info["stages"]) == 10, len(info["stages"])
        assert info["stages"][0]["name"] == "概念锚定"
        assert info["stages"][0]["status"] == "pending", info["stages"][0]
        assert info["next"]["key"] == "concept"
        # v3 下世界观与表演是可选段：未写不阻塞
        assert info["stages"][2]["status"] == "skip", info["stages"][2]
        assert info["stages"][6]["status"] == "skip", info["stages"][6]

        # 01 概念 → 02 角色：写了就推进
        (root / "03_故事" / "synopsis.md").write_text(
            "# 概念\n\n一句话故事：茶棚里的两个人。\n", encoding="utf-8", newline="\n")
        info = collect(root)
        assert info["stages"][0]["status"] == "done"
        assert info["next"]["key"] == "characters", info["next"]
        (root / "03_故事" / "characters.md").write_text(
            "# 角色\n\n@阿青：茶棚老板。\n", encoding="utf-8", newline="\n")
        # 模板占位不算完成
        (root / "03_故事" / "worldbuilding.md").write_text(
            "# 世界观\n（待填）\n", encoding="utf-8", newline="\n")
        info = collect(root)
        assert info["stages"][1]["status"] == "done"
        assert info["stages"][2]["status"] == "skip", "占位文件不应算世界观完成"

        # 04 分场 → 05 剧本
        (root / "03_故事" / "第1集" / "treatment.md").write_text(
            "# 第1集 分场\n\n场景1：内景·茶棚——日\n阿青擦杯子。\n",
            encoding="utf-8", newline="\n")
        info = collect(root)
        assert info["stages"][3]["done"] == 1, info["stages"][3]

        script = root / "04_剧本" / "第1集" / "剧本.md"
        script.write_text("# 第1集\n\n@阿青 推门进茶棚。\n\n@老周 抬头看他。\n",
                          encoding="utf-8", newline="\n")
        info = collect(root)
        sb_idx = [i for i, s in enumerate(info["stages"]) if s["key"] == "script"][0]
        assert info["stages"][sb_idx]["done"] == 1

        # 06 资产
        (root / "05_资产" / "阿青.png").write_bytes(b"")
        (root / "05_资产" / "老周.png").write_bytes(b"")
        info = collect(root)
        assert info["stages"][5]["status"] == "done", info["stages"][5]

        # 07 表演（可选段，写了就显示）
        (root / "06_表演" / "第1集" / "acting-v01.md").write_text(
            "# 第1集 表演\n\n@阿青：目标是想让对方先开口。\n",
            encoding="utf-8", newline="\n")
        info = collect(root)
        assert info["stages"][6]["status"] == "active", info["stages"][6]

        # 08 分镜 + 提示词
        sb = root / "07_分镜" / "第1集" / "sb.json"
        sb.write_text(json.dumps({
            "grid_layout": "3x3",
            "shots": [{"shot_number": str(i),
                       "prompt_text": f"中景，@阿青 与 @老周 对视，第{i}个机位，冷调侧光，无时间码，无字幕。"}
                      for i in range(1, 10)]
        }, ensure_ascii=False), encoding="utf-8", newline="\n")
        (root / "08_提示词" / "第1集" / "cinedance-v01.md").write_text(
            "# 第1集 提示词\n\n## 镜 1\n中景，@阿青 站在茶棚门口。\n",
            encoding="utf-8", newline="\n")
        info = collect(root)
        assert info["stages"][7]["done"] == 1, info["stages"][7]
        assert any("提示词稿" in s["detail"] for s in info["stages"] if s["key"] == "storyboard")

        assert run_check(root, episode=1)["ok"], "第一集可独立复查"
        pending = run_check(root)
        assert not pending["ok"] and pending["repair"]["items"][0]["rule"] == "S3", pending
        (root / "04_剧本" / "第2集" / "剧本.md").write_text(
            "# 第2集\n\n## 钩子\n@阿青 在茶棚门口看见了熟人。\n\n## 收尾\n@老周 把信放在桌上。\n",
            encoding="utf-8", newline="\n")
        res = run_check(root)
        assert res["ok"], json.dumps(res, ensure_ascii=False, indent=2)

        # 09 出片 + 改稿回流提示
        vid_dir = root / "07_分镜" / "第1集" / "视频段"
        vid_dir.mkdir(exist_ok=True)
        seg = vid_dir / "段01.mp4"
        seg.write_bytes(b"")
        old = float(int(datetime.now().timestamp())) - 3600
        os.utime(seg, (old, old))
        (root / "07_分镜" / "第1集" / "grid01_定稿.png").write_bytes(b"")
        info = collect(root)
        assert info["stages"][8]["done"] == 1, info["stages"][8]
        assert any("分镜最新改动" in w for w in info["warnings"]), info["warnings"]

        # 10 后期
        (root / "07_分镜" / "第1集" / "成片" / "第1集_成片.mp4").write_bytes(b"")
        info = collect(root)
        assert info["stages"][9]["done"] == 1, info["stages"][9]

        # 双轨就绪按集独立判（2026-12-06）：第1集两轨齐，第2集只有视频段
        # → 全局必须报「1/2 齐」，不能把集间数量相加后误报「双轨就绪」
        ep2 = root / "07_分镜" / "第2集" / "视频段"
        ep2.mkdir(parents=True, exist_ok=True)
        (ep2 / "段01.mp4").write_bytes(b"")
        info_dual = collect(root)
        d9 = info_dual["stages"][8]["detail"]
        assert "双轨就绪" not in d9, f"跨集串味：{d9}"
        assert "1/2 齐" in d9, d9
        assert "第2集缺成片" in d9, d9
        # 补齐第2集两轨 → 才报全就绪
        fd2 = root / "07_分镜" / "第2集" / "成片"
        fd2.mkdir(parents=True, exist_ok=True)
        (fd2 / "第2集_成片.mp4").write_bytes(b"")
        info_all = collect(root)
        assert "双轨就绪" in info_all["stages"][8]["detail"], info_all["stages"][8]

        html = render_board(info)
        assert "短剧工作室 · 测试短剧" in html
        assert html.count('class="st ') == 10, html.count('class="st ')
        assert "阶段 01" in html and "阶段 10" in html
        assert "<script" not in html.lower(), "看板不应引入脚本"
        assert "http://" not in html and "https://" not in html, "看板不应有外部请求"
        assert cmd_board(argparse.Namespace(root=str(root), out=None)) == 0
        board = root / "02_项目文档/.studio/board.html"
        assert board.is_file() and board.stat().st_size > 1000
        # XSS：标题里的尖括号必须被转义
        dirty = render_board({**info, "title": "<b>x</b>", "episodes_detail": []})
        assert "&lt;b&gt;x&lt;/b&gt;" in dirty and "<b>x</b>" not in dirty

    # ---- 单阶段跳做：不把焦点强行拉回最前面未完成段 ----
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "跳段项目"
        assert cmd_init(argparse.Namespace(root=str(root), title="跳段", episodes=1,
                                          aspect="9:16", model="seedance-2.5",
                                          form="drama", target=60)) == 0
        # 概念/角色/分场都没写，直接写了剧本与资产（单阶段模式）
        (root / "04_剧本" / "第1集" / "剧本.md").write_text(
            "# 第1集\n\n## 钩子\n她推开门。\n\n@阿青 站在门口。\n\n## 收尾\n脚步近了。\n",
            encoding="utf-8")
        (root / "05_资产" / "阿青.png").write_bytes(b"")
        info = collect(root)
        by_key = {s["key"]: s for s in info["stages"]}
        assert by_key["concept"]["status"] == "pending", by_key["concept"]
        assert by_key["script"]["status"] == "done", by_key["script"]
        # 焦点应落在 08（下游未开工的第一段），而不是 01
        assert info["next"]["key"] == "storyboard", info["next"]

    # ---- 异常时间戳不报假警 ----
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "时间戳项目"
        assert cmd_init(argparse.Namespace(root=str(root), title="时间戳", episodes=1,
                                          aspect="9:16", model="seedance-2.5",
                                          form="drama", target=60)) == 0
        odd = root / "07_分镜" / "第1集" / "成片" / "第1集.mp4"
        odd.write_bytes(b"")
        os.utime(odd, (1000, 1000))
        assert "1970" not in " ".join(collect(root)["warnings"])

    # ---- 旧 v2 布局兼容 ----
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "旧布局项目"
        (root / "第1集" / "分镜" / "视频段").mkdir(parents=True)
        (root / "第1集" / "成片").mkdir(parents=True)
        (root / "素材").mkdir()
        (root / STUDIO_NAME).write_text(json.dumps(
            {"schema": 2, "form": "drama", "title": "旧布局", "episodes": 1},
            ensure_ascii=False), encoding="utf-8")
        (root / "第1集" / "剧本.md").write_text(
            "# 第1集\n\n@阿青 推门。\n\n@老周 抬头。\n", encoding="utf-8")
        (root / "素材" / "阿青.png").write_bytes(b"")
        (root / "第1集" / "分镜" / "sb.json").write_text(json.dumps({
            "grid_layout": "3x3",
            "shots": [{"shot_number": str(i),
                       "prompt_text": f"中景，@阿青 与 @老周 对视，第{i}个机位，冷调侧光，无时间码，无字幕。"}
                      for i in range(1, 10)]
        }, ensure_ascii=False), encoding="utf-8")
        (root / "第1集" / "分镜" / "视频段" / "段01.mp4").write_bytes(b"")

        info = collect(root)
        assert info["layout"] == "v2", info["layout"]
        assert len(info["stages"]) == 10
        # v2 没有上游创作段：标记为可跳过而不是 pending
        assert info["stages"][0]["status"] == "skip", info["stages"][0]
        assert info["stages"][3]["status"] == "skip", info["stages"][3]
        # 但剧本、资产、分镜、出片照常识别
        by_key = {s["key"]: s for s in info["stages"]}
        assert by_key["script"]["done"] == 1, by_key["script"]
        assert by_key["assets"]["status"] == "done", by_key["assets"]
        assert by_key["storyboard"]["done"] == 1, by_key["storyboard"]
        assert by_key["video"]["status"] == "done", by_key["video"]
        assert info["next"]["key"] == "post", info["next"]

    # ---- 短视频形态 ----
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "一条短片"
        args = argparse.Namespace(root=str(root), title="一条短片", episodes=1,
                                  aspect="9:16", model="seedance-2.5", form="short",
                                  target=45)
        assert cmd_init(args) == 0
        # 短视频独立 7 目录骨架（2026-12-06 完全隔离）：与短剧 11 目录零重名
        for d in SHORT_TOP_DIRS:
            assert (root / d).is_dir(), d
        assert (root / "03_脚本" / "脚本.md").is_file()
        # 资产目录必须叫 01_资产（2026-12-06 用户要求改名，不是 01_素材）
        assert (root / "01_资产").is_dir(), "短视频资产目录应为 01_资产/"
        assert not (root / "01_素材").exists(), "旧名 01_素材 不该再出现"
        assert not (root / "07_分镜").exists(), "短视频不该有短剧的 07_分镜/"
        assert not (root / "04_剧本").exists(), "短视频不该有短剧的 04_剧本/"
        # 顶层目录名与短剧零交集
        short_names = {p.name for p in root.iterdir() if p.is_dir()}
        overlap = short_names & set(DRAMA_TOP_DIRS)
        assert not overlap, f"两形态目录重名：{overlap}"
        # 短视频同样只保留空目录。
        key_dir = root / LAYOUT_SHORT["keys"]
        assert key_dir.is_dir(), "短视频形态缺 07_云端AI key/"
        n_keys = len(list(key_dir.glob("api_key_*.txt")))
        assert n_keys == 0, f"不应自动创建 Key 文件，实际 {n_keys}"
        # 无 studio.json 时仅凭目录名也要判出 short（完全隔离的核心指标）
        assert detect_form_by_dirs(root) == "short", detect_form_by_dirs(root)

        info = collect(root)
        assert info["form"] == "short"
        assert info["stages"][4]["name"] == "脚本台", info["stages"][4]
        assert info["stages"][9]["name"] == "发布台", info["stages"][9]

        # 双轨审核进度（2026-12-06）：空项目应显示「本片皆缺」
        assert "本片皆缺" in info["stages"][8]["detail"], info["stages"][8]
        # 只有逐段：应报「本片缺成片」，不能说就绪
        vd = root / LAYOUT_SHORT["shots"] / "视频段"
        fd = root / LAYOUT_SHORT["shots"] / "成片"
        vd.mkdir(parents=True, exist_ok=True)
        fd.mkdir(parents=True, exist_ok=True)
        (vd / "段01.mp4").write_bytes(b"x")
        info_seg = collect(root)
        assert "本片缺成片" in info_seg["stages"][8]["detail"], info_seg["stages"][8]
        assert "双轨就绪" not in info_seg["stages"][8]["detail"]
        # 两轨齐 → 就绪
        (fd / "本片_成片.mp4").write_bytes(b"x")
        info2 = collect(root)
        assert "双轨就绪" in info2["stages"][8]["detail"], info2["stages"][8]
        assert info["stages"][4]["status"] == "pending"

        (root / LAYOUT_SHORT["script"] / "脚本.md").write_text("""# 短片

## 钩子
她把最后一枚硬币投进了自动售货机。

## 口播
""" + "字" * 190 + """

## 分镜
| 时间 | 画面 |
|---|---|
| 0-3s | 硬币落下的特写 |
| 3-10s | 售货机灯光亮起 |
| 10-20s | 她伸手取出东西 |
| 20-32s | 她转身走进雨里 |
| 32-45s | 空镜头，机器灯灭 |

## 封面文案
一枚硬币
## 话题标签
#城市 #短片
## 评论区引导
你最后一次投币是什么时候
""", encoding="utf-8", newline="\n")
        (root / LAYOUT_SHORT["assets"] / "硬币.png").write_bytes(b"")
        info = collect(root)
        by_key = {s["key"]: s for s in info["stages"]}
        assert by_key["script"]["done"] == 1, by_key["script"]
        assert by_key["assets"]["status"] == "done", by_key["assets"]
        assert by_key["storyboard"]["done"] == 1, by_key["storyboard"]

        # 发布台：只有成片没有发布包 -> 不算完成
        shots = root / LAYOUT_SHORT["shots"]
        conflict = shots / "成片" / "成片.mp4"
        conflict.write_bytes(b"other")
        assert collect(root)["episodes_detail"][0]["final"] == 0, "有多个候选时不得猜测整片"
        conflict.unlink()
        info = collect(root)
        by_key = {s["key"]: s for s in info["stages"]}
        assert by_key["post"]["done"] == 0, by_key["post"]
        assert "候选" in by_key["post"]["detail"]
        (root / LAYOUT_SHORT["publish"] / "文案.md").write_text("发布", encoding="utf-8")
        assert collect(root)["stages"][9]["done"] == 0, "工程候选不能当成主交付"
        (fd / "本片_成片.mp4").rename(root / LAYOUT_SHORT["final"] / "本片.mp4")
        info = collect(root)
        by_key = {s["key"]: s for s in info["stages"]}
        assert by_key["post"]["done"] == 1, by_key["post"]

        # check 串起 short_plan
        res = run_check(root)
        names = [r["name"] for r in res["results"]]
        assert any("short_plan" in n for n in names), names
        assert res["ok"], json.dumps(res, ensure_ascii=False, indent=2)

        # 超预算口播 -> 门禁失败
        (root / LAYOUT_SHORT["script"] / "脚本.md").write_text(
            (root / LAYOUT_SHORT["script"] / "脚本.md").read_text(encoding="utf-8").replace("字" * 190, "字" * 400),
            encoding="utf-8", newline="\n")
        res = run_check(root)
        assert not res["ok"], "超预算口播应让门禁失败"

        html = render_board(collect(root))
        assert "短视频工作室" in html
        assert "单条明细" in html and "发布包" in html
        assert html.count('class="st ') == 10

    # 成本视图：无台账不显示，有台账显示已花与浪费
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "成本项目"
        assert cmd_init(argparse.Namespace(root=str(root), title="成本", episodes=1,
                                          aspect="9:16", model="seedance-2.5",
                                          form="drama", target=60)) == 0
        info = collect(root)
        assert info["cost"] is None, "无台账时 cost 应为 None"

        sys.path.insert(0, str(HERE))
        from task_ledger import cmd_submit, cmd_result, ledger_path
        cmd_submit(argparse.Namespace(root=str(root), unit="第1集", shot="组01",
                                     prompt_sha="abc", model="seedance-2.5",
                                     est_credits=130, note=None, force=False))
        cmd_result(argparse.Namespace(root=str(root), unit="第1集", shot="组01",
                                     status="failed", actual_credits=130,
                                     artifact=None, note="审核"))
        cmd_submit(argparse.Namespace(root=str(root), unit="第1集", shot="组01",
                                     prompt_sha="abc", model="seedance-2.5",
                                     est_credits=130, note=None, force=False))
        cmd_result(argparse.Namespace(root=str(root), unit="第1集", shot="组01",
                                     status="success", actual_credits=130,
                                     artifact="段01.mp4", note=None))
        info = collect(root)
        c = info["cost"]
        assert c and c["spent"] == 130 and c["wasted"] == 130, c
        assert c["waste_ratio"] == 1.0, c
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            print_status(info)
        out = buf.getvalue()
        assert c["total_credits"] == 260 and c["waste_share"] == 0.5, c
        assert "成本：合计 260 分 · 成功 130 分" in out, out
        assert "失败重抽 130 分" in out, out
        assert "超过 10% 重生预算" in out, out
        assert ledger_path(root).is_file()

    # 影响面：--impact 查询 + 派生索引过期告警
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "影响面项目"
        assert cmd_init(argparse.Namespace(root=str(root), title="影响面", episodes=1,
                                          aspect="9:16", model="seedance-2.5",
                                          form="drama", target=60)) == 0
        (root / LAYOUT_V3["assets"] / "阿青.png").write_bytes(b"")
        (root / LAYOUT_V3["script"] / "第1集" / "剧本.md").write_text(
            "# 第1集\n\n## 钩子\n她推开门，屋里空无一人。\n\n@阿青\n\n## 收尾\n"
            "门外传来脚步。\n", encoding="utf-8")
        ep = root / "07_分镜" / "第1集"
        (ep / "视频段").mkdir(parents=True, exist_ok=True)
        (ep / "sb.json").write_text(json.dumps({"shots": [
            {"shot_number": "组01",
             "prompt_text": "中景，@阿青 站在门口。无时间码，无字幕。"}]},
            ensure_ascii=False), encoding="utf-8")
        (ep / "视频段" / "段01.mp4").write_bytes(b"")
        # manifest 的文件名相对分镜目录解析，故段文件也放一份在分镜目录下
        (ep / "组01.mp4").write_bytes(b"")

        sys.path.insert(0, str(HERE))
        from impact_graph import build as ig_build
        ig_build(root)

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cmd_status(argparse.Namespace(root=str(root), json=False, impact="@阿青"))
        assert rc == 0, rc
        out = buf.getvalue()
        assert "@阿青" in out and "1 镜" in out, out

        # 未找到的引用返回 1
        with contextlib.redirect_stdout(io.StringIO()):
            rc = cmd_status(argparse.Namespace(root=str(root), json=False, impact="@不存在"))
        assert rc == 1, rc

        # 派生索引过期：改分镜不改索引 → check 给警告但不失败
        seg = ep / "sb.json"
        seg.write_text(json.dumps({"shots": [
            {"shot_number": "组01",
             "prompt_text": "中景，@阿青 站在门口，冷光。无时间码，无字幕。"}]},
            ensure_ascii=False), encoding="utf-8")
        future = seg.stat().st_mtime + 10
        os.utime(seg, (future, future))
        res = run_check(root)
        assert res["warnings"], "改分镜后应报 _impact.json 过期"
        assert any("_impact.json 已过期" in w for w in res["warnings"]), res["warnings"]
        assert res["ok"], ("过期是警告，不应让 check 失败：" +
                           json.dumps([r["name"] for r in res["results"] if not r["ok"]],
                                      ensure_ascii=False))

    # 原著索引：init --novel 建索引 + status 提示未分析章节 + 审查软提示
    with tempfile.TemporaryDirectory() as tmp:
        novel = Path(tmp) / "原著.txt"
        novel.write_text("".join(
            f"第{i}章 标题{i}\n\n他推开门，屋里空无一人。桌上放着一封信。\n\n"
            for i in range(1, 6)), encoding="utf-8", newline="\n")
        root = Path(tmp) / "原著项目"
        assert cmd_init(argparse.Namespace(root=str(root), title="原著", episodes=2,
                                          aspect="9:16", model="seedance-2.5",
                                          form="drama", target=60,
                                          novel=str(novel))) == 0
        idx = root / "02_项目文档/_novel/index.json"
        assert idx.is_file(), "init --novel 应建索引"
        data = json.loads(idx.read_text(encoding="utf-8"))
        assert data["chapter_count"] == 5, data["chapter_count"]

        # status：有产物但无审查记录 → 软提示；未分析章节 → 提示
        (root / LAYOUT_V3["assets"] / "阿青.png").write_bytes(b"")
        data["unread"] = [4, 5]
        data["read_range"] = "第1-3章"
        idx.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            print_status(collect(root))
        out = buf.getvalue()
        assert "审查：本集尚无审查记录" in out, out
        assert "尚有 2 章未分析" in out, out

        # 有审查记录后不该再提示
        (root / "02_项目文档/_reviews").mkdir()
        (root / "02_项目文档/_reviews" / "第1集.md").write_text("# 审查记录\n", encoding="utf-8")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            print_status(collect(root))
        assert "尚无审查记录" not in buf.getvalue(), buf.getvalue()

        # --json 可序列化不变量：collect() 全字段必须能 json.dumps（Path 漏转即在此炸）
        for label, proj in (("v3", root), ("demo-v3", Path(HERE).parent / "examples" / "demo-v3")):
            if not proj.is_dir():
                continue
            try:
                json.dumps(collect(proj), ensure_ascii=False)
            except TypeError as e:
                raise AssertionError(f"collect({label}) 结果不可 JSON 序列化：{e}") from e

        # ---- 三形态（2026-12-06）----
        # ① 复刻形态：目录结构完全不同，须被 detect_replica 认出来
        rep = Path(tmp) / "复刻项目"
        (rep / "00_输入").mkdir(parents=True)
        (rep / "01_切片").mkdir()
        (rep / "02_提示词").mkdir()
        (rep / "03_一采").mkdir()
        (rep / "04_审核").mkdir()
        (rep / "06_二采" / "批次").mkdir(parents=True)
        assert detect_replica(rep), "复刻目录应被识别"
        # 普通七目录项目不应被误判为复刻
        assert not detect_replica(root), "七目录项目不应被误判为复刻"

        # ①b 配置优先于目录启发式（2026-12-06 修）：drama 项目里误丢进复刻标志物
        # （00_输入/ + project.json）时，仍必须按 studio.json 的 form=drama 读十段，
        # 不能被 detect_replica 整段改判成复刻七步视图
        polluted = Path(tmp) / "被污染短剧"
        cmd_init(argparse.Namespace(root=str(polluted), episodes=1, title="污染测试",
                                    aspect="9:16", model="seedance-2.5",
                                    form=None, target=45, novel=None))
        assert (polluted / "02_项目文档" / STUDIO_NAME).is_file()
        (polluted / "00_输入").mkdir(exist_ok=True)
        (polluted / "project.json").write_text("{}", encoding="utf-8")
        assert detect_replica(polluted), "构造应满足启发式条件"
        info_pol = collect(polluted)
        assert info_pol["form"] == "drama", f"配置被目录启发式覆盖：{info_pol['form']}"
        assert "stages" in info_pol and len(info_pol["stages"]) == 10, info_pol.get("form")
        # 反过来：没有 studio.json 的纯复刻目录仍按启发式认成 replica
        info_rep2 = collect(rep)
        assert info_rep2["form"] == "replica", "无配置时才该走启发式"

        # ② 复刻进度：空项目 → 7 步全未做
        info_rep = collect(rep)
        assert info_rep["form"] == "replica", info_rep["form"]
        assert info_rep["total"] == 7, info_rep["total"]
        assert info_rep["done"] == 0, info_rep["done"]
        assert info_rep["next"]["key"] == "cuts", info_rep["next"]

        # ③ 逐级推进：切 3 片 + 审核 + 3 份提示词 → 前两步完成
        for i in (1, 2, 3):
            (rep / "01_切片" / f"{i}.mp4").write_bytes(b"x")
            (rep / "02_提示词" / f"{i}.txt").write_text("subject_definitions:\n", encoding="utf-8")
        (rep / "01_切片" / "切片审核.html").write_text("<html></html>", encoding="utf-8")
        info_rep = collect(rep)
        steps = {s["key"]: s for s in info_rep["steps"]}
        assert not steps["cuts"]["done"], "审核页不能代替确认"
        (rep / "project.json").write_text('{"cuts_reviewed":true}', encoding="utf-8")
        info_rep = collect(rep)
        assert info_rep["steps"][0]["done"]
        assert steps["prompts"]["done"] is True, steps["prompts"]
        assert steps["pass1"]["done"] is False, steps["pass1"]
        assert info_rep["next"]["key"] == "pass1", info_rep["next"]

        # ④ 一采齐了但没接缝 → 卡在 assemble1（第 4 步不能跳）
        for i in (1, 2, 3):
            (rep / "03_一采" / f"{i}.mp4").write_bytes(b"x")
        info_rep = collect(rep)
        assert {s["key"]: s for s in info_rep["steps"]}["pass1"]["done"] is True
        assert info_rep["next"]["key"] == "assemble1", info_rep["next"]

        # ⑤ 接缝成片 + 双轨审核页 + status=stage1_approved → 第 4/5 步完成
        (rep / "04_审核" / "一采成片.mp4").write_bytes(b"x")
        (rep / "04_审核" / "双轨审核.html").write_text("<html></html>", encoding="utf-8")
        (rep / "project.json").write_text(
            json.dumps({"id": "abc123def", "cuts_reviewed": True, "status": "stage1_approved",
                        "source": "原片.mp4"}, ensure_ascii=False), encoding="utf-8")
        info_rep = collect(rep)
        steps = {s["key"]: s for s in info_rep["steps"]}
        assert steps["assemble1"]["done"] is True, steps["assemble1"]
        assert steps["dualtrack"]["done"] is True, steps["dualtrack"]
        assert info_rep["next"]["key"] == "pass2", info_rep["next"]

        # ⑥ 双轨审核页在但 status 未 approve → 第 5 步不算完成（不能只靠文件在）
        (rep / "project.json").write_text(
            json.dumps({"id": "abc123def", "status": "stage1_running",
                        "source": "原片.mp4"}, ensure_ascii=False), encoding="utf-8")
        info_rep = collect(rep)
        assert {s["key"]: s for s in info_rep["steps"]}["dualtrack"]["done"] is False, \
            "status 未 approved 时双轨审核不应算完成"

        # ⑦ 复刻 collect 结果必须可 JSON 序列化
        try:
            json.dumps(info_rep, ensure_ascii=False)
        except TypeError as e:
            raise AssertionError(f"复刻 collect 不可序列化：{e}") from e

        # ⑧ init --form replica 只给引导，不建七目录
        rep2 = Path(tmp) / "复刻引导"
        rc = cmd_init(argparse.Namespace(root=str(rep2), title="t", episodes=1,
                                        aspect="9:16", model="m",
                                        form="replica", target=60, novel=""))
        assert rc == 0, rc
        assert not (rep2 / "02_项目文档").exists(), "replica init 不应建七目录"

        # ⑨ check 对复刻项目不应给「先到分镜台」的十段提示
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cmd_check(argparse.Namespace(root=str(rep), json=False))
        out = buf.getvalue()
        assert "视频复刻项目" in out, out
        assert "分镜台" not in out, f"复刻项目不应提示分镜台：{out}"

        # ⑩ 二采段数不能把 批次/二采成片.mp4 算成一段
        for i in (1, 2, 3):
            (rep / "06_二采" / f"{i}.mp4").write_bytes(b"x")
        (rep / "06_二采" / "批次" / "二采成片.mp4").write_bytes(b"x")
        info_rep = collect(rep)
        p2 = next(s for s in info_rep["steps"] if s["key"] == "pass2")
        assert "3 段" in p2["detail"], f"二采段数应排除成片，实际：{p2['detail']}"

        # ⑪ 二采接缝两处合法位置都要认（2026-12-06 实测修）
        #    本地 stage2-local --assemble-only 落在 06_二采/二采成片.mp4；
        #    云端 stage2-run 落在 06_二采/批次/二采成片.mp4。原实现只认后者。
        asm2_local = next(s for s in info_rep["steps"] if s["key"] == "assemble2")
        assert asm2_local["done"], f"批次/ 下的成片应被认出：{asm2_local}"
        (rep / "06_二采" / "批次" / "二采成片.mp4").unlink()
        (rep / "06_二采" / "二采成片.mp4").write_bytes(b"x")
        info_rep2 = collect(rep)
        asm2_root = next(s for s in info_rep2["steps"] if s["key"] == "assemble2")
        assert asm2_root["done"], f"根级的二采成片也要认：{asm2_root}"

        # ⑫ 切镜段数以 cuts.json 为准，source24.mp4 中间片不算段
        cj = rep / "01_切片" / "cuts.json"
        (rep / "01_切片" / "1.mp4").write_bytes(b"x")
        (rep / "01_切片" / "source24.mp4").write_bytes(b"x")
        cj.write_text(json.dumps({"segments": [
            {"label": "1", "path": str(rep / "01_切片" / "1.mp4")}]},
            ensure_ascii=False), encoding="utf-8")
        info_cut = collect(rep)
        cuts_step = next(s for s in info_cut["steps"] if s["key"] == "cuts")
        assert cuts_step["detail"].startswith("1 片"), \
            f"cuts.json 只声明 1 段，中间片不该计数：{cuts_step['detail']}"

    print("studio selftest: OK（十段路由 + 七目录 + v2 布局兼容 + 单阶段跳做 + 短视频 + "
          "口播预算 + 成本视图 + 影响面 + 原著索引/审查提示）")
    return 0


def main():
    ap = argparse.ArgumentParser(description="短剧工作室总控：十段路由进度、门禁与改稿影响")
    ap.add_argument("--selftest", action="store_true", help="自检")
    sub = ap.add_subparsers(dest="cmd")

    route = sub.add_parser("route", help="按需求和已有项目只读分流，返回 JSON")
    route.add_argument("request")
    route.add_argument("--root", type=Path, help="实际作品目录，勿传技能仓库")
    route.add_argument("--json", action="store_true", help="默认即为 JSON")
    prepare = sub.add_parser("prepare", help="先备齐空文件夹，再给出素材投放指引")
    prepare.add_argument("root", help="用户指定的新路径或空作品文件夹")
    prepare.add_argument("--form", choices=("short", "drama"), required=True)
    prepare.add_argument("--profile", choices=("commerce",), help="单条带货视频")
    prepare.add_argument("--episodes", type=int, help="短剧总集数，未确认时先备第 1 集")
    prepare.add_argument("--target", type=float, help="已知的短片目标秒数")
    prepare.add_argument("--materials", choices=("ready", "none", "provided"),
                         help="用户回应后核对目录：已放好、暂无素材、只用已给内容")
    prepare.add_argument("--json", action="store_true")
    p_init = sub.add_parser("init", help="初始化工作室项目")
    p_init.add_argument("root")
    p_init.add_argument("--from-prepared", action="store_true", help="仅接续核对过的投放目录，路径失效时禁止另建")
    p_init.add_argument("--materials", choices=("ready", "none", "provided"), help="沿用 prepare 的收件范围")
    p_init.add_argument("--intake-id", help="prepare 核对后的本次投放版本")
    p_init.add_argument("--title", default="")
    p_init.add_argument("--episodes", type=int, default=1)
    p_init.add_argument("--aspect", default="9:16")
    p_init.add_argument("--model", default="seedance-2.5")
    p_init.add_argument("--profile", choices=("commerce",), help="仅独立目录 short 工程的电商带货模式")
    p_init.add_argument("--form", choices=FORMS, default="drama",
                        help="drama=多集短剧（默认）/ short=单条短视频 / "
                             "replica=视频复刻（只给引导，目录由外部技能建）")
    p_init.add_argument("--target", type=float, default=60,
                        help="短片目标时长（秒），仅 --form short 使用")
    p_init.add_argument("--novel", default="",
                        help="原著 txt 路径：初始化时顺带建结构索引（_novel/index.json）")

    files = sub.add_parser("files", help="只读盘点散落、重复与冲突文件，给出归类计划")
    files.add_argument("root")
    files.add_argument("--json", action="store_true")
    files.add_argument("--refs", action="store_true", help="逐项核对当前与历史文件引用")
    files.add_argument("--apply", action="store_true", help="执行可安全归类项，保留重复件与移动记录")

    keys = sub.add_parser("keys", help="仅按需补齐云端服务的四个空占位文件")
    keys.add_argument("root")

    archive = sub.add_parser("archive", help="整项目原位封存或隔离废弃文件。默认只预览")
    archive.add_argument("root")
    operation = archive.add_mutually_exclusive_group(required=True)
    operation.add_argument("--project", action="store_true", help="封存项目，保留原目录及审核链接")
    operation.add_argument("--isolate", action="append", metavar="旧版相对路径", help="隔离已退役的旧版本，可重复指定")
    operation.add_argument("--locate", action="append", metavar="原路径=现路径", help="按旧回执核实并补录已手动移入废弃区的版本，可重复指定")
    operation.add_argument("--file", action="append", help="项目内废弃文件的相对路径，可重复指定")
    operation.add_argument("--list", action="store_true", help="查看归档批次")
    operation.add_argument("--verify", metavar="ID", help="核验批次文件和摘要")
    operation.add_argument("--restore", metavar="ID", help="恢复本批次，拒绝覆盖同名文件")
    archive.add_argument("--reason", default="", help="简短归档原因，请勿填写凭证")
    archive.add_argument("--apply", action="store_true", help="核对范围后执行本次归档或恢复")
    archive.add_argument("--json", action="store_true")

    p_status = sub.add_parser("status", help="查看制作进度与当前阶段")
    p_status.add_argument("root")
    p_status.add_argument("--json", action="store_true")
    p_status.add_argument("--brief", action="store_true", help="只看下一步、位置和可执行命令")
    focus = p_status.add_mutually_exclusive_group()
    focus.add_argument("--episode", type=int, help="定位到短剧的指定集")
    focus.add_argument("--impact", default="", help="查改稿影响面（需先 impact_graph build）")

    p_check = sub.add_parser("check", help="跑分镜、引用、清单、场景板与短端口播预算机检")
    p_check.add_argument("root")
    p_check.add_argument("--json", action="store_true")
    p_check.add_argument("--brief", action="store_true", help="优先列失败位置和复查命令，省略通过项")
    p_check.add_argument("--episode", type=int, help="只查指定集的稿件和清单，保留全局引用、连续性及回执检查")
    p_check.add_argument("--incremental", action="store_true",
                         help="在 .studio 下缓存可复用的成功检查，默认只读全量检查")
    p_check.add_argument("--require-review", action="store_true",
                         help="定稿前要求逐镜视觉验收通过，连同生成输入一起核对，不复用缓存")
    p_check.add_argument("--media-report", action="append", default=[],
                         help="复核关联当前生成回执的实片报告 SHA-256，可重复，不重新推理")
    p_check.add_argument("--jobs", type=int, choices=range(1, 9), default=4,
                         help="只读机检并发数，默认 4，设为 1 串行执行")

    p_board = sub.add_parser("board", help="生成单文件 HTML 工作室看板")
    p_board.add_argument("root")
    p_board.add_argument("--out", default=None, help="输出路径（短视频默认 02_项目/.studio/board.html，短剧默认 02_项目文档/.studio/board.html，旧项目沿用原位）")
    p_board.add_argument("--check", action="store_true", help="附本次全量检查结果，失败仍生成看板并退出 1")
    p_board.add_argument("--require-review", action="store_true", help="生成看板并检查逐镜验收，包含 --check")

    sub.add_parser("selftest", help="自检")

    args = ap.parse_args()
    if args.selftest:
        sys.exit(selftest())
    if args.cmd == "route":
        result = route_request(args.request, args.root)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        sys.exit(0 if result["action"] in ("route", "skip") else 2)
    handlers = {"prepare": cmd_prepare, "init": cmd_init, "status": cmd_status, "check": cmd_check,
                "board": cmd_board, "files": cmd_files, "keys": cmd_keys, "archive": cmd_archive}
    if args.cmd in handlers:
        try:
            sys.exit(handlers[args.cmd](args))
        except (ValueError, OSError) as exc:
            sys.exit(usage_error(args, str(exc)))
    if args.cmd == "selftest":
        sys.exit(selftest())
    ap.print_help()
    sys.exit(2)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
