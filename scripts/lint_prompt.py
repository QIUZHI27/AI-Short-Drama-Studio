#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""提示词词层机检（只读）。

与其它检查器的分工：
  validate_storyboard.py  查宫格 JSON 结构（数量 / 编号 / 字符上限 / 排除词 / 禁用句式）。
  check_script.py         查剧本台产出（第X集/剧本.md）：集号一致、模板占位、@引用清单、
                          钩子与收尾、场次编号、台词时长预算。
  本工具                  查提示词用词——空词、运镜歧义、一镜多运镜、缺步态锁、缺完成态、负面约束过量。

检查项分两级：
  FAIL  明确违反项目写法（空词、运镜歧义、走秀镜缺步态锁）
  WARN  建议项（一镜多运镜、缺完成态、负面约束过量、走秀线出现手持/呼吸感）

用法：
  python scripts/lint_prompt.py --script "源稿/xx分镜提示词脚本vN.md"
  python scripts/lint_prompt.py --latest
  python scripts/lint_prompt.py --text "某条提示词.txt" --line general
  python scripts/lint_prompt.py --table "脚本.md" --line general
  python scripts/lint_prompt.py --selftest

退出码：0 = 无 FAIL；1 = 有 FAIL；2 = 文件或格式错误。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from functools import cache
from pathlib import Path

# 空词：写了不改变画面，只稀释有效信息。命中即 FAIL。
EMPTY_WORDS = {
    "cinematic": "电影感，应写镜头、景别与光源",
    "masterpiece": "大师作品，无画面指涉",
    "8k": "分辨率是渲染设置，不是提示词",
    "4k": "分辨率是渲染设置，不是提示词",
    "hyper-realistic": "超写实，应写材质与光线行为",
    "ultra-detailed": "极致细节，应写要看见的那处细节",
    "award-winning": "获奖，属于元数据词",
    "stunning": "惊艳，无画面指涉",
    "epic": "史诗，应写尺度参照物",
    "beautiful": "美丽，应写具体视觉",
    "电影感": "应写镜头、景别与光源",
    "大片感": "应写镜头、景别与光源",
    "高级感": "应写材质、光线与构图",
    "极致画质": "分辨率与画质由平台参数决定",
    "超高清": "分辨率是渲染设置，不是提示词",
    "壁纸级": "无画面指涉",
    "震撼": "应写尺度参照物",
    "完美无瑕": "应写具体质感，真实感来自可解释的细节",
    "大师级": "无画面指涉",
}

# 走秀镜必备的步态物理锁：至少命中一个。
GAIT_WORDS = ("交替", "一只脚", "脚跟先", "左右脚")

# 完成态：动作结束时有可收敛的末状态。
END_WORDS = ("停稳", "站定", "站稳", "静止", "结束", "收尾", "定格", "末态", "停在", "落定")
TURN_TRIGGERS = ("转身", "返程", "回身")

# 运镜类别。类别数过多说明一镜承担了多个运镜，模型可能混成一个。
CAMERA_CLASSES = {
    "推": ("推近", "推镜", "推进", "前推"),
    "拉": ("拉远", "后拉", "拉镜", "后退"),
    "摇": ("摇镜", "横摇", "纵摇", "摇拍"),
    "移": ("横移", "移镜", "平移"),
    "升降": ("升起", "升高", "降下", "下降"),
    "环绕": ("环绕", "围绕", "环移"),
    "变焦": ("变焦", "推焦", "拉焦"),
    "跟随": ("跟随", "跟拍", "跟踪"),
}

NEGATIVE_MARKERS = (
    "不出现",
    "不要",
    "禁止",
    "不得",
    "不偏色",
    "不模糊",
    "不闪烁",
    "不跳帧",
    "不变形",
    "不改变",
    "不放大",
    "不染",
)

