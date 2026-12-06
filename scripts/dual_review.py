# -*- coding: utf-8 -*-
"""双轨审核页生成（ai-short-drama-studio 技能）。

用途：短剧与短视频形态的成片段需要两条轨一起看——
  · 整片轨：段间接缝、节奏、色温、人物大小、音轨连续性、总时长
  · 逐段轨：每段崩脸、动作、道具手部保留、口型对齐
只看整片会漏单镜局部崩坏，只看逐段会漏段间接缝问题。

本脚本扫磁盘与账本，生成一份静态 HTML 入口页（整片播放器 + 逐段卡片），
双击即可看，不需要服务器。

用法：
  python scripts/dual_review.py <分镜目录>              # 生成 审核/双轨审核.html
  python scripts/dual_review.py <分镜目录> --json       # 机读摘要
  python scripts/dual_review.py <分镜目录> --no-write   # 只报告不写文件
  python scripts/dual_review.py selftest

判据：
  T1 整片轨就绪：成片目录里有 mp4
  T2 逐段轨就绪：视频段目录里有 mp4，且账本有对应记录
  T3 两轨都就绪才算「可交付审核」；缺任一轨给出明确缺口
"""
import argparse
import html
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

LEDGER_NAME = "_ledger.json"
OUT_NAME = "双轨审核.html"
VIDEO_EXTS = {".mp4", ".mov", ".webm"}
# 逐段轨的审核项（与复刻流一致）
SEGMENT_CHECKS = ("换人/生成质量", "崩脸", "动作完成度", "道具与手部", "口型对齐")
# 整片轨的审核项
WHOLE_CHECKS = ("段间接缝", "节奏", "色温一致性", "人物大小一致性",
                "音轨连续性", "总时长")


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def find_dir(shots: Path, *names):
    """在分镜目录下找第一个存在的子目录。"""
    for n in names:
        d = shots / n
        if d.is_dir():
            return d
    return shots / names[0]


def load_ledger(shots: Path):
    for cand in (shots / LEDGER_NAME, shots.parent / LEDGER_NAME):
        if cand.is_file():
            try:
                data = json.loads(cand.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError, UnicodeDecodeError):
                return None
            if data.get("kind") == "episode_ledger":
                return data
    return None


def ledger_shots(ledger):
    """账本 → {段号: {...}}；兼容短视频形态单集与多集。"""
    out = {}
    if not ledger:
        return out
    for ep in ledger.get("episodes") or []:
        for sh in ep.get("shots") or []:
            n = str(sh.get("shot_number"))
            out[n] = {
                "gate": (sh.get("gate") or {}).get("decision"),
                "adopted": sh.get("adopted"),
                "current": sh.get("current"),
                "versions": len(sh.get("versions") or []),
                "first_frame": sh.get("first_frame"),
                "duration": sh.get("actual_duration"),
            }
    return out


def collect(shots: Path):
    """返回 {segments, whole, ledger_map, ready, gaps}。"""
    seg_dir = find_dir(shots, "视频段")
    fin_dir = find_dir(shots, "成片")
    segments = sorted([p for p in seg_dir.glob("*")
                       if p.is_file() and p.suffix.lower() in VIDEO_EXTS],
                      key=lambda x: x.name) if seg_dir.is_dir() else []
    whole = sorted([p for p in fin_dir.glob("*")
                    if p.is_file() and p.suffix.lower() in VIDEO_EXTS],
                   key=lambda x: x.name) if fin_dir.is_dir() else []
    lmap = ledger_shots(load_ledger(shots))

    gaps = []
    if not whole:
        gaps.append(f"整片轨缺成片：{fin_dir} 无 mp4（先 concat_clips 拼接）")
    if not segments:
        gaps.append(f"逐段轨缺片段：{seg_dir} 无 mp4（先出片）")
    approved = sum(1 for v in lmap.values() if v["gate"] == "approved")
    if lmap and approved < len(lmap):
        gaps.append(f"账本 {len(lmap)} 段中仅 {approved} 段 approved")
    ready = bool(whole) and bool(segments)
    return {"segments": segments, "whole": whole, "ledger_map": lmap,
            "ready": ready, "gaps": gaps, "seg_dir": seg_dir, "fin_dir": fin_dir}


