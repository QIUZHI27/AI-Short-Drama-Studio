#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""短剧工作室总控（ai-short-drama-studio 技能 v3.0.0）。

十段弹性路由：01 概念 → 02 角色 → 03 世界观 → 04 分场 → 05 剧本融合
→ 06 资产 → 07 表演 → 08 分镜提示词 → 09 出片 → 10 后期发布。
每段可单独进入（单阶段模式），也可顺序推进（全流程模式）；上游改动
只把下游标为可能过期，不自动重写。

用法:
    python studio.py init <项目目录> [--title 标题] [--episodes N] [--aspect 9:16] [--model seedance-2.5]
    python studio.py status <项目目录> [--json] [--impact @素材名]
    python studio.py check <项目目录> [--jobs 1..8] [--incremental] [--require-review] [--json]
    python studio.py board <项目目录> [--out 看板.html]
    python studio.py selftest

项目结构（新七目录用中文名；旧英文名与旧多集目录仍可读）:
    <项目>/
      studio.json              项目配置（仅手填项，进度实时扫盘）
      项目文档/                brief.md / project-status.md / routing.md / history/
      原始素材投放区/                  用户上传资料登记
      故事/                    synopsis.md / characters.md / worldbuilding.md / 第N集/treatment.md
      剧本/第N集/剧本.md
      资产/                    角色/场景/道具参考图，文件名 = @引用名（根级全剧共用）
      表演/第N集/              acting-vNN.md
      分镜/第N集/              sb.json / 定稿图 / _manifest.json / 视频段/ / 成片/
      提示词/第N集/            cinedance-vNN.md
      场景板/                  场景单数据与图

布局兼容（ponytail: 老项目不迁移，扫盘时自动判别；当最后一个 v2 项目迁走后
可删 detect_layout 的 v2 分支）:
    <项目>/第N集/{剧本.md,分镜/,成片/} + 素材/ + 场景板/

英文名兼容（2026-12-05 中文目录改造）：LAYOUT_V3_EN 为旧名映射，磁盘上存在
英文目录时自动使用英文名，新建项目一律用中文名。