LEVEL = r"(?:大远景|远景|大全景|全景|中全景|中景|中近景|近景|大特写|特写|半身|全身)"
START_LEVEL = re.compile(r"(?:从|由|起幅[：:]?|起点[：:]?)\s*" + LEVEL)
END_LEVEL = re.compile(r"(?:至|到|停在|落在|落幅[：:]?|终点[：:]?)\s*" + LEVEL)
# 耗时或速度标志。
PACE_WORDS = ("秒", "匀速", "缓慢", "缓推", "快速", "急推", "由慢到快", "一拍", "两拍",
              "减速", "末尾", "末段", "全程", "转速", "前慢后快")

LOOK_RE = re.compile(r"^\*\*LOOK\s*(\d{1,2})\b")
OPEN_RE = re.compile(r"^\*\*镜\s*0\s*[·・]?\s*开场")


class Prompt:
    def __init__(self, label: str, text: str, line: int = 0, handoff: str = ""):
        self.label = label
        self.text = text
        self.line = line
        self.handoff = handoff


def extract_from_script(text: str) -> list[Prompt]:
    """兼容旧 LOOK 源稿的正文约定，短稿也保留最长非空段。"""
    lines = text.splitlines()
    prompts: list[Prompt] = []
    label = ""
    buf: list[tuple[int, str]] = []

    def flush() -> None:
        nonlocal label, buf
        if not label:
            return
        if buf:
            pos, body = max(buf, key=lambda row: len(row[1]))
            prompts.append(Prompt(label, body, pos))
        label, buf = "", []

    active = False
    for pos, raw in enumerate(lines, 1):
        line = raw.strip()
        if line.startswith("## "):
            flush()
            if line.startswith(("## 2", "## 3")):
                active = True
                continue
            if line.startswith(("## 4", "## 5")):
                break
            active = False
            continue
        if not active:
            continue
        m = LOOK_RE.match(line)
        if m:
            flush()
            label = f"LOOK {int(m.group(1)):02d}"
            continue
        if OPEN_RE.match(line):
            flush()
            label = "开场"
            continue
        if label and line:
            buf.append((pos, line))
    flush()
    return prompts


def extract_from_text(text: str) -> list[Prompt]:
    """纯稿按空行和标题分段，保留短镜。行号从第一行正文计。"""
    prompts = []
    label = ""
    buf = []
    for pos, line in enumerate(text.splitlines() + [""], 1):
        line = line.strip()
        heading = re.match(r"^#{1,6}\s+(.+)", line)
        if line and not heading:
            buf.append(line)
            continue
        if buf:
            prompts.append(Prompt(label or f"段 {len(prompts) + 1}", "\n".join(buf), pos - len(buf)))
            buf = []
        if heading:
            label = heading[1]
    return prompts


VIDEO_COLUMNS = {"视频提示词", "动态视频提示词", "video_prompt"}
VISUAL_COLUMNS = VIDEO_COLUMNS | {"画面", "画面描述", "画面内容", "提示词", "画面提示词",
                                  "分镜提示词", "prompt", "prompt_text"}
CAMERA_COLUMNS = {"运镜", "镜头运动", "运镜说明"}


def extract_from_table(text: str) -> list[Prompt]:
    """按表头限定检查范围。可选的连续镜只核对显式状态，不猜测剧情。"""
    if __package__:
        from .short_plan import storyboard_rows
    else:
        from short_plan import storyboard_rows
    prompts = []
    last_headers = None
    previous = ""
    for pos, headers, cells in storyboard_rows(text):
        if not VISUAL_COLUMNS.intersection(headers):
            continue
        if headers is not last_headers:
            previous = ""
            last_headers = headers
        row = dict(zip(headers, cells))
        label = row.get("镜号") or row.get("镜头号") or row.get("时间") or f"表格第 {pos} 行"
        visual = [value for key, value in zip(headers, cells) if key in VISUAL_COLUMNS]
        camera = [value for key, value in zip(headers, cells) if key in CAMERA_COLUMNS]
        body = "，".join(visual + camera)
        if (len(cells) != len(headers) or all(placeholder(v) for v in visual)
                or any(placeholder(row[key]) for key in VIDEO_COLUMNS.intersection(headers))):
            body = ""
        mismatch = ""
        if row.get("衔接") in ("连续", "动作匹配"):
            start = row.get("起始状态", "")
            if placeholder(previous) or placeholder(start):
                mismatch = "缺上一镜的结束状态或本镜的起始状态"
            elif previous != start:
                mismatch = f"上一镜结束「{previous}」与本镜起始「{start}」写法不同"
        previous = row.get("结束状态", "")
        prompts.append(Prompt(label, body, pos, mismatch))
    return prompts