def rel_html(p: Path, base: Path):
    """生成页面里用的相对路径（URL 形式，正斜杠）。"""
    try:
        r = p.relative_to(base)
    except ValueError:
        r = Path(p.name)
    return str(r).replace("\\", "/")


def render_html(info, title):
    base = info["out_dir"]
    esc = html.escape
    n_seg = len(info["segments"])
    n_whole = len(info["whole"])
    lmap = info["ledger_map"]
    approved = sum(1 for v in lmap.values() if v["gate"] == "approved")
    rejected = sum(1 for v in lmap.values() if v["gate"] == "revise")
    adopted = sum(1 for v in lmap.values() if v["adopted"])

    gaps_html = ""
    if info["gaps"]:
        items = "".join(f"<li>{esc(g)}</li>" for g in info["gaps"])
        gaps_html = f'<div class="gap"><b>未就绪</b><ul>{items}</ul></div>'

    # 整片轨
    whole_html = ""
    for p in info["whole"]:
        whole_html += (f'<div class="video-box"><video controls preload="metadata" '
                       f'src="{esc(rel_html(p, base))}"></video>'
                       f'<div class="cap">{esc(p.name)}</div></div>')
    if not whole_html:
        whole_html = '<div class="empty">尚无成片（先拼接，再用本页做整片轨审核）</div>'

    checks_whole = "".join(
        f'<li><span class="chk">□</span>{esc(c)}</li>' for c in WHOLE_CHECKS)

    # 逐段轨
    seg_cards = ""
    for i, p in enumerate(info["segments"], 1):
        stem = p.stem
        n = "".join(ch for ch in stem if ch.isdigit()) or str(i)
        meta = lmap.get(n) or lmap.get(str(i)) or {}
        gate = meta.get("gate") or "未登记"
        cls = "ok" if gate == "approved" else ("bad" if gate == "revise" else "warn")
        ver = meta.get("versions", 0)
        dur = meta.get("duration")
        checks = "".join(f'<span class="pill">{esc(c)}</span>' for c in SEGMENT_CHECKS)
        seg_cards += f'''<div class="seg">
  <div class="seg-head"><b>段 {esc(n)}</b><span class="badge {cls}">{esc(str(gate))}</span></div>
  <video controls preload="metadata" src="{esc(rel_html(p, base))}"></video>
  <div class="seg-meta">{esc(p.name)} · {ver} 个版本{' · ' + str(dur) + 's' if dur else ''}</div>
  <div class="pills">{checks}</div>
</div>'''
    if not seg_cards:
        seg_cards = '<div class="empty">尚无逐段视频（先出片）</div>'

    return f'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>双轨审核 · {esc(title)}</title>