退出码: 0=正常/检查通过, 1=检查有失败, 2=用法/路径错误
"""
import argparse
import contextlib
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
    from .state_io import file_revision, strict_json, write_json
else:
    from state_io import file_revision, strict_json, write_json

HERE = Path(__file__).resolve().parent
STUDIO_NAME = "studio.json"
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
SB_EXTS = {".json"}
# 分镜目录里的非分镜 JSON：账本/清单/派生索引都不当分镜校验（2026-12-06）
NON_STORYBOARD_JSON = {"studio.json", "_manifest.json", "_ledger.json", "_impact.json", "_inputs.json",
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
    "project": "02_项目文档",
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
# 6 目录，与短剧的 11 个顶层目录**零重名**——脚本仅凭目录名即可判形态，
# 不再依赖 studio.json 的 form 字段。单条交付只保留真正用得上的层：
# 脚本.md 自带分镜表，故无独立「故事/表演/场景板/提示词」层。
LAYOUT_SHORT = {
    "project": "02_项目",
    "inbox": "01_资产",
    # 以下四项是「阶段键 → 落点」的别名，不额外建目录：
    # 短视频无独立故事/表演/场景板/提示词层——故事并进项目文档，表演并进脚本，
    # 提示词直接写在脚本的分镜表里。故这些键指向 __none__（不存在的目录），
    # 让下游扫盘自然扫到空，而不是误把脚本.md 当提示词稿。
    "story": "02_项目",
    "script": "03_脚本",
    "assets": "01_资产",
    "performance": "02_项目",
    "shots": "04_分镜",
    "prompts": "__none__",
    "plates": "__none__",
    "publish": "05_发布",
    "keys": "06_云端AI key",
}
# 短视频形态真正要建的目录（别名项不重复建）
SHORT_TOP_DIRS = ("01_资产", "02_项目", "03_脚本", "04_分镜", "05_发布", "06_云端AI key")
# 短剧形态顶层目录（含发布与 Key）
DRAMA_TOP_DIRS = ("01_原始素材投放区", "02_项目文档", "03_故事", "04_剧本", "05_资产",
                  "06_表演", "07_分镜", "08_提示词", "09_场景板", "10_发布", "11_云端AI key")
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
        return dict(LAYOUT_SHORT)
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
            "project": root / "02_项目文档" if (root / "02_项目文档").is_dir() else root / "02_项目文档",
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
                     "script": sp / SCRIPT_NAMES["short"],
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
    f = root / STUDIO_NAME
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
    if cfg.get("profile") == "commerce" and cfg["form"] != "short":
        raise ConfigError("commerce 仅用于单条短视频，不能覆盖短剧或复刻")
    if os.path.lexists(root / "02_项目/commerce") and cfg.get("profile") != "commerce":
        raise ConfigError("发现带货计划但 studio.json 未标明 profile=commerce，请先核对工程配置")
    if not cfg.get("title"):
        cfg["title"] = root.name
    return cfg


def save_config(root: Path, cfg: dict):
    f = root / STUDIO_NAME
    write_json(f, cfg)
    return f


def script_ready(p: Path):
    if not p.is_file():
        return False
    try:
        text = p.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    body = [ln for ln in text.splitlines() if ln.strip()]
    return len(body) >= 3 and "（本集剧本：" not in text


def list_files(d: Path, exts):
    if not d.is_dir():
        return []
    return [p for p in d.rglob("*") if p.is_file() and p.suffix.lower() in exts]


def storyboard_jsons(shots: Path):
    """分镜 JSON：v3 在 05_shots/第N集/，v2 在 第N集/分镜/。传目录即可。"""
    return sorted(p for p in shots.glob("*.json")
                  if p.name not in NON_STORYBOARD_JSON and p.is_file())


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


def short_storyboard_root(root: Path, cfg=None):
    """短视频：分镜目录直接挂在项目根或分镜目录，且分镜表通常写在 脚本.md 里。"""
    out = []
    dirs = []
    if detect_layout(root, cfg) == "v3":
        dirs.append(root / resolve_layout(root, cfg)["shots"])
    else:
        dirs.append(root / "07_分镜")  # v2 老结构回退
    for d in dirs:
        if d.is_dir():
            out += storyboard_jsons(d)
            out += sorted(d.glob("*.md"))
    script = root / SCRIPT_NAMES["short"]
    if not script.is_file() and detect_layout(root, cfg) == "v3":
        script = root / resolve_layout(root, cfg)["script"] / SCRIPT_NAMES["short"]
    if script.is_file():
        try:
            text = script.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            text = ""
        # 脚本里出现分镜表即视为分镜已产出（2026-12-06 放宽）：
        # 原来只认「数字-数字」的时间区间，但「4 镜 × 每镜 4 shot」这类表首列是镜号，
        # 时间在单独的 actual 秒 列里，永远匹配不到。改为认表格结构 + 分镜相关标题。
        has_table = bool(re.search(r"^\|.+\|$", text, re.M))
        has_sb_head = bool(re.search(r"#{2,4}\s*.*(镜头切分|分镜表|分镜清单|镜头表)", text))
        if (has_table and has_sb_head) or ("|" in text and _has_prompt_table(script)):
            out.append(script)
        elif re.search(r"\|\s*\d+(?:\.\d+)?\s*[-–~至]\s*\d+", text):
            # 兼容旧格式：时间轴式分镜表（首列是时间区间）
            out.append(script)
    return out


def video_segments(shots: Path):
    for d in (shots / "视频段", shots / "分镜" / "视频段"):
        if d.is_dir():
            vids = list_files(d, VIDEO_EXTS)
            if vids:
                return vids
    return []


def final_videos(shots: Path):
    for d in (shots / "成片", shots / "分镜" / "成片"):
        if d.is_dir():
            vids = [p for p in d.glob("*") if p.is_file() and p.suffix.lower() in VIDEO_EXTS]
            if vids:
                return vids
    return []


def newest(dirs):
    ts = []
    for d in dirs:
        if d.is_dir():
            ts += [p.stat().st_mtime for p in d.rglob("*") if p.is_file()]
    return max(ts) if ts else None


def oldest(dirs):
    ts = []
    for d in dirs:
        if d.is_dir():
            ts += [p.stat().st_mtime for p in d.rglob("*") if p.is_file()]
    return min(ts) if ts else None


def fmt_time(ts):
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else ""


def publish_files(root: Path, cfg=None):
    """发布包文件：按实际布局取目录（短视频 05_发布 / 短剧 10_发布 / v2 发布）。"""
    names = resolve_layout(root, cfg or {})
    cands = [names.get("publish"), "10_发布", "发布"]
    for name in cands:
        if not name:
            continue
        d = root / name
        if d.is_dir():
            return [p for p in d.rglob("*") if p.is_file()]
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


def collect_replica(root: Path):
    """复刻形态的进度采集：七步各判存在性，不读执行器内部状态。

    只做治理层识别——切片质量、一采像不像、接缝好不好都不在这里判，
    那些归外部技能与人工审核。本函数只回答「七步走到哪一步了」。
    """
    proj = root / "project.json"
    meta = {}
    if proj.is_file():
        try:
            meta = json.loads(proj.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError, UnicodeDecodeError):
            meta = {}

    # 步骤产物判定
    cuts_dir = root / REPLICA_DIRS["cuts"]
    # 切段清单以 cuts.json 为准（2026-12-06 实测修）：切镜工具会在 01_切片/ 同时留下
    # source24.mp4（24fps 规范化中间片）与 *.npy 分析文件，直接 glob("*.mp4") 会把
    # 中间片算成一段（实测出现「2 段」但只切出 1 段）。
    cut_files = []
    cuts_json = root / "分析" / "剪切" / "cuts.json"
    if not cuts_json.is_file():
        cuts_json = cuts_dir / "cuts.json"
    if cuts_json.is_file():
        try:
            cut_files = [Path(s["path"]) for s in
                         (json.loads(cuts_json.read_text(encoding="utf-8")).get("segments") or [])
                         if s.get("path") and Path(s["path"]).is_file()]
        except (json.JSONDecodeError, OSError, UnicodeDecodeError, KeyError):
            cut_files = []
    if not cut_files and cuts_dir.is_dir():
        # 无 cuts.json 时退回扫 *.mp4，但仍排除规范化中间片
        cut_files = [p for p in cuts_dir.glob("*.mp4") if p.name != "source24.mp4"]
    cuts_ok = meta.get("cuts_reviewed") is True

    pr_dir = root / REPLICA_DIRS["prompts"]
    pr_files = [p for p in pr_dir.glob("*.txt")] if pr_dir.is_dir() else []

    p1_dir = root / REPLICA_DIRS["pass1"]
    p1_files = [p for p in p1_dir.glob("*.mp4")] if p1_dir.is_dir() else []

    rev_dir = root / REPLICA_DIRS["review"]
    asm1 = rev_dir / "一采成片.mp4"
    dual = rev_dir / "双轨审核.html"

    p2_dir = root / REPLICA_DIRS["pass2"]
    # 二采成片两个合法位置（2026-12-06 实测修）：
    #   ① 06_二采/二采成片.mp4        ← swap_project.py stage2-local --assemble-only 的真实产出
    #   ② 06_二采/批次/二采成片.mp4   ← 旧文档口径 / 云端二采 stage2-run 的产出
    # 原实现只认 ②，本地二采做完后第 7 步永远判「待做」（实测复现）。
    asm2_cands = [p2_dir / "二采成片.mp4", p2_dir / "批次" / "二采成片.mp4"]
    asm2 = next((p for p in asm2_cands if p.is_file()), asm2_cands[0])
    # 只数逐段产物，排除接缝成片（2026-12-06 实测：rglob 会把成片算成一段）。
    # 二采片段实际落在 06_二采/片段/N.mp4（stage2-local 的产出位置），
    # 也可能直接落 06_二采/N.mp4；两处都收，但不收成片本身。
    p2_files = []
    if p2_dir.is_dir():
        p2_files = [p for p in p2_dir.rglob("*.mp4")
                    if p.is_file() and p.name != "二采成片.mp4"]

    steps = [
        {"key": "cuts", "name": "切镜", "done": bool(cut_files) and cuts_ok,
         "detail": f"{len(cut_files)} 片" + ("" if cuts_ok else "（未审）")},
        {"key": "prompts", "name": "提示词", "done": len(pr_files) >= len(cut_files) and bool(pr_files),
         "detail": f"{len(pr_files)}/{len(cut_files)} 份"},
        {"key": "pass1", "name": "一采", "done": len(p1_files) >= len(cut_files) and bool(p1_files),
         "detail": f"{len(p1_files)}/{len(cut_files)} 段"},
        {"key": "assemble1", "name": "一采接缝", "done": asm1.is_file(),
         "detail": asm1.name if asm1.is_file() else "未接缝"},
        {"key": "dualtrack", "name": "双轨审核", "done": dual.is_file() and meta.get("status") in
         ("stage1_approved", "stage2_running", "stage2_done", "delivered"),
         "detail": f"状态 {meta.get('status') or '未知'}"},
        {"key": "pass2", "name": "二采", "done": bool(p2_files),
         "detail": f"{len(p2_files)} 段"},
        {"key": "assemble2", "name": "二采接缝", "done": asm2.is_file(),
         "detail": asm2.name if asm2.is_file() else "未接缝"},
    ]
    done_n = sum(1 for s in steps if s["done"])
    nxt = next((s for s in steps if not s["done"]), None)
    return {
        "form": "replica",
        "project": str(root),
        "title": meta.get("id", root.name)[:8] if meta.get("id") else root.name,
        "source": meta.get("source", ""),
        "status": meta.get("status", ""),
        "steps": steps,
        "done": done_n,
        "total": len(steps),
        "next": nxt,
        "segments": len(cut_files),
        "has_audio": bool(meta.get("source_info", {}).get("has_audio")),
    }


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


def collect(root: Path):
    cfg = load_config(root)
    form = cfg.get("form") or "drama"
    if form == "replica":
        return collect_replica(root)
    names = STAGE_NAMES[form]
    paths = layout_paths(root, cfg)
    us = units(root, cfg)
    eps = episode_nums(root, cfg)
    cfg_episodes = int(cfg.get("episodes") or 0)
    if form == "drama" and cfg_episodes < len(eps):
        cfg["episodes"] = len(eps)

    per = []
    for u in us:
        sbd = u["sbd"]
        per.append({
            "label": u["label"],
            "num": u["num"],
            "script": script_ready(u["script"]),
            "treatment": doc_ready(u["story"] / "treatment.md"),
            # 存相对路径字符串而非 Path：--json 走 json.dumps，Path 不可序列化
            "acting": [str(p.relative_to(root)) for p in sorted(u["performance"].glob("acting*.md"))
                       if doc_ready(p)] if u["performance"].is_dir() else [],
            "prompts": [str(p.relative_to(root)) for p, _ in prompt_sources(root, cfg, u)
                        if doc_ready(p, min_lines=1)],
            "storyboard": [str(p.relative_to(root)) for p in (
                storyboard_jsons(sbd) if form == "drama" else short_storyboard_root(root, cfg))],
            "plates": [str(p.relative_to(root)) for p in list_files(sbd, IMAGE_EXTS)],
            "segments": len(video_segments(sbd)),
            "final": len(final_videos(sbd)),
        })

    asset_dir = paths["assets"]
    asset_files = list_files(asset_dir, IMAGE_EXTS)
    plate_dir = paths["plates"]
    plate_files = ([p for p in plate_dir.rglob("*") if p.is_file()]
                   if plate_dir.is_dir() else [])
    pub = publish_files(root, cfg)
    total = len(us) if us else 1
    stages = []

    # ---- 01-04 创作段 ----
    # 短视频形态默认不强制（单条不需要正式分场与角色圣经）；写了就算数。
    optional = form == "short"
    for key, word in (("concept", "概念锚定"), ("characters", "角色圣经")):
        f = stage_docs(root, cfg, key)
        if f is None:
            stages.append(stage(key, 0, 1, "v2 布局无此段（上游在 onlyshot-drama）",
                                names, status="skip"))
        elif doc_ready(f):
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
    if asset_files or plate_files:
        extra = f" · 场景板 {len(plate_files)} 件" if plate_files else ""
        stages.append(stage("assets", 1, 1,
                            f"素材 {len(asset_files)} 件{extra}", names))
    else:
        stages.append(stage("assets", 0, 1, f"{asset_dir.name}/ 为空", names))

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
    ledger_bits = ledger_overview(root, us)
    if form == "short" and not seg_total:
        # 单条形态常直接把逐镜片段放 成片/；出片台与发布台用同一判据，避免两处打架
        seg_total = sum(x["final"] for x in per)
        vid_done = 1 if seg_total else 0
    detail9 = (f"{seg_total} 段视频 · {vid_done}/{total} 有产出"
               if us else "尚无成片目录")
    if ledger_bits:
        detail9 += f" · {ledger_bits}"
    # 双轨审核进度（2026-12-06）：整片轨/逐段轨分别就绪才可交付
    dual_bits = dual_track_overview(us)
    if dual_bits:
        detail9 += f" · {dual_bits}"
    stages.append(stage("video", vid_done, total, detail9, names))

    # ---- 10 后期与发布 ----
    if form == "short":
        has_final = any(x["final"] > 0 for x in per)
        post_done = 1 if (has_final and pub) else 0
        if post_done:
            detail = f"成片已出 · 发布包 {len(pub)} 件"
        elif has_final:
            detail = "成片已出 · 待补 发布/ 封面文案、标签、评论引导"
        else:
            detail = "尚无成片，发布包未开始"
    else:
        post_done = sum(1 for x in per if x["final"] > 0)
        detail = (f"已出 {post_done}/{total} 集成片" if us else "尚无成片")
    business = None
    if cfg.get("profile") == "commerce":
        if __package__:
            from . import commerce
        else:
            import commerce
        business = commerce.check(root, "release", quick=True)
        if not business.get("script_ready"):
            stages[4] = stage("script", 0, 1, business["message"], names)
        if not business.get("artifact_sha256"):
            stages[8] = stage("video", 0, 1, "待核对带货成片和当前剪辑单", names)
        post_done = int(business["ok"])
        detail = "带货交付 · " + business["message"]
    stages.append(stage("post", post_done, total, detail, names))

    next_stage = pick_next(stage_list=stages)
    if business and not business.get("script_ready"):
        next_stage = stages[4]
    warnings = impact_warnings(root, us, paths)

    return {
        "project": str(root),
        "form": form,
        "layout": detect_layout(root, cfg),
        "title": cfg["title"],
        "aspect": cfg.get("aspect", ""),
        "model": cfg.get("model", ""),
        "episodes": len(eps) if form == "drama" else 1,  # short/replica 都是单条
        "configured_episodes": cfg["episodes"],
        "publish_files": len(pub),
        **({"profile": "commerce", "commerce": business} if business else {}),
        "stages": stages,
        "next": next_stage,
        "warnings": warnings,
        "cost": cost_summary(root),
        "episodes_detail": per,
    }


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
    return stage_list[pending[0]]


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


def ledger_overview(root: Path, us):
    """账本摘要（2026-12-06）：把 _ledger.json 的审核状态压成一行给 09 段用。

    返回 '已通过 3 · 待审 1' 这类片段；无账本或读不出时返回空串，不影响原有扫盘。
    只读，不改任何文件；与 ledger_check.py 同源口径。
    """
    totals = {"approved": 0, "pending": 0, "revise": 0,
              "abandoned": 0, "adopted": 0, "shots": 0}
    found = False
    for u in us:
        for d in (u.get("sbd"), u.get("dir")):
            if not d:
                continue
            lp = Path(d) / "_ledger.json"
            if not lp.is_file():
                continue
            try:
                data = json.loads(lp.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError, UnicodeDecodeError):
                continue
            if data.get("kind") != "episode_ledger":
                continue
            found = True
            for ep in data.get("episodes") or []:
                for sh in ep.get("shots") or []:
                    totals["shots"] += 1
                    gate = sh.get("gate") if isinstance(sh.get("gate"), dict) else {}
                    dec = gate.get("decision")
                    if dec in totals:
                        totals[dec] += 1
                    if sh.get("adopted"):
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


def dual_track_overview(us):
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
    for u in us:
        dirs = [Path(d) for d in (u.get("sbd"), u.get("dir")) if d and Path(d).is_dir()]
        if not dirs:
            continue
        seen = True
        whole_n = sum(mp4s(d / "成片") for d in dirs)
        seg_n = sum(mp4s(d / "视频段") for d in dirs)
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
    return f"双轨 {ready}/{len(us)} 齐 · " + "、".join(gaps)


def impact_warnings(root: Path, us, paths=None):
    """改稿回流提示：比较上下游产物时间，只提示不阻断。

    覆盖 05→06/08→09 两条主链，以及 01/02 上游改动对下游的影响。
    """
    out = []
    # 低于此值视为异常时间戳（拷贝/解压/时钟错乱），不参与先后比较，避免报假警
    sane = 946684800.0  # 2000-01-01
    paths = paths or layout_paths(root)
    asset_new = newest([paths["assets"], paths["plates"]])
    final_old = oldest([u["sbd"] / "成片" for u in us])
    if (asset_new and final_old and asset_new > sane and final_old > sane
            and asset_new > final_old):
        out.append(f"资产最新改动 {fmt_time(asset_new)} 晚于成片 {fmt_time(final_old)}："
                   f"成片可能过期，按十段回流重做 08→09→10")
    sb_files = []
    for u in us:
        d = u["sbd"]
        sb_files += [p for p in d.glob("*")
                     if p.is_file() and p.suffix.lower() in (SB_EXTS | IMAGE_EXTS)]
    sb_new = max((p.stat().st_mtime for p in sb_files), default=None)
    seg_old = oldest([u["sbd"] / "视频段" for u in us])
    if (sb_new and seg_old and sb_new > sane and seg_old > sane
            and sb_new > seg_old):
        out.append(f"分镜最新改动 {fmt_time(sb_new)} 晚于视频段 {fmt_time(seg_old)}："
                   f"已有视频段可能过期，重做 09→10")
    # 上游创作段改动：概念/角色改了，剧本与下游可能不一致
    story = paths.get("story")
    if story and story.is_dir():
        story_new = newest([story])
        script_old = oldest([u["dir"] for u in us])
        if (story_new and script_old and story_new > sane and script_old > sane
                and story_new > script_old):
            out.append(f"上游创作段最新改动 {fmt_time(story_new)} 晚于剧本 "
                       f"{fmt_time(script_old)}：剧本及以下可能与之不一致，"
                       f"按修订模式回 05 或只重做受影响部分")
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
    print(f"{'步':<4}{'环节':<14}{'进度':<8}说明")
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
        layout_note = "短视频 6 目录" if is_short_layout(Path(info["project"])) else "旧七目录（可迁）"
    else:
        layout_note = "七目录" if info.get("layout") == "v3" else "旧多集布局"
    print(f"形态 {form_label} · 画幅 {info['aspect']} · 模型 {info['model']} · "
          f"{scope} · 布局 {layout_note}\n")
    print(f"{'段':<4}{'阶段':<16}{'进度':<10}{'状态':<8}说明")
    label = {"done": "完成", "active": "进行中", "pending": "待开始", "skip": "可跳过"}
    for i, s in enumerate(info["stages"], 1):
        prog = f"{s['done']}/{s['total']}"
        print(f"{i:<4}{s['name']:<16}{prog:<10}{label[s['status']]:<8}{s['detail']}")
    nxt = info["next"]
    print()
    print(f"当前焦点段：{nxt['name']}（{nxt['detail']}）" if nxt
          else "十段产物齐备，进入整体验收。")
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
    reviews = root_of(info) / "_reviews"
    if root_of(info).is_dir() and any(s["status"] == "done" for s in info["stages"]):
        if not reviews.is_dir() or not any(reviews.glob("*.md")):
            print("\n审查：本集尚无审查记录（按 references/review-rubric.md 逐范围勾，"
                  "写进 _reviews/）")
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
    p = root / "_novel" / "index.json"
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return None


def run_check(root: Path, jobs=4, cfg=None, incremental=False, media_reports=(), require_review=False):
    root = root.resolve()
    cfg = load_config(root) if cfg is None else cfg
    form = cfg.get("form") or "drama"
    paths = layout_paths(root, cfg)
    us = units(root, cfg)
    checks = []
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

    continuity = root / "_continuity.json"
    if continuity.exists() or continuity.is_symlink():
        checks.append(("continuity 跨镜连续性",
                       [py, str(HERE / "continuity.py"), "check", str(root), "--json"]))

    if require_review:
        # 逐镜验收包含生成输入与回执核对，不能并行再读另一版本的任务台账。
        review_index = len(checks)
        ledgers = (root / "_tasks.jsonl", root / "_review_ledger.jsonl")
        before_review = tuple(map(file_revision, ledgers))
        checks.append(("review_ledger 逐镜视觉验收",
                       [py, str(HERE / "review_ledger.py"), "gate", str(root), "--json"]))
    elif (root / "_tasks.jsonl").is_file():
        checks.append(("generation_trace 生成输入与回执",
                       [py, str(HERE / "generation_trace.py"), "verify", str(root), "--json"]))

    for report_id in dict.fromkeys(media_reports):
        checks.append((f"media_qc 实片报告 {report_id[:12]}",
                       [py, str(HERE / "media_qc.py"), "verify", str(root),
                        "--report-id", report_id, "--require-current", "--json"]))

    # 派生索引过期检测：_impact.json 存在但比相关产物旧 → 告警（不进失败集）
    impact_file = root / "_impact.json"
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
    passed = sum(1 for r in results if r["ok"])
    return {"project": str(root), "results": results,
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


def print_check(res):
    if "cache" in res:
        stats = res["cache"]
        print(f"增量检查：命中 {stats['hits']} 项，未命中 {stats['misses']} 项，跳过缓存 {stats['bypassed']} 项")
    if not res["results"]:
        print("没有可机检的产物（先到分镜台产出分镜 JSON，或先备素材）。")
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
    print(f"\n汇总：{'全部通过' if res['ok'] else '存在失败项，按上面输出修到 PASS'}（{len(res['results'])} 项）")
    for w in res.get("warnings") or []:
        print(f"警告：{w}")


def cmd_board(args):
    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"项目目录不存在：{root}")
        return 2
    info = collect(root)
    out = Path(args.out) if args.out else root / ".studio" / "board.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_board(info), encoding="utf-8", newline="\n")
    print(f"看板已生成：{out}")
    return 0


BOARD_CSS = """
:root{--bg:#0f1115;--panel:#171a21;--line:rgba(255,255,255,.09);--txt:#e6edf3;
--dim:#9aa4b2;--faint:#6e7681;--done:#3fb950;--active:#d29922;--wait:#6e7681}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--txt);
font:14px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
.wrap{max-width:1120px;margin:0 auto;padding:32px 24px 48px}
h1{margin:0 0 6px;font-size:22px;font-weight:650;letter-spacing:.2px}
.meta{color:var(--dim);font-size:13px}
.meta span{margin-right:14px}
.track{display:grid;grid-template-columns:repeat(5,1fr);gap:10px;margin:28px 0 24px}.st{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:14px}
.st.now{border-color:var(--active);box-shadow:0 0 0 1px rgba(210,153,34,.35)}
.st.done .dot{background:var(--done)}
.st.active .dot{background:var(--active)}
.st.pending{background:#14171d;border-color:rgba(255,255,255,.06)}
.st.pending .no{color:#5d646e}
.st.pending .nm{color:#b9c1cc}
.st.pending .prog{color:#8b949e}
.st.pending .det{color:#7d8590}
.st.pending .dot{background:var(--wait)}
.st.skip{background:#12151a;border-color:rgba(255,255,255,.04);opacity:.72}
.st.skip .dot{background:transparent;border:1px solid var(--wait)}
.st .no{color:var(--faint);font-size:11px;letter-spacing:.08em}
.st .nm{margin:4px 0 10px;font-size:14px;font-weight:600}
.st .dot{display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:6px;
vertical-align:middle}
.st .prog{font-variant-numeric:tabular-nums;font-size:18px;font-weight:600}
.st .prog small{font-size:12px;color:var(--faint);font-weight:400}
.st .det{color:var(--dim);font-size:12px;margin-top:6px;min-height:2.4em}
.cols{display:grid;grid-template-columns:1.55fr 1fr;gap:16px}
@media(max-width:900px){.cols{grid-template-columns:1fr}.track{grid-template-columns:1fr 1fr}}
.card{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:16px}
.card h2{margin:0 0 12px;font-size:13px;font-weight:600;color:var(--dim);
letter-spacing:.04em;text-transform:uppercase}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;padding:7px 8px;border-bottom:1px solid var(--line)}
th{color:var(--faint);font-weight:500;font-size:11px;letter-spacing:.04em}
td.num{font-variant-numeric:tabular-nums}
.y{color:var(--done)}.n{color:var(--faint)}
.warn{border-left:2px solid var(--active);padding:4px 0 4px 10px;margin:0 0 10px;
color:var(--dim);font-size:13px}
code{font:12px/1.5 Consolas,"Courier New",monospace;background:rgba(255,255,255,.06);
padding:2px 6px;border-radius:4px;color:#c9d1d9}
.next{margin-top:14px;padding-top:14px;border-top:1px solid var(--line)}
.next b{color:var(--active);font-weight:600}
.next .cmd{display:block;margin-top:8px}
.next .hint{display:block;margin-top:6px;color:var(--faint);font-size:12px}
.empty{color:var(--faint);font-size:13px}
"""


def render_board(info):
    label = {"done": "完成", "active": "进行中", "pending": "待开始", "skip": "可跳过"}
    now_key = info["next"]["key"] if info["next"] else None
    is_short = info.get("form") == "short"
    business = info.get("commerce")
    kind = "短视频工作室" if is_short else "短剧工作室"
    cells = []
    for i, s in enumerate(info["stages"], 1):
        cls = s["status"] + (" now" if s["key"] == now_key else "")
        cells.append(
            f'<div class="st {cls}"><div class="no">阶段 {i:02d}</div>'
            f'<div class="nm">{esc(s["name"])}</div>'
            f'<div><span class="dot"></span>{label[s["status"]]}</div>'
            f'<div class="prog">{s["done"]}<small>/{s["total"]}</small></div>'
            f'<div class="det">{esc(s["detail"])}</div></div>')

    if business:
        # 只显示核验结果。历史包、空脚本、无收据视频不能把业务状态点亮。
        kind = "带货短视频工作室"
        card_title = "单条核验"
        statuses = (("脚本与证据", business.get("script_ready")),
                    ("当前成片", business.get("artifact_sha256")),
                    ("发布包", business["ok"] and business.get("release_sha256")),
                    ("发布授权", business.get("publication_authorized")))
        headers = "".join(f"<th>{name}</th>" for name, _ in statuses)
        row = "".join('<td class="y">已核对</td>' if done else '<td class="n">待核对</td>'
                      for _, done in statuses)
        ep_table = f"<table><tr>{headers}</tr><tr>{row}</tr></table>"
    elif is_short:
        e = info["episodes_detail"][0] if info["episodes_detail"] else None
        if e:
            segs = e["segments"] or e["final"]
            rows = (f'<tr><td class="num">本片</td>'
                    f'<td class="{"y" if e["script"] else "n"}">{"有" if e["script"] else "—"}</td>'
                    f'<td class="num{" y" if e["storyboard"] else " n"}">{len(e["storyboard"])}</td>'
                    f'<td class="num{" y" if e["plates"] else " n"}">{len(e["plates"])}</td>'
                    f'<td class="num{" y" if segs else " n"}">{segs}</td>'
                    f'<td class="num{" y" if info.get("publish_files") else " n"}">'
                    f'{info.get("publish_files", 0)}</td></tr>')
            ep_table = ("<table><tr><th>单位</th><th>脚本</th><th>分镜表</th><th>关键帧</th>"
                        "<th>视频段</th><th>发布包</th></tr>" + rows + "</table>")
        else:
            ep_table = ('<p class="empty">还没有脚本。先跑 '
                        '<code>studio.py init --form short</code> 建项目。</p>')
        card_title = "单条明细"
    else:
        rows = []
        for e in info["episodes_detail"]:
            rows.append(
                f'<tr><td class="num">第 {e["num"]} 集</td>'
                f'<td class="{"y" if e["treatment"] else "n"}">{"有" if e["treatment"] else "—"}</td>'
                f'<td class="{"y" if e["script"] else "n"}">{"有" if e["script"] else "—"}</td>'
                f'<td class="{"y" if e["acting"] else "n"}">{"有" if e["acting"] else "—"}</td>'
                f'<td class="num{" y" if e["storyboard"] else " n"}">{len(e["storyboard"])}</td>'
                f'<td class="num{" y" if e["prompts"] else " n"}">{len(e["prompts"])}</td>'
                f'<td class="num{" y" if e["segments"] else " n"}">{e["segments"]}</td>'
                f'<td class="num{" y" if e["final"] else " n"}">{e["final"]}</td></tr>')
        ep_table = ("<table><tr><th>集</th><th>分场</th><th>剧本</th><th>表演</th>"
                    "<th>分镜</th><th>提示词</th><th>视频段</th><th>成片</th></tr>"
                    + "".join(rows) + "</table>"
                    if rows else '<p class="empty">还没有分集目录。先跑 '
                                 '<code>studio.py init</code> 建项目。</p>')
        card_title = "分集明细"

    if info["warnings"]:
        warn_html = "".join(f'<p class="warn">{esc(w)}</p>' for w in info["warnings"])
    elif business:
        warn_html = '<p class="empty">核验结果取自生成看板时的文件和有效期，交付前请复查。</p>'
    else:
        warn_html = '<p class="empty">上游产物均早于下游，没有待回流的改稿。</p>'

    nxt = info["next"]
    if business:
        key = "script" if not business.get("script_ready") else "release"
        command = f'python scripts/commerce.py check "作品目录" --stage {key} --json'
        next_html = (f'<div class="next"><b>{esc(business["message"])}</b>'
                     f'<span class="hint">在工作室根目录运行，将“作品目录”换成本片路径。发布授权单独核对，命令不外发。</span>'
                     f'<code class="cmd">{esc(command)}</code></div>')
    elif nxt:
        cmd = "python scripts/studio.py check ."
        next_html = (f'<div class="next">当前焦点段：<b>{esc(nxt["name"])}</b>'
                     f'<span class="hint">{esc(nxt["detail"])}</span>'
                     f'<code class="cmd">{cmd}</code>'
                     f'<span class="hint">跑门禁，全绿再往下走；手上已有资料可直接跳到能支持的那段。</span>'
                     f'</div>')
    else:
        next_html = ('<div class="next">十段产物齐备，进入整体验收：'
                     '<code class="cmd">python scripts/qa_batch.py</code></div>')

    scope = f"{info['episodes']} 集" if not is_short else "单条"
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{kind} · {esc(info["title"])}</title>
<style>{BOARD_CSS}</style></head>
<body><div class="wrap">
<h1>{kind} · {esc(info["title"])}</h1>
<div class="meta"><span>画幅 {esc(str(info["aspect"]))}</span>
<span>模型 {esc(str(info["model"]))}</span>
<span>{scope}</span>
<span>生成于 {stamp}</span></div>
<div class="track">{"".join(cells)}</div>
<div class="cols">
<div class="card"><h2>{card_title}</h2>{ep_table}</div>
<div class="card"><h2>改稿回流</h2>{warn_html}{next_html}</div>
</div></div></body></html>
"""


def esc(v):
    return (str(v).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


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


def ensure_cloud_keys(root: Path, dirname=None):
    """建 Key 目录与四个空 Key 文件；已存在的不覆盖（保护用户已填的 Key）。

    dirname 由调用方按形态传入（短剧 11_云端AI key / 短视频 06_云端AI key）。
    返回 (目录是否新建, 新建的空文件数)。Key 内容绝不落盘到 git——项目目录本身
    在用户侧，本仓库不跟踪。
    """
    d = root / (dirname or CLOUD_KEY_DIR)
    created_dir = not d.is_dir()
    d.mkdir(parents=True, exist_ok=True)
    n = 0
    for name in CLOUD_KEY_FILES:
        f = d / name
        if not f.exists():
            f.write_text("", encoding="utf-8", newline="\n")
            n += 1
    return created_dir, n


def project_form(root):
    """分流与写盘前检查。不把空目录或损坏配置当作短剧。"""
    if root.exists() and not root.is_dir():
        raise ValueError("作品路径必须是目录")
    disk = detect_form_by_dirs(root)
    config = root / STUDIO_NAME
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
    token = match[1].replace("两", "二")
    if token.isdecimal():
        return int(token) if len(token) < 7 else 0
    digits = "零一二三四五六七八九"
    if re.fullmatch("[一二三四五六七八九]?十[一二三四五六七八九]?", token):
        a, b = token.split("十")
        return (digits.index(a) if a else 1) * 10 + (digits.index(b) if b else 0)
    return digits.index(token) if len(token) == 1 else 0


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


def route_request(request, root=None):
    """只给出调用目标，写盘、确认和生成由 Agent 按任务范围处理。"""
    def ask(reason):
        return {"action": "clarify", "reason": reason}

    try:
        existing = project_form(root) if root else None
        previous = load_config(root).get("profile") if existing else None
    except ValueError as exc:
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
    if re.search(r"安装|部署|修复代码|优化.{0,8}(?:路由|触发)|怎么使用|有什么区别|如何安装|写.{0,5}单元测试", text):
        return {"action": "skip", "reason": "工具维护或咨询"}
    text = re.sub(r"(?:不要|不用|不做|不必|别|无需|不是|不)(?:做|走|用|再|要)?(?:视频复刻|复刻|换人|短剧|短视频|多集|重做下游|出片|生成)", "", text)
    duration = re.search(r"(\d+(?:\.\d+)?)(秒|分钟|seconds?|sec|s\b)", text)
    seconds = float(duration[1]) * (60 if duration[2] == "分钟" else 1) if duration else None
    episodes = re.search(r"(?<!第)(?<!\d)(\d+)集", text)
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
    if intent == "short" and seconds is not None and not 0 < seconds <= 60:
        return ask("单条短视频须在 60 秒内，是否调整时长或改为分集？")
    if intent == "drama" and episodes and int(episodes[1]) < 1:
        return ask("请核对总集数。")
    if existing and intent and intent != existing:
        return ask(f"当前为 {existing}，需求指向 {intent}，请指定新的作品目录或澄清本次范围。")
    form = intent or existing
    if not form:
        if re.search(r"分镜|提示词|剧本|脚本|视频|角色卡|切镜|短剧|拍片|出片|第\d+场", text):
            return ask("这是多集短剧、单条短视频，还是基于原片复刻？也可指定已有作品目录。")
        return {"action": "skip", "reason": "无工作室制作意图"}
    result = {"action": "route", "form": form, "existing": bool(existing),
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
    if existing:
        result["status"] = [sys.executable, str(HERE / "studio.py"), "status", str(root), "--json"]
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
        # 优先使用同一安装目录中的依赖，再查两个全局目录。
        roots = [Path.home() / folder / "skills" for folder in (".agents", ".codex")]
        if HERE.parent.parent.name == "skills":
            roots.insert(0, HERE.parent.parent)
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
                           "resume" if existing else "concept")
    result["mode"] = ("revise" if re.search(r"回到|修改|改稿|重写|场改", text)
                      else "single" if re.search(r"只|仅", text)
                      else "handoff" if re.search(r"上传|为准|已有", text)
                      else "full" if re.search(r"全流程|从零|从头", text) else "single")
    if result["mode"] == "full":
        result["stage"] = "concept"
    if not existing and result.get("profile") == "commerce" and seconds is None:
        result["before_init"] = "建档前核对单条目标秒数，仅写稿可直接进行"
    elif not existing and root and form == "drama" and serial and not episodes:
        result["before_init"] = "新建前核实总集数，单阶段交付无需建项目"
    elif not existing and root:
        argv = [sys.executable, str(HERE / "studio.py"), "init", str(root), "--form", form]
        if form == "short" and seconds:
            argv += ["--target", str(seconds)]
        if result.get("profile") == "commerce":
            argv += ["--profile", "commerce"]
        if form == "drama" and episodes:
            argv += ["--episodes", episodes[1]]
        result["init_if_requested"] = argv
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
    root = Path(args.root).resolve()
    form = args.form or "drama"
    profile = getattr(args, "profile", None)
    if profile and (form != "short" or args.aspect != "9:16"):
        print("带货模式仅支持 --form short 和 --aspect 9:16", file=sys.stderr)
        return 2

    # 复刻形态不走七目录：目录由外部技能 init 建立（2026-12-06）
    if form == "replica":
        return init_replica_hint(root)

    try:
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
    cfg_file = root / STUDIO_NAME
    already = cfg_file.is_file()
    if profile and existing and (not already or load_config(root).get("profile") != profile):
        print("不覆盖旧工程，已有短片请先用 commerce.py enable 预览", file=sys.stderr)
        return 2
    if profile and any(p.is_symlink() or (hasattr(p, "is_junction") and p.is_junction())
                       for p in [cfg_file, *(root / d for d in SHORT_TOP_DIRS), root / "02_项目/commerce"]):
        print("不能在链接目录内初始化带货工程", file=sys.stderr)
        return 2
    root.mkdir(parents=True, exist_ok=True)
    # 目录表随形态走：短视频 6 目录独立骨架，短剧 11 目录（2026-12-06 完全隔离）
    names = LAYOUT_SHORT if form == "short" else LAYOUT_V3
    top_dirs = SHORT_TOP_DIRS if form == "short" else DRAMA_TOP_DIRS

    for d in top_dirs:
        (root / d).mkdir(parents=True, exist_ok=True)
    (root / names["project"] / "history").mkdir(exist_ok=True)
    # 云端 Key：两形态都建，目录名由 names["keys"] 给出（短视频 06_ / 短剧 11_）
    ensure_cloud_keys(root, names["keys"])

    # 三份控制文件只在缺失时写，不覆盖用户已填内容
    controls = {
        "brief.md": BRIEF_TEMPLATE,
        "project-status.md": STATUS_TEMPLATE.format(title=args.title or root.name),
        "routing.md": ROUTING_TEMPLATE,
    }
    for name, body in controls.items():
        f = root / names["project"] / name
        if not f.exists():
            f.write_text(body, encoding="utf-8", newline="\n")

    if form == "short":
        sp = root / names["script"]
        shots = root / names["shots"]
        for sub in ("视频段", "成片", "审核", "废弃"):
            (shots / sub).mkdir(parents=True, exist_ok=True)
        script = sp / SCRIPT_NAMES["short"]
        if not script.exists() and not profile:
            script.write_text(
                "# 短视频脚本\n\n"
                "（本文件=短端口播稿+分镜表。目标时长写进 studio.json 的 target_seconds；"
                f"出场人物/场景用 @ 引用名，素材放 {names['assets']}/。）\n",
                encoding="utf-8", newline="\n")
    else:
        for ep in range(1, max(1, args.episodes) + 1):
            for key in ("story", "script", "performance", "shots", "prompts"):
                (root / names[key] / f"第{ep}集").mkdir(parents=True, exist_ok=True)
            ep_shots = root / names["shots"] / f"第{ep}集"
            ep_shots.joinpath("视频段").mkdir(exist_ok=True)
            ep_shots.joinpath("成片").mkdir(exist_ok=True)
            # 审核/ 与 废弃/：双轨审核页与废弃版本隔离区的落点（2026-12-06）
            ep_shots.joinpath("审核").mkdir(exist_ok=True)
            ep_shots.joinpath("废弃").mkdir(exist_ok=True)
            script = root / names["script"] / f"第{ep}集" / SCRIPT_NAMES["drama"]
            if not script.exists():
                script.write_text(
                    f"# 第{ep}集 剧本\n\n（本集剧本：按剧情节点切分，每集有独立的钩子与收尾。"
                    "出场角色/场景用 @ 引用名。）\n",
                    encoding="utf-8", newline="\n")

    if not already:
        cfg = dict(CONFIG_DEFAULTS)
        cfg.update({"form": form, "title": args.title or root.name,
                    "aspect": args.aspect, "model": args.model,
                    "episodes": args.episodes, "created": now(), "layout": "v3"})
        if form == "short":
            cfg["target_seconds"] = args.target
        if profile:
            cfg["profile"] = profile
        save_config(root, cfg)

    if profile:
        if __package__:
            from .commerce_script import init_templates
        else:
            from commerce_script import init_templates
        init_templates(root, new_project=not already)
        print("带货工程 · 请先填写 02_项目/commerce/ 的商品、授权、证据与镜头计划。")

    kind = "短视频工作室" if form == "short" else "短剧工作室"
    print(f"{kind}已就绪：{root}")
    if already:
        print(f"已有 {STUDIO_NAME}，保留原配置{'' if form == 'drama' else '（形态以配置为准）'}，只补齐目录。")
    if form == "short":
        print(f"骨架（短剧/短视频完全隔离，6 目录）：{' · '.join(top_dirs)}/")
        print(f"控制文件：{names['project']}/{{brief.md, project-status.md, routing.md}}")
        print(f"目标时长 {args.target}s；下一步：写 {names['script']}/{SCRIPT_NAMES['short']} "
              f"→ python studio.py status .")
    else:
        eps = f"第1..{max(1, args.episodes)}集"
        print(f"骨架（11 目录）：{' · '.join(top_dirs)}/")
        print(f"控制文件：{names['project']}/{{brief.md, project-status.md, routing.md}}")
        print(f"集级子目录：{eps}/ 摊销在 {names['story']}/{names['script']}/"
              f"{LAYOUT_V3['performance'][:2]}/{LAYOUT_V3['shots'][:2]}/{LAYOUT_V3['prompts'][:2]} 内")
        print(f"下一步：填 {LAYOUT_V3['project']}/brief.md → 写 {LAYOUT_V3['story']}/synopsis.md"
              "（或直接从手上已有的那段开始） → python studio.py status .")

    # 可选：初始化时顺带建原著结构索引
    novel = getattr(args, "novel", "")
    if novel:
        sys.path.insert(0, str(HERE))
        try:
            from novel_index import build_index
            src = Path(novel)
            data = build_index(src)
            out = root / "_novel" / "index.json"
            out.parent.mkdir(parents=True, exist_ok=True)
            write_json(out, data)
            n = sum(len(c.get("points") or []) for c in data["chapters"])
            print(f"原著索引：{data['chapter_count']} 章 · {data['chars']} 字 · "
                  f"情节点 {n} 个 → {out.relative_to(root)}")
        except (FileNotFoundError, ValueError, OSError, ImportError) as e:
            print(f"原著索引未建（{e}）——可稍后单独跑 novel_index.py index")
    return 0


def cmd_status(args):
    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"项目目录不存在：{root}")
        return 2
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
            print(f"_impact.json 缺失或损坏，请重建索引：python scripts/impact_graph.py build {root}")
            return 2
        res = query(data, args.impact)
        if res is None:
            msg = f"未找到引用：{args.impact}（刚改过分镜则先重跑 impact_graph build）"
            print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False) if args.json else msg)
            return 1
        print(format_query(res) if not args.json
              else json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    info = collect(root)
    if args.json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
    else:
        print_status(info)
    return 0


def cmd_check(args):
    root = Path(args.root).resolve()
    incremental = getattr(args, "incremental", False)
    require_review = getattr(args, "require_review", False)
    if not root.is_dir():
        print(f"项目目录不存在：{root}")
        return 2
    # 复刻形态没有十段机检项：它的校验在外部技能与 ledger_check 之外（2026-12-06）
    # 形态判定与 collect 同口径：配置优先，目录启发式只在无 studio.json 时兜底
    cfg = load_config(root)
    has_cfg = (root / STUDIO_NAME).is_file()
    if cfg.get("form") == "replica" or (
            not has_cfg and cfg.get("form") != "short" and detect_replica(root)):
        if require_review:
            print("复刻使用外部技能的双轨审核，不能用 --require-review 代替", file=sys.stderr)
            return 2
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
                    media_reports=getattr(args, "media_report", ()), require_review=require_review)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print_check(res)
    return 0 if res["ok"] else 1


def selftest():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "测试短剧"
        args = argparse.Namespace(root=str(root), title="测试短剧", episodes=2,
                                  aspect="9:16", model="seedance-2.5",
                                  form="drama", target=60)
        assert cmd_init(args) == 0
        assert (root / STUDIO_NAME).is_file()

        # 七目录骨架与控制文件
        for d in ("02_项目文档", "01_原始素材投放区", "03_故事", "04_剧本", "05_资产",
                  "06_表演", "07_分镜", "08_提示词", "09_场景板", "10_发布"):
            assert (root / d).is_dir(), d
        # 显式断言：短剧形态也必须有 10_发布（2026-12-06 修：此前只在 short 分支建）
        assert (root / "10_发布").is_dir(), "短剧形态缺 10_发布/"
        # 11_云端AI key：短剧形态也要建，四个空 Key 文件齐（2026-12-06）
        key_dir = root / CLOUD_KEY_DIR
        assert key_dir.is_dir(), "短剧形态缺 11_云端AI key/"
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
        board = root / ".studio" / "board.html"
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
        # 短视频独立 6 目录骨架（2026-12-06 完全隔离）：与短剧 11 目录零重名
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
        # 06_云端AI key + 四个空 Key（短视频用 6 号位，不是短剧的 11 号）
        key_dir = root / LAYOUT_SHORT["keys"]
        assert key_dir.is_dir(), "短视频形态缺 06_云端AI key/"
        n_keys = len(list(key_dir.glob("api_key_*.txt")))
        assert n_keys == 4, f"应有 4 个 Key 文件，实际 {n_keys}"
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
        (shots / "成片" / "成片.mp4").write_bytes(b"")
        info = collect(root)
        by_key = {s["key"]: s for s in info["stages"]}
        assert by_key["post"]["done"] == 0, by_key["post"]
        assert "发布" in by_key["post"]["detail"]
        (root / LAYOUT_SHORT["publish"] / "文案.md").write_text("发布", encoding="utf-8")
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
        idx = root / "_novel" / "index.json"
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
        (root / "_reviews").mkdir()
        (root / "_reviews" / "第1集.md").write_text("# 审查记录\n", encoding="utf-8")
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
        assert (polluted / STUDIO_NAME).is_file()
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
    p_init = sub.add_parser("init", help="初始化工作室项目")
    p_init.add_argument("root")
    p_init.add_argument("--title", default="")
    p_init.add_argument("--episodes", type=int, default=1)
    p_init.add_argument("--aspect", default="9:16")
    p_init.add_argument("--model", default="seedance-2.5")
    p_init.add_argument("--profile", choices=("commerce",), help="仅新六目录 short 工程的电商带货模式")
    p_init.add_argument("--form", choices=FORMS, default="drama",
                        help="drama=多集短剧（默认）/ short=单条短视频 / "
                             "replica=视频复刻（只给引导，目录由外部技能建）")
    p_init.add_argument("--target", type=float, default=60,
                        help="短片目标时长（秒），仅 --form short 使用")
    p_init.add_argument("--novel", default="",
                        help="原著 txt 路径：初始化时顺带建结构索引（_novel/index.json）")

    p_status = sub.add_parser("status", help="查看制作进度与当前阶段")
    p_status.add_argument("root")
    p_status.add_argument("--json", action="store_true")
    p_status.add_argument("--impact", default="",
                          help="查某素材/场景的改稿影响面（需先 impact_graph build）")

    p_check = sub.add_parser("check", help="跑分镜、引用、清单、场景板与短端口播预算机检")
    p_check.add_argument("root")
    p_check.add_argument("--json", action="store_true")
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
    p_board.add_argument("--out", default=None, help="输出路径（默认 <项目>/.studio/board.html）")

    sub.add_parser("selftest", help="自检")

    args = ap.parse_args()
    if args.selftest:
        sys.exit(selftest())
    if args.cmd == "route":
        result = route_request(args.request, args.root)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        sys.exit(0 if result["action"] in ("route", "skip") else 2)
    if args.cmd == "init":
        sys.exit(cmd_init(args))
    if args.cmd == "status":
        sys.exit(cmd_status(args))
    if args.cmd == "check":
        sys.exit(cmd_check(args))
    if args.cmd == "board":
        sys.exit(cmd_board(args))
    if args.cmd == "selftest":
        sys.exit(selftest())
    ap.print_help()
    sys.exit(2)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        main()
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        sys.exit(2)