def placeholder(text):
    return text.strip().upper() in {"", "待填", "待补", "TODO", "...", "…", "……", "-", "—"}


# 英文标记可紧邻汉字，但不能是其他英文单词或型号的一部分。
EMPTY_PATTERNS = {
    word: re.compile(rf"(?<![a-z0-9_]){re.escape(word)}(?![a-z0-9_])", re.IGNORECASE | re.ASCII)
    if word.isascii() else re.compile(re.escape(word))
    for word in EMPTY_WORDS
}


def empty_words(text):
    for word, pattern in EMPTY_PATTERNS.items():
        match = pattern.search(text)
        if match:
            yield word, EMPTY_WORDS[word], match.start()


# 「人物后退」「水雾升起」等动词只有明确的相机主语才参与运镜检查。
AMBIGUOUS_MOVES = {"后退", "推进", "前推", "升起", "升高", "下降", "降下",
                   "围绕", "跟随", "跟踪", "平移", "环绕"}
CAMERA_CONTEXT = re.compile(r"镜头|机位|摄像机|摄影机|运镜")
MOVE_LINK = re.compile(r"(?:先|再|随后|接着|最后|然后)?(?:缓慢|快速|匀速|向前|向后)?")
NEGATED_MOVE = re.compile(r"(?:禁止|避免|不要|不得|无需|不做|不再|不|无)(?:镜头|机位)?(?:向前|向后)?\s*$")


def camera_moves(text):
    for part in re.split(r"[，,。；;！!？?\n]", text):
        for kind, words in CAMERA_CLASSES.items():
            for word in words:
                if word not in part:
                    continue
                prefix = part[:part.index(word)]
                if NEGATED_MOVE.search(prefix):
                    continue
                if word == "推近" and re.search(r"[把将][^把将]+$", prefix) and not CAMERA_CONTEXT.search(prefix):
                    continue
                if (word in AMBIGUOUS_MOVES and not MOVE_LINK.fullmatch(prefix)
                        and not CAMERA_CONTEXT.search(prefix) and not START_LEVEL.search(prefix)):
                    continue
                if word == "推近" and "变焦" in part:
                    continue
                yield kind, word