<style>
:root{{--bg:#0e0e0f;--card:#18181b;--bd:#2a2a2e;--fg:#e8e8ea;--mut:#8a8a92;--ok:#4ade80;--warn:#fbbf24;--bad:#f87171;--acc:#60a5fa}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--bg);color:var(--fg);font:14px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif;padding:24px}}
.wrap{{max-width:1280px;margin:0 auto;display:flex;flex-direction:column;gap:22px}}
h1{{margin:0;font-size:20px;font-weight:600}}
h2{{margin:0;font-size:16px;font-weight:600}}
.sub{{color:var(--mut);font-size:13px}}
.bar{{display:flex;gap:14px;flex-wrap:wrap;align-items:center;padding:12px 16px;background:var(--card);border:1px solid var(--bd);border-radius:8px;font-size:13px}}
.gap{{padding:12px 16px;background:#2a1f05;border:1px solid #7c5a12;border-radius:8px;color:#fbbf24;font-size:13px}}
.gap ul{{margin:6px 0 0;padding-left:1.4em}}
section{{background:var(--card);border:1px solid var(--bd);border-radius:10px;padding:18px}}
.video-box{{margin-bottom:14px}}
video{{width:100%;border-radius:6px;background:#000;display:block;max-height:70vh}}
.cap{{color:var(--mut);font-size:12px;margin-top:6px}}
.empty{{color:var(--mut);font-size:13px;padding:24px;text-align:center;border:1px dashed var(--bd);border-radius:6px}}
ul.checks{{list-style:none;margin:8px 0 0;padding:0;display:flex;flex-wrap:wrap;gap:8px 20px;font-size:13px}}
ul.checks li{{display:flex;gap:6px;align-items:center}}
.chk{{color:var(--acc)}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:16px}}
.seg{{background:#0b0b0d;border:1px solid var(--bd);border-radius:8px;overflow:hidden;padding:12px}}
.seg-head{{display:flex;justify-content:space-between;align-items:center;margin-bottom:8px}}
.badge{{font-size:11px;padding:2px 9px;border-radius:999px;border:1px solid var(--bd);white-space:nowrap}}
.badge.ok{{border-color:#1c5e38;color:var(--ok);background:#07271a}}
.badge.warn{{border-color:#7c5a12;color:var(--warn);background:#2a1f05}}
.badge.bad{{border-color:#6b2020;color:var(--bad);background:#2c0f0f}}
.seg-meta{{color:var(--mut);font-size:12px;margin-top:6px}}
.pills{{display:flex;flex-wrap:wrap;gap:4px;margin-top:8px}}
.pill{{font-size:11px;padding:1px 7px;border-radius:4px;background:rgba(96,165,250,.12);color:var(--acc)}}
.note{{color:var(--mut);font-size:12px;margin-top:12px}}
</style>
</head>
<body>
<div class="wrap">
<div>
  <h1>双轨审核 · {esc(title)}</h1>
  <div class="sub">整片轨看段间，逐段轨看单镜——两轨都过才算通过 · 生成于 {esc(now_str())}</div>
</div>

<div class="bar">
  <span>整片轨 <b>{n_whole}</b> 片</span>
  <span>逐段轨 <b>{n_seg}</b> 段</span>
  <span>账本 approved <b>{approved}</b></span>
  <span>待改 <b>{rejected}</b></span>
  <span>已采用 <b>{adopted}</b></span>
  <span>{'✓ 两轨就绪' if info['ready'] else '⚠ 有轨未就绪'}</span>
</div>

{gaps_html}

<section>
  <h2>轨一 · 整片</h2>
  <p class="sub">看段间接缝、节奏、色温与人物大小是否连贯、音轨是否连续、总时长是否对上。</p>
  {whole_html}
  <ul class="checks">{checks_whole}</ul>
</section>

<section>
  <h2>轨二 · 逐段</h2>
  <p class="sub">逐段看换人像不像、有没有崩脸、动作是否做完、道具与手部是否保留、口型是否对齐。</p>
  <div class="grid">{seg_cards}</div>
</section>

<p class="note">通过后在账本里把该段 <code>gate.decision</code> 记为 <code>approved</code> 并填 <code>adopted</code>；<code>concat_clips.py</code> 只拼已 adopted 的段。</p>
</div>
</body>
</html>
'''


def episode_dirs(shots: Path):
    """多集形态：07_分镜/ 下的集目录（名字形如 第1集 / 第02集 / ep3）。

    单条形态（短视频）没有集子目录，此时返回空列表——调用方按单条处理。
    """
    import re
    pat = re.compile(r"^(第\s*\d+\s*集|ep\d+)$", re.I)
    return sorted([p for p in shots.iterdir()
                   if p.is_dir() and pat.match(p.name) and p.name != "审核"],
                  key=lambda x: (len(x.name), x.name))


def render_index(pages, root_title):
    """多集总入口页：列出每集审核页链接与就绪状态。"""
    esc = html.escape
    rows = ""
    for name, rel, ready, n_seg, n_whole in pages:
        cls = "ok" if ready else "warn"
        state = "两轨就绪" if ready else "有轨未就绪"
        rows += (f'<tr><td><a href="{esc(rel)}">{esc(name)}</a></td>'
                 f'<td>{n_seg} 段</td><td>{n_whole} 片</td>'
                 f'<td><span class="badge {cls}">{state}</span></td></tr>')
    return f'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>双轨审核总入口 · {esc(root_title)}</title>
<style>
:root{{--bg:#0e0e0f;--card:#18181b;--bd:#2a2a2e;--fg:#e8e8ea;--mut:#8a8a92;--ok:#4ade80;--warn:#fbbf24;--acc:#60a5fa}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--bg);color:var(--fg);font:14px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif;padding:24px}}
.wrap{{max-width:960px;margin:0 auto;display:flex;flex-direction:column;gap:18px}}
h1{{margin:0;font-size:20px}}
.sub{{color:var(--mut);font-size:13px}}
table{{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--bd);border-radius:8px;overflow:hidden}}
th,td{{padding:10px 14px;text-align:left;border-bottom:1px solid var(--bd);font-size:13px}}
th{{color:var(--mut);font-weight:500}}
tr:last-child td{{border-bottom:none}}
a{{color:var(--acc);text-decoration:none}}
a:hover{{text-decoration:underline}}
.badge{{font-size:11px;padding:2px 9px;border-radius:999px;border:1px solid var(--bd);white-space:nowrap}}
.badge.ok{{border-color:#1c5e38;color:var(--ok);background:#07271a}}
.badge.warn{{border-color:#7c5a12;color:var(--warn);background:#2a1f05}}
</style>
</head>
<body>
<div class="wrap">
<div>
  <h1>双轨审核总入口 · {esc(root_title)}</h1>
  <div class="sub">每集一个双轨审核页 · 生成于 {esc(now_str())}</div>
</div>
<table>
<thead><tr><th>集</th><th>逐段轨</th><th>整片轨</th><th>状态</th></tr></thead>
<tbody>{rows}</tbody>
</table>
</div>
</body>
</html>
'''


def run_batch(shots: Path, title, args):
    """多集批量：每集出一页 + 根目录出总入口页。"""
    eps = episode_dirs(shots)
    if not eps:
        print(f"未找到集目录（{shots} 下无 第N集/）")
        return 2
    root_out = find_dir(shots, "审核")
    root_out.mkdir(parents=True, exist_ok=True)
    pages, all_ready = [], True
    for ep in eps:
        info = collect(ep)
        info["out_dir"] = find_dir(ep, "审核")
        out = info["out_dir"] / OUT_NAME
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(render_html(info, f"{title} · {ep.name}"), encoding="utf-8", newline="\n")
        # 链接基准=总入口页所在目录（root_out），不是 shots；集页在
        # 07_分镜/第N集/审核/ 下，从 07_分镜/审核/ 看过去要带 ../。
        try:
            rel = Path(os.path.relpath(out, root_out)).as_posix()
        except ValueError:
            rel = out.as_posix()
        pages.append((ep.name, rel, info["ready"], len(info["segments"]), len(info["whole"])))
        all_ready = all_ready and info["ready"]
        mark = "就绪" if info["ready"] else "未就绪"
        print(f"  {ep.name}: {len(info['segments'])} 段 · {len(info['whole'])} 片 · {mark}")
    idx = root_out / "双轨审核总入口.html"
    idx.write_text(render_index(pages, title), encoding="utf-8", newline="\n")
    print(f"\n已生成 {len(pages)} 集审核页 + 总入口：{idx}")
    return 0 if all_ready else 1


REPLICA_MARKERS = ("00_输入", "01_切片", "project.json")


def looks_like_replica(shots: Path):
    """判是不是复刻项目根（2026-12-06 加）。

    背景：复刻项目已有自己的 04_审核/，不该由本脚本在根上新建 07_分镜/审核/ 那套。
    判据与 studio.detect_replica 一致：00_输入/ 且（project.json 或 01_切片/）。
    """
    if not (shots / REPLICA_MARKERS[0]).is_dir():
        return False
    return (shots / REPLICA_MARKERS[2]).is_file() or (shots / REPLICA_MARKERS[1]).is_dir()


def main_guard(shots: Path):
    """复刻根守卫（可单测）：是复刻项目就打印原因并返回 2，否则返回 None。"""
    if looks_like_replica(shots):
        print(f"这是视频复刻项目，不走十段双轨审核：{shots}")
        print("复刻的双轨审核页由外部技能产出，位置是 04_审核/双轨审核.html。")
        print("本脚本只服务短剧 / 短视频（07_分镜 或 04_分镜）。")
        return 2
    return None


def main():
    ap = argparse.ArgumentParser(description="双轨审核页生成")
    ap.add_argument("shots", nargs="?", help="分镜目录（含 视频段/ 与 成片/）；多集形态给 07_分镜 加 --all")
    ap.add_argument("--out", default=None, help="输出路径（默认 审核/双轨审核.html）")
    ap.add_argument("--title", default=None, help="页面标题（默认取项目目录名）")
    ap.add_argument("--all", action="store_true", help="多集形态：每集一页 + 总入口页")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-write", action="store_true", help="只报告不写文件")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()

    if args.selftest:
        return selftest()
    if not args.shots:
        ap.print_help()
        return 2
    shots = Path(args.shots)
    if not shots.is_dir():
        print(f"目录不存在：{shots}")
        return 2

    # 复刻项目不归本脚本管：它有自己的 04_审核/（2026-12-06 修）
    # 此前对复刻根跑会在根上新建一个多余的同名概念「审核/」，与 04_审核/ 重复。
    guard = main_guard(shots)
    if guard is not None:
        return guard

    if args.all:
        title = args.title or shots.parent.name
        if args.no_write:
            eps = episode_dirs(shots)
            if not eps:
                print(f"未找到集目录（{shots} 下无 第N集/）")
                return 2
            all_ready = True
            for ep in eps:
                info = collect(ep)
                print(f"  {ep.name}: {len(info['segments'])} 段 · {len(info['whole'])} 片 · "
                      f"{'就绪' if info['ready'] else '未就绪'}")
                all_ready = all_ready and info["ready"]
            print("\n（--no-write：未写文件）")
            return 0 if all_ready else 1
        return run_batch(shots, title, args)

    info = collect(shots)
    title = args.title or shots.parent.name if shots.name == "07_分镜" else (args.title or shots.name)
    out_dir = find_dir(shots, "审核")
    info["out_dir"] = out_dir
    out = Path(args.out) if args.out else out_dir / OUT_NAME

    summary = {
        "segments": len(info["segments"]),
        "whole": len(info["whole"]),
        "ready": info["ready"],
        "gaps": info["gaps"],
        "out": str(out),
    }

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if info["ready"] else 1

    print(f"分镜目录：{shots}")
    print(f"整片轨：{len(info['whole'])} 片")
    print(f"逐段轨：{len(info['segments'])} 段")
    if info["gaps"]:
        print("\n未就绪：")
        for g in info["gaps"]:
            print(f"  - {g}")

    if args.no_write:
        print("\n（--no-write：未写文件）")
        return 0 if info["ready"] else 1

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_html(info, title), encoding="utf-8", newline="\n")
    print(f"\n已生成：{out}")
    return 0 if info["ready"] else 1


def selftest():
    tmp = Path(tempfile.mkdtemp(prefix="dr_st_"))
    try:
        shots = tmp / "项目" / "07_分镜"
        (shots / "视频段").mkdir(parents=True)
        (shots / "成片").mkdir(parents=True)
        (shots / "审核").mkdir(parents=True)

        # 1 空目录：两轨都未就绪
        info = collect(shots)
        assert not info["ready"], info["ready"]
        assert len(info["gaps"]) == 2, info["gaps"]

        # 2 只有逐段：整片轨缺
        for i in (1, 2):
            (shots / "视频段" / f"段{i:02d}_v001.mp4").write_bytes(b"x")
        info = collect(shots)
        assert not info["ready"]
        assert any("整片轨" in g for g in info["gaps"]), info["gaps"]
        assert not any("逐段轨" in g for g in info["gaps"]), info["gaps"]

        # 3 两轨都齐 → 就绪
        (shots / "成片" / "第1集_成片_v001.mp4").write_bytes(b"x")
        info = collect(shots)
        assert info["ready"], info["gaps"]
        assert len(info["segments"]) == 2 and len(info["whole"]) == 1

        # 4 生成 HTML：含两条轨标题与两段卡片
        info["out_dir"] = shots / "审核"
        page = render_html(info, "测试项目")
        assert "轨一 · 整片" in page and "轨二 · 逐段" in page
        # 段号从文件名提取（段01_v001 → 01），渲染为「段 01」
        assert "段 01" in page and "段 02" in page, page[:400]
        assert "段01_v001.mp4" in page
        # 转义检查：标题里的尖括号必须被转义
        page2 = render_html(info, "<script>x</script>")
        assert "<script>x</script>" not in page2, "标题未转义"

        # 5 账本 gate 影响徽章样式
        led = {"schema": 1, "kind": "episode_ledger",
               "episodes": [{"episode": 1, "shots": [
                   {"shot_number": "1", "gate": {"decision": "approved"},
                    "versions": [1], "adopted": {"version": 1}},
                   {"shot_number": "2", "gate": {"decision": "revise"},
                    "versions": [1, 2]}]}]}
        (shots / "_ledger.json").write_text(json.dumps(led, ensure_ascii=False),
                                            encoding="utf-8")
        info = collect(shots)
        info["out_dir"] = shots / "审核"
        page3 = render_html(info, "t")
        assert 'badge ok">approved' in page3, "approved 徽章样式错"
        assert 'badge bad">revise' in page3, "revise 徽章样式错"

        # 6 未 approved 时 gaps 报出账本缺口
        assert any("approved" in g for g in info["gaps"]), info["gaps"]

        # 6b 复刻项目保护：复刻根不归本脚本管，且不得在根上新建 审核/
        rep = tmp / "复刻项目"
        (rep / "00_输入").mkdir(parents=True)
        (rep / "01_切片").mkdir()
        (rep / "04_审核").mkdir()
        (rep / "project.json").write_text("{}", encoding="utf-8")
        assert looks_like_replica(rep), "复刻目录应被认出来"
        rc = main_guard(rep)
        assert rc == 2, f"复刻根应 exit 2，实际 {rc}"
        assert not (rep / "审核").exists(), "不该在复刻根新建 审核/"
        # 正常分镜目录不受影响
        assert not looks_like_replica(shots), "普通分镜目录不该被判成复刻"

        # 7 集目录识别：多集形态 第N集/ 被认出，单条形态返回空
        multi = tmp / "多集项目" / "07_分镜"
        for ep in ("第1集", "第2集", "第10集"):
            (multi / ep).mkdir(parents=True)
        (multi / "审核").mkdir()
        got = [p.name for p in episode_dirs(multi)]
        # 按「先短名后长名」排，第10集不会挤到第2集前面
        assert got == ["第1集", "第2集", "第10集"], got
        single = tmp / "单条项目" / "07_分镜"
        (single / "视频段").mkdir(parents=True)
        assert episode_dirs(single) == [], "单条形态不应认出集目录"

        # 8 批量：三集各一页 + 总入口页；全就绪 exit 0，缺一轨 exit 1
        for ep in ("第1集", "第2集", "第10集"):
            d = multi / ep
            (d / "视频段").mkdir(parents=True, exist_ok=True)
            (d / "成片").mkdir(parents=True, exist_ok=True)
            (d / "视频段" / "段01.mp4").write_bytes(b"x")
            (d / "成片" / f"{ep}_成片.mp4").write_bytes(b"x")
        rc = run_batch(multi, "多集测试", None)
        assert rc == 0, rc
        for ep in ("第1集", "第2集", "第10集"):
            assert (multi / ep / "审核" / OUT_NAME).is_file(), ep
        index = multi / "审核" / "双轨审核总入口.html"
        assert index.is_file()
        idx_html = index.read_text(encoding="utf-8")
        assert "第1集" in idx_html and "第10集" in idx_html
        assert "双轨审核总入口" in idx_html
        assert 'href="../第1集/审核/双轨审核.html"' in idx_html, idx_html[:600]
        # 抽掉一集成片 → 批量 exit 1 且总入口标「有轨未就绪」
        (multi / "第2集" / "成片" / "第2集_成片.mp4").unlink()
        assert run_batch(multi, "多集测试", None) == 1
        assert "有轨未就绪" in index.read_text(encoding="utf-8")

        print("dual_review selftest: OK（9 项断言）")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