def diagnose(prompt: Prompt, walk: bool) -> list[dict]:
    findings = []
    # 项目规定花括号用于台词，留等长空白让报错仍指向原文行。
    text = re.sub(r"\{[^{}\n]*\}", lambda m: " " * len(m[0]), prompt.text)

    def add(level, rule, msg, fix, offset=0):
        line = prompt.line + text.count("\n", 0, offset) if prompt.line else 0
        findings.append({"level": level, "rule": rule, "line": line,
                         "msg": f"{prompt.label}: {msg}", "fix": fix})

    if placeholder(text):
        add("FAIL", "L00", "缺少有效画面或表格列数不符", "对齐表头，写明主体、动作及画面落点")
        return findings
    for word, why, offset in empty_words(text):
        add("FAIL", "L01", f"空词「{word}」，{why}", why, offset)
    moves = list(camera_moves(text))
    hits = list(dict.fromkeys(kind for kind, _ in moves))
    ambiguous_push = any(w == "推近" for _, w in moves) and not any(
        t in text for t in ("推镜", "变焦", "焦距", "向前推近", "向前推进", "机位前移")
    )
    if ambiguous_push:
        add("FAIL", "L02", "「推近」未说明机位还是焦距变化",
            "写「机位前移，焦距不变」或「机位不动，镜头变焦」", text.index("推近"))
    if ("摇镜头" in text and "摇" in hits and not any(t in text for t in ("横摇", "纵摇"))):
        add("FAIL", "L03", "「摇镜头」未写轴向", "按实际方向写横摇或纵摇", text.index("摇镜头"))
    if "长镜头" in text and "长焦" not in text:
        add("WARN", "L03", "确认「长镜头」是否指连续拍摄", "若强调焦距，写「长焦镜头」")
    if len(hits) >= 4 and "开场" not in prompt.label:
        add("WARN", "L04", f"一镜命中 {len(hits)} 类运镜（{'/'.join(hits)}）", "选一个主运镜，或按阶段拆镜")
    if hits and not ambiguous_push:
        missing = []
        if not START_LEVEL.search(text):
            missing.append("起点景别")
        if not END_LEVEL.search(text):
            missing.append("终点景别")
        if not any(t in text for t in PACE_WORDS) and not re.search(r"\d\s*[sS]\b", text):
            missing.append("速度或耗时")
        if missing:
            add("WARN", "L06", f"运镜缺「{'、'.join(missing)}」",
                "补齐起止景别和时间，如「镜头从中景用两秒向前推进至近景」")
    if walk and not any(g in text for g in GAIT_WORDS):
        add("FAIL", "L05", "走秀行进缺步态物理锁", "写脚跟先落地、左右脚交替、始终有一只脚着地")
    if any(t in text for t in TURN_TRIGGERS) and not any(e in text for e in END_WORDS):
        add("WARN", "L07", "有转身或返程但缺完成态", "写转身后面朝哪里、哪只脚站稳")
    neg = sum(text.count(m) for m in NEGATIVE_MARKERS)
    if neg >= 12:
        add("WARN", "L08", f"负面约束 {neg} 处，偏多会稀释", "优先写可见结果，删掉无关约束")
    if walk and any(t in text for t in ("手持", "呼吸感", "轻微抖动")):
        add("WARN", "L09", "走秀线出现手持或呼吸感", "核对是否需要手持及跨镜稳定性")
    if (re.search(r"固定机位|机位固定|机位锁定|机位不动", text)
            and set(hits) - {"变焦", "摇"}):
        add("WARN", "L10", "固定机位与移动指令并存", "保留一种机位方案，分阶段运动写清切换点")
    if prompt.handoff:
        add("WARN", "L11", prompt.handoff, "核对动作、方位和持物手，连续时沿用上一镜结束状态")
    return findings


def check(prompt: Prompt, walk: bool) -> tuple[list[str], list[str]]:
    """兼容只使用两组消息的旧调用方。"""
    items = diagnose(prompt, walk)
    return ([f["msg"] for f in items if f["level"] == "FAIL"],
            [f["msg"] for f in items if f["level"] == "WARN"])


def find_latest(root: Path, pattern: str) -> Path | None:
    src = root / "源稿"
    base = src if src.is_dir() else root
    best: tuple[tuple[int, float], Path] | None = None
    for p in base.glob(pattern):
        m = re.search(r"v(\d+)", p.stem)
        if not m:
            continue
        key = (int(m.group(1)), p.stat().st_mtime)
        if best is None or key > best[0]:
            best = (key, p)
    return best[1] if best else None


def selftest() -> int:
    """内置样例验证判别力，不依赖项目文件。"""
    cases = [
        (
            "empty_word",
            "镜头缓慢推近至近景，电影感，8K，画面明亮。",
            "空词",
        ),
        (
            "gait_missing",
            "模特沿中线走向台前，行进过程连续可见。随后站定，镜头推镜至近景，最后停稳。",
            "步态物理锁",
        ),
        (
            "camera_overload",
            "镜头推镜向前，随后横移，再摇镜，最后升起并环绕。模特站定，画面停稳。",
            "类运镜",
        ),
        (
            "camera_no_params",
            "镜头向前推进，人物在画面中移动。",
            "运镜缺",
        ),
        (
            "clean",
            "模特沿中线走向台前，脚跟先落地、左右脚严格交替、始终有一只脚着地。"
            "镜头推镜缓缓向前，随后随她转身向后退，景别拉远至中全景，末段减速停稳。",
            "",
        ),
    ]
    ok = True
    for name, text, want in cases:
        fails, warns = check(Prompt("样例", text), walk=True)
        all_items = fails + warns
        if want:
            hit = any(want in i for i in all_items)
            print(f"[{'OK' if hit else 'FAIL'}] selftest {name}：期望命中「{want}」")
            ok = ok and hit
        else:
            clean = not fails
            print(f"[{'OK' if clean else 'FAIL'}] selftest {name}：期望无 FAIL")
            ok = ok and clean
    print("selftest：PASS" if ok else "selftest：FAIL")
    return 0 if ok else 1


@cache
def _parser():
    ap = argparse.ArgumentParser(description="提示词词层机检（只读）")
    source = ap.add_mutually_exclusive_group()
    source.add_argument("--script", help="分镜脚本 md 路径")
    source.add_argument("--text", help="提示词 txt/md 路径，按标题或空行分镜")
    source.add_argument("--table", help="只检查分镜表中的画面、提示词与运镜列")
    source.add_argument("--latest", action="store_true", help="自动取 源稿/ 下版本号最大的分镜脚本")
    ap.add_argument("--glob", default="*分镜提示词脚本v*.md", help="--latest 时使用的文件名模式")
    ap.add_argument("--line", choices=["walk", "general"], help="表格默认通用，其余沿用走秀口径")
    ap.add_argument("--selftest", action="store_true", help="跑内置样例验证判别力")
    ap.add_argument("--quiet", action="store_true", help="只输出问题与结论")
    ap.add_argument("--json", action="store_true", help="输出 JSON：{ok, findings[], summary}")
    return ap


def main(argv=None) -> int:
    ap = _parser()
    args = ap.parse_args(argv)

    if args.selftest:
        return selftest()

    if args.latest:
        path = find_latest(Path(__file__).resolve().parent.parent, args.glob)
        if path is None:
            print("[错误] 未找到匹配的分镜提示词脚本，可用 --glob 指定模式")
            return 2
    elif args.script or args.text or args.table:
        path = Path(args.script or args.text or args.table)
    else:
        print("[错误] 需要 --script、--latest、--table 或 --text")
        return 2

    if not path.is_file():
        print(f"[错误] 文件不存在：{path}")
        return 2

    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        print(f"[错误] 无法以 UTF-8 读取提示词稿：{exc}", file=sys.stderr)
        return 2
    extract = extract_from_table if args.table else extract_from_text if args.text else extract_from_script
    prompts = extract(text)
    if not prompts:
        print("[错误] 未解析到提示词。表格需有画面或提示词列，走秀脚本需有 LOOK 标题。")
        return 2

    walk = (args.line or ("general" if args.table else "walk")) == "walk"
    findings = [dict(f, file=path.name) for p in prompts for f in diagnose(p, walk)]
    fails = [f for f in findings if f["level"] == "FAIL"]
    warns = [f for f in findings if f["level"] == "WARN"]

    if args.json:
        print(json.dumps({"ok": not fails, "findings": findings,
                          "summary": {"total": len(findings), "fail": len(fails),
                                      "warn": len(warns)},
                          "prompts_checked": len(prompts)},
                         ensure_ascii=False, indent=2))
        return 0 if not fails else 1

    if not args.quiet:
        print("== 提示词词层机检 ==")
        print(f"文件：{path}")
        print(f"条数：{len(prompts)}　口径：{'走秀' if walk else '通用'}")
        print()

    for item in findings:
        print(f"[{item['level']} {item['rule']}] 第{item['line']}行 {item['msg']}。{item['fix']}")

    print()
    if fails:
        print(f"结果：FAIL（{len(fails)} 项必修，{len(warns)} 项建议）")
        return 1
    print(f"结果：PASS（{len(warns)} 项建议）")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
