"""双轨审核页生成（ai-short-drama-studio 技能）。

用途：短剧与短视频形态的成片段需要两条轨一起看——
  · 整片轨：段间接缝、节奏、色温、人物大小、音轨连续性、总时长
  · 逐段轨：每段崩脸、动作、道具手部保留、口型对齐
只看整片会漏单镜局部崩坏，只看逐段会漏段间接缝问题。

本脚本扫磁盘与账本，生成一份静态 HTML 入口页（共用播放器与双轨片单），
双击即可看，不需要服务器。

用法：
  python scripts/dual_review.py <分镜目录>              # 生成 审核/双轨审核.html
  python scripts/dual_review.py <分镜目录> --json       # 机读摘要
  python scripts/dual_review.py <分镜目录> --no-write   # 只报告不写文件
  python scripts/dual_review.py --selftest

判据：
  T1 整片轨就绪：成片目录里有 mp4
  T2 逐段轨就绪：视频段目录里有视频。账本仅作提示，两轨有文件不代表审核通过
  T3 两轨都就绪才算「可交付审核」；缺任一轨给出明确缺口
"""
import argparse
import html
import json
import os
import re
import shutil
import sys
import tempfile
from collections import Counter
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

if __package__:
    from . import ledger_check, state_io, versions, history_index
    from . import studio_ui as ui
    from .state_io import atomic_writer, short_master, strict_json
else:
    import ledger_check
    import state_io
    import versions
    import history_index
    import studio_ui as ui
    from state_io import atomic_writer, short_master, strict_json

LEDGER_NAME = "_ledger.json"
OUT_NAME = "双轨审核.html"
INDEX_NAME = "双轨审核总入口.html"
MARKER = '<meta name="generator" content="ai-short-drama-studio/dual-review">'
INDEX_MARKER = '<meta name="generator" content="ai-short-drama-studio/dual-index">'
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


def load_ledger(shots: Path, warnings=None):
    for cand in (shots / LEDGER_NAME, shots.parent / LEDGER_NAME):
        if cand.is_file():
            try:
                data = strict_json(cand.read_text(encoding="utf-8-sig"))
                if ledger_check.structure_error(data) or data.get("kind") != "episode_ledger":
                    raise ValueError
            except (ValueError, OSError, RecursionError):
                if warnings is not None:
                    warnings.append("账本无法读取或结构异常，未显示审核状态。请运行 ledger_check.py 核对。")
                return None
            return data
    return None


def _number(value):
    text = str(value).strip()
    return (text.lstrip("0") or "0") if re.fullmatch(r"[0-9]+", text) else None


def _episode(value):
    text = str(value).strip()
    match = re.fullmatch(r"(?:第\s*([0-9]+)\s*集|ep([0-9]+))", text, re.IGNORECASE)
    return _number((match[1] or match[2]) if match else text)


def ledger_shots(ledger, episode=None, *, local=True):
    """不跨集借用同号镜头。缺编号的单集账本可沿用，重复段号不猜。"""
    out = {}
    if not ledger or not isinstance(ledger.get("episodes"), list):
        return out
    candidates = ledger["episodes"]
    if episode is not None:
        candidates = [ep for ep in candidates if isinstance(ep, dict) and (
            _episode(ep.get("episode")) == episode or
            (local and len(candidates) == 1 and ep.get("episode") is None))]
    if len(candidates) != 1 or not isinstance(candidates[0], dict):
        return out
    shots = candidates[0].get("shots")
    if not isinstance(shots, list):
        return out
    seen = set()
    for sh in shots:
        if not isinstance(sh, dict) or not (n := _number(sh.get("shot_number"))):
            continue
        if n in seen:
            out.pop(n, None)
            continue
        seen.add(n)
        gate = sh.get("gate")
        if isinstance(gate, dict) and isinstance(sh.get("versions", []), list):
            out[n] = {
                "gate": gate.get("decision"),
                "adopted": sh.get("adopted"),
                "current": sh.get("current"),
                "versions": len(sh.get("versions") or []),
                "entries": sh.get("versions", []),
                "first_frame": sh.get("first_frame"),
                "duration": sh.get("actual_duration"),
            }
    return out


def _sort_key(path):
    # 拆分后奇数位固定为数字。先比较有效位数，避免超长文件名整数转换。
    return [(len(s.lstrip("0")), s.lstrip("0")) if i % 2 else s.casefold()
            for i, s in enumerate(re.split(r"([0-9]+)", path.name))]


def collect(shots: Path):
    """返回 {segments, whole, ledger_map, ready, gaps}。"""
    shots = Path(shots)
    if versions.exists(shots):
        try:
            return versions.inspect(shots)
        except (ValueError, OSError, RecursionError) as exc:
            return dict(ready=False, gaps=[f"当前版本不可核验：{exc}"], segments=[], whole=[], folder=shots,
                        ledger_map={}, seg_dir=shots / "视频段", fin_dir=shots / "成片")
    seg_dir = find_dir(shots, "视频段")
    fin_dir = find_dir(shots, "成片")
    segments = sorted([p for p in seg_dir.glob("*")
                       if p.is_file() and p.suffix.lower() in VIDEO_EXTS],
                      key=_sort_key) if seg_dir.is_dir() else []
    whole = sorted([p for p in fin_dir.glob("*")
                    if p.is_file() and p.suffix.lower() in VIDEO_EXTS],
                   key=_sort_key) if fin_dir.is_dir() else []
    gaps, other = [], []
    if shots.name == "04_分镜" and (shots.parent / "03_脚本").is_dir():
        master = short_master(shots.parent)
        if master:
            if whole and (len(whole) != 1 or ledger_check.sha256_file(whole[0]) != ledger_check.sha256_file(master)):
                gaps.append("候选与交付主片有冲突，请显式登记当前送审版。")
                other.extend([*whole, master])
                whole = []
            else:
                fin_dir, whole = master.parent, [master]
    if len(whole) > 1:
        gaps.append("存在多份整片，请显式登记送审版，不按文件顺序或日期选择。")
        other.extend(whole)
        whole = []
    ledger = load_ledger(shots, gaps)
    lmap = ledger_shots(ledger, _episode(shots.name), local=(shots / LEDGER_NAME).is_file())
    if ledger and not lmap:
        gaps.append("账本没有能唯一对应本集的段号，请核对集号和镜头记录。")
    if lmap:
        chosen = []
        for number, meta in lmap.items():
            ref = meta["adopted"] if meta["gate"] == "approved" else meta["current"]
            matches = [p for p in segments if _file_key(p) and _file_key(p)[0] == number
                       and isinstance(ref, dict) and _matches_path(p, ref.get("path"))]
            if (len(matches) == 1 and meta["gate"] in ("approved", "pending")
                    and _clip(matches[0], lmap)[1] in ("approved", "pending")):
                chosen.extend(matches)
            else:
                gaps.append(f"段{number} 缺少可核验的当前文件，或已驳回。")
        other.extend(p for p in segments if p not in chosen)
        segments = sorted(chosen, key=_sort_key)
    else:
        counts = Counter(key[0] for p in segments if (key := _file_key(p)))
        ambiguous = [p for p in segments if _file_key(p) and counts[_file_key(p)[0]] > 1]
        if ambiguous or ledger or any("账本" in gap for gap in gaps):
            gaps.append("无法确认当前片段，请核对账本和送审版本。")
            excluded = segments if ledger or not ambiguous else ambiguous
            other.extend(excluded)
            segments = [p for p in segments if p not in excluded]
    _check_legacy_reviews(shots, segments, whole, gaps)
    if gaps and whole:
        other.extend(whole)
        whole = []
    if not whole:
        gaps.append("整片轨缺成片，请先用 concat_clips 拼接并放入成片目录。")
    if not segments:
        gaps.append("逐段轨缺片段，请先将各段素材放入视频段目录。")
    approved = sum(1 for p in segments if _clip(p, lmap)[1] == "approved")
    if lmap and approved < len(lmap):
        gaps.append(f"账本已通过 {approved} / {len(lmap)} 段。其余段请逐条核对。")
    ready = bool(whole) and bool(segments) and not gaps
    return {"segments": segments, "whole": whole, "ledger_map": lmap,
            "ready": ready, "gaps": gaps, "seg_dir": seg_dir, "fin_dir": fin_dir,
            "other": other, "folder": shots}


def _check_legacy_reviews(folder, segments, whole, gaps):
    project = state_io.shot_project(folder)
    if not project:
        return
    root, _ = project
    if __package__:
        from . import review_ledger, generation_trace
    else:
        import review_ledger
        import generation_trace
    events, bad = review_ledger.load_events(root)
    if bad:
        gaps.append("旧审核记录异常，请核对")
        segments.clear()
        return
    bindings = {}
    review_ledger.expected_shots(root, _bindings=bindings)
    for sid, row in review_ledger.fold(events).items():
        file = row.get("file")
        if not file:
            continue
        path = root / file
        if path.parent == folder.absolute() / "视频段" and "attempt" not in row and bindings.get(sid) != file:
            gaps.append(f"{sid} 旧审片段缺失或对应路径不符")
            segments.clear()
            continue
        if path not in [p.absolute() for p in segments + whole]:
            continue
        expected = row.get("artifact_sha256") or row.get("file_sha256")
        if row["verdict"] == "fail" or (expected and generation_trace.hash_file(root, file) != expected):
            gaps.append(f"{path.name} 已驳回或与审片指纹不一致")
            segments[:] = [p for p in segments if p.absolute() != path]


def rel_html(p: Path, base: Path):
    """以实际 HTML 的父目录为基准，保留相对层级并转义 #、% 等文件名字符。"""
    try:
        return quote(Path(os.path.relpath(p, base)).as_posix(), safe="/")
    except ValueError:  # Windows 跨盘自定义输出无法表达相对地址。
        return p.absolute().as_uri()


CLIP = re.compile(r"(?:段|镜头?|shot|s)?\s*([0-9]+)(?:[_ -]v([0-9]+))?", re.IGNORECASE)


def _file_key(path):
    match = CLIP.fullmatch(path.stem)
    return (_number(match[1]), _number(match[2])) if match else None


def _matches_path(file, path):
    """兼容文件名、相对分镜目录和相对项目根的路径，不只比同名尾文件。"""
    if not isinstance(path, str):
        return False
    expected = Path(path.replace("\\", "/"))
    actual = file.absolute()
    if expected.is_absolute():
        return expected == actual
    return bool(expected.parts) and Path(*actual.parts[-len(expected.parts):]) == expected


def _clip(p, ledger, *, ambiguous=False):
    """只展示能对应到当前文件的账本提示。文件完整性仍由 ledger_check 检查。"""
    match = CLIP.fullmatch(p.stem)
    if not match:
        return "片段", "未登记", ""
    label = f"段 {match[1]}"
    number, version = _file_key(p)
    meta = ledger.get(number)
    if not meta:
        return label, "未登记", ""
    gate = meta["gate"]
    ref = meta["adopted"] if gate == "approved" else meta["current"]
    if gate not in ledger_check.GATE_VALUES:
        return label, "待核对", ""
    if not isinstance(ref, dict) or not (ref.get("path") or _number(ref.get("version"))):
        status = {"pending": "待审核", "revise": "本段需修改", "abandoned": "本段已放弃"}
        return label, status.get(gate, "待核对"), "未指明版本"
    path, v = ref.get("path"), _number(ref.get("version"))
    if path and not _matches_path(p, path):
        return label, "其他版本", ""
    if ref.get("version") is not None and (v is None or (version and v != version)):
        return label, "其他版本", ""
    if not path and (not version or ambiguous):
        return label, "待核对", "无法唯一对应版本"
    if gate == "approved":
        expected = v or version
        selected = []
        for row in meta["entries"]:
            if isinstance(row, dict):
                if expected and _number(row.get("version")) != expected:
                    continue
                if row.get("path") and not _matches_path(p, row["path"]):
                    continue
                if expected or row.get("path"):
                    selected.append(row)
            elif expected and _number(row) == expected:
                selected.append(row)  # 旧账本可能只保存版号列表。
        if len(selected) != 1:
            return label, "待核对", "未找到唯一的采用版本"
        record = selected[0]
        if isinstance(record, dict) and (record.get("archived") or record.get("visual_review") != "approve"):
            return label, "待核对", "采用版本与审核记录不一致"
        if not path or not isinstance(record, dict):
            return label, "待核对", "缺少采用路径或记录"
        hashes = [r["sha256"] for r in (ref, record, meta["current"])
                  if isinstance(r, dict) and r.get("sha256") and _matches_path(p, r.get("path", path))]
        if not hashes or len(set(hashes)) != 1 or hashes[0] != ledger_check.sha256_file(p):
            return label, "待核对", "未绑定指纹或文件已变化"
    detail = f'{meta["versions"]} 个版本'
    if type(meta["duration"]) in (int, float):
        detail += f' · {meta["duration"]:g} 秒'
    return label, gate, detail


def _playlist(info, track, heading):
    links = []
    counts = Counter(_file_key(file) for file in info[track]) if track == "segments" else {}
    for i, p in enumerate(info[track], 1):
        badge = ""
        state = "whole"
        detail = ""
        if track == "segments":
            label, gate, detail = _clip(p, info["ledger_map"], ambiguous=counts[_file_key(p)] > 1)
            if p in info.get("states", {}):
                gate = "approved" if info["states"][p] == "pass" else "pending"
                detail = "已核对本次送审指纹"
            cls = "ok" if gate == "approved" else "bad" if gate in ("revise", "本段需修改") else "warn"
            state = {"approved": "approved", "其他版本": "other", "abandoned": "other",
                     "本段已放弃": "other"}.get(gate, "pending")
            meaning = {"approved": "账本已通过", "revise": "需修改", "pending": "待审核",
                       "abandoned": "已放弃"}.get(gate, gate)
            badge = f'<span class="badge {cls}">{meaning}</span>'
        else:
            label = f"整片 {i:02d}"
        src = html.escape(rel_html(p, info["out_dir"]))
        extra = f'<small>{html.escape(detail)}</small>' if detail else ""
        links.append(f"""<li><a class="clip" href="{src}" data-track="{track}" data-state="{state}">
          <span class="cue">{ui.icon('play')}</span><span class="caption"><b>{label}</b>{badge}
          <span class="name">{html.escape(p.name)}</span>{extra}</span><span class="seen"></span></a></li>""")
    empty = "" if links else '<p class="empty">还没有文件</p>'
    return f"""<section class="queue" id="{track}"><h3>{heading}<span>{len(links)}</span></h3>
        <ol>{''.join(links)}</ol>{empty}</section>"""


def _checklist(track, items):
    boxes = "".join(f'<label><input type="checkbox">{html.escape(item)}</label>' for item in items)
    return f'<div class="boxes" data-checks="{track}" hidden>{boxes}</div>'


def render_html(info, title):
    esc = html.escape
    whole, segments = info["whole"], info["segments"]
    meta = f'{len(whole)} 个整片 · {len(segments)} 个片段'
    status = "两轨就绪" if info["ready"] else "有轨未就绪"
    tone = "good" if info["ready"] else "attention"
    gaps = "".join(f'<li>{esc(gap)}</li>' for gap in info["gaps"])
    notice = f'<ul class="gaps">{gaps}</ul>' if gaps else ""
    nav = f'<a href="{esc(info["index"])}">{ui.icon("back")}全部剧集</a>' if info.get("index") else ""
    nav += '<a href="#library">查看片单</a>'
    if "history" in info or info.get("other"):
        url = rel_html(info["folder"] / "审核" / versions.HISTORY, info["out_dir"])
        nav += f'<a href="{esc(url)}">历史版本对比</a>'
    deck = '<section class="panel empty"><h2>等待加入视频</h2><p>出片并拼接后，重新生成本页。</p></section>'
    if whole or segments:
        first = (whole or segments)[0]
        src = esc(rel_html(first, info["out_dir"]))
        deck = f"""<section class="deck" id="viewer" aria-label="审片播放器">
        <video id="player" aria-label="当前审片视频" controls playsinline preload="metadata" src="{src}"></video>
        <div class="playing"><h2 id="current">{esc(first.name)}</h2>
        <a id="file" href="{src}">{ui.icon('open')}打开原片</a></div>
        <div class="tools" id="transport" hidden>
          <button id="prev">{ui.icon('prev')}上一条</button><button class="primary" id="next">下一条{ui.icon('next')}</button>
          <button id="replay">{ui.icon('repeat')}重播</button>{ui.speed()}</div>
        <p id="feedback" class="feedback" role="status"></p>
        <section class="panel checklist" id="checklist" hidden><div class="checkhead"><h3>本次查看</h3>
          <span id="count" class="good" role="status"></span></div>
          {_checklist('whole', WHOLE_CHECKS)}{_checklist('segments', SEGMENT_CHECKS)}
          <p class="hint">按文件临时勾选，刷新后清空。请另行登记正式审片结论。</p></section>
        <noscript>可从片单打开原片。整片核对{'、'.join(WHOLE_CHECKS)}。逐段核对{'、'.join(SEGMENT_CHECKS)}。</noscript>
        </section>"""
    filters = ""
    if whole or segments:
        filters = """<div id="filters" hidden><input type="search" placeholder="查段号或文件名" aria-label="查段号或文件名" id="find">
        <select aria-label="筛选片单" id="filter"><option value="all">全部文件</option>
        <option value="todo">未勾完</option><option value="pending">待核对片段</option>
        <option value="approved">账本已通过</option></select>
        <p id="matches" role="status"></p><button hidden id="reset">清空筛选</button></div>"""
    content = f"""<div class="intro"><div><h1>{esc(title)}</h1><p>先看整片的衔接与音轨，再逐段核对人物、动作和道具。</p></div>
        <span class="status {tone}">{ui.icon('check' if info['ready'] else 'alert')}{status}</span></div>
        {notice}<div class="split">{deck}
        <aside class="panel" id="library"><h2>{ui.icon('list')} 审看片单</h2>{filters}
        {_playlist(info, 'whole', '轨一 · 整片')}{_playlist(info, 'segments', '轨二 · 逐段')}</aside></div>
        <footer>就绪表示本轮可审看。正式结论以终审门禁重新核对的文件为准。
        <br>切换片单可用 Shift + ← / →。页面生成于 {now_str()}。</footer>"""
    return ui.page("双轨审核", str(title), content, meta=meta, nav=nav, marker=MARKER, css=REVIEW_CSS,
                   script=ui.CONTROLS + REVIEW_JS if whole or segments else "")


REVIEW_CSS = """
.gaps{list-style:none;padding:10px 16px;border-left:3px solid var(--gold);color:var(--warm);
background:#29241a;margin-bottom:16px;font-size:14px}.playing,.checkhead,.clip,.queue h3{display:flex;align-items:center;gap:12px}
.playing,.checkhead,.queue h3{justify-content:space-between}.playing{margin-top:12px}.playing h2{font-weight:600;font-size:17px}
.playing a{flex-shrink:0;padding:8px 0;font-size:14px;text-decoration:none;display:flex;align-items:center;gap:6px}
.checklist{margin-top:16px;padding:16px}.checkhead span,.seen,.queue h3 span{font:14px var(--mono)}
.boxes{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px}.boxes label{display:flex;gap:8px;align-items:center;
border:1px solid var(--edge);border-radius:8px;padding:8px 12px;font-size:14px;min-height:42px}
.boxes input{width:17px;height:17px;margin:0}.boxes label:has(input:checked){border-color:var(--green);color:var(--light);background:var(--tint)}
#filters{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:8px;margin-top:16px;align-items:center}
#filters p{font-size:13px}#filters input{width:100%}#filters select{padding:8px}
.queue h3{color:var(--muted);margin:20px 0 8px;font-size:14px}.queue ol{list-style:none;padding:0}
.clip{padding:12px;border:1px solid transparent;border-top-color:var(--line);color:var(--text);text-decoration:none;gap:10px}
.clip[aria-current=true]{border:1px solid var(--green);background:var(--tint);border-radius:8px}
.cue{border-radius:50%;width:32px;height:32px;display:grid;place-items:center;background:var(--raised);color:var(--muted);flex-shrink:0}
.clip[aria-current=true] .cue{background:var(--green);color:#0b2118}.clip:hover:not([aria-current]){background:var(--raised)}
.caption{display:flex;align-items:center;flex-wrap:wrap;gap:3px 12px;min-width:0;flex:1}
.name,.caption small{width:100%;color:var(--muted);font-size:13px}.seen,.ok{color:var(--light)}.seen:empty{display:none}
.badge{font-size:12px}.clip[aria-current=true] .badge{color:var(--text)}
.bad{color:var(--bad)}.warn{color:var(--warm)}.empty{padding-block:16px}
@media(min-width:781px) and (max-width:1060px){#filters{grid-template-columns:minmax(0,1fr)}}
@media(min-width:961px) and (min-height:800px){.deck video{height:min(46vh,550px)}}
@media(max-width:780px){.playing{flex-wrap:wrap;gap:0 12px}.tools button{padding:8px 10px}
.boxes label{flex:1 1 120px;min-height:44px}.boxes{gap:6px}.deck video{scroll-margin-top:12px}}
@media(max-width:480px){#filters{grid-template-columns:minmax(0,1fr)}.clip{padding:10px 6px}.deck .tools{display:grid;
grid-template-columns:repeat(2,minmax(0,1fr))}.speed{justify-content:center}.caption{gap:4px 8px}.cue{width:26px;height:26px}}
"""

REVIEW_JS = """
const video=$('#player'), links=$$('.clip'), prev=$('#prev'), next=$('#next');
const find=$('#find'), filter=$('#filter'), feedback=$('#feedback'), checked=new Map();
const order=new Map(links.map((link,i)=>[link,i]));
let current, visible=[], session=0;
const applySpeed=speedControl([video]);
const boxes={whole:$$('[data-checks="whole"] input'),segments:$$('[data-checks="segments"] input')};
function selectedBoxes(link){return boxes[link.dataset.track];}
function progress(link){
  const done=checked.get(link)?.size||0, total=selectedBoxes(link).length;
  $('.seen',link).textContent=done?done+'/'+total:'';
  if(link===current)$('#count').textContent=done+' / '+total;
  return done===total;
}
function update(){
  const query=find.value.trim().toLowerCase().replace(/\\s/g,'');
  visible=links.filter(link=>{
    const match=$('.caption',link).textContent.toLowerCase().replace(/\\s/g,'').includes(query);
    const ok=filter.value==='all'||(filter.value==='todo'?!progress(link):filter.value===link.dataset.state);
    link.parentElement.hidden=!(match&&ok);
    return match&&ok;
  });
  for(const group of $$('.queue')){
    group.hidden=!visible.some(link=>group.contains(link))&&!!group.querySelector('li');
    $('h3 span',group).textContent=String(visible.filter(link=>group.contains(link)).length);
  }
  const excluded=current&&!visible.includes(current);
  $('#matches').textContent=(visible.length?'显示 '+visible.length+' / '+links.length+' 条':'没有匹配的文件')+
    (excluded?' · 当前播放在筛选外':'');
  $('#reset').hidden=!query&&filter.value==='all';
  prev.disabled=!adjacent(-1);next.disabled=!adjacent(1);
}
function adjacent(dir){
  const index=order.get(current);
  return dir>0?visible.find(link=>order.get(link)>index):[...visible].reverse().find(link=>order.get(link)<index);
}
function showError(){message(feedback,'暂时无法播放，请检查文件位置或用本地播放器打开原片。',true);}
function select(link,move=true){
  if(!link)return;
  session++;
  if(current)current.removeAttribute('aria-current');
  current=link;link.setAttribute('aria-current','true');
  if(video.getAttribute('src')!==link.getAttribute('href')){
    video.pause();video.src=link.getAttribute('href');video.load();
  }
  $('#current').textContent=$('.name',link).textContent;
  $('#file').href=link.getAttribute('href');
  for(const row of $$('.boxes'))row.hidden=row.dataset.checks!==link.dataset.track;
  selectedBoxes(link).forEach((box,i)=>box.checked=!!checked.get(link)?.has(i));
  progress(link);update();applySpeed();
  message(feedback,'第 '+(order.get(link)+1)+' / '+links.length+' 条 · '+$('.caption b',link).textContent+' · 已选中');
  if(video.error)showError();
  if(move)reveal(video,link);
}
for(const link of links)link.addEventListener('click',e=>{
  if(e.ctrlKey||e.metaKey||e.altKey||e.shiftKey)return;
  e.preventDefault();select(link);
});
for(const row of $$('.boxes'))row.addEventListener('change',()=>{
  const marks=new Set();
  selectedBoxes(current).forEach((box,i)=>{if(box.checked)marks.add(i);});
  checked.set(current,marks);progress(current);update();
});
find.oninput=filter.onchange=update;
$('#reset').onclick=()=>{find.value='';filter.value='all';update();find.focus();};
prev.onclick=()=>select(adjacent(-1));next.onclick=()=>select(adjacent(1));
$('#replay').onclick=async()=>{
  const id=++session;
  try{video.currentTime=0;await video.play();}catch{if(session===id)showError();}
};
video.addEventListener('error',showError);
for(const id of ['#transport','#filters','#checklist'])$(id).hidden=false;
browse(prev,next);select(links[0],false);
"""


def episode_dirs(shots: Path):
    """多集形态：07_分镜/ 下的集目录（名字形如 第1集 / 第02集 / ep3）。

    单条形态（短视频）没有集子目录，此时返回空列表——调用方按单条处理。
    """
    pat = re.compile(r"^(第\s*\d+\s*集|ep\d+)$", re.IGNORECASE)
    return sorted([p for p in shots.iterdir()
                   if p.is_dir() and pat.match(p.name) and p.name != "审核"],
                  key=_sort_key)


def render_index(pages, root_title):
    """多集入口只表示文件是否到齐，不能替代审片。"""
    rows = []
    ready_count = sum(row[2] for row in pages)
    for i, (name, rel, ready, n_seg, n_whole) in enumerate(pages):
        state = "两轨就绪" if ready else "有轨未就绪"
        missing = "、".join(text for text, count in (("整片", n_whole), ("逐段", n_seg)) if not count)
        gap = f" · 缺{missing}" if missing else ""
        tone, symbol = ("good", "check") if ready else ("attention", "alert")
        rows.append(f"""<li class="{tone}"><a href="{html.escape(rel)}" aria-describedby="tracks-{i}">
        <b>{html.escape(name)}</b><span id="tracks-{i}">{n_whole} 片 · {n_seg} 段</span>
        <span class="{tone}">{ui.icon(symbol)} {state}{gap}</span>{ui.icon('go')}</a></li>""")
    filters = ""
    if 0 < ready_count < len(pages):
        filters = f"""<input class="sr" id="gaps" type="checkbox"><label for="gaps">只看有缺口的剧集 · {len(pages)-ready_count}</label>"""
    content = f"""<div class="intro"><div><h1>{html.escape(str(root_title))}</h1>
    <p>打开一集核对整片与片段。两轨就绪仅表示文件到齐。</p></div></div>
    <section class="panel"><h2>剧集片单</h2>{filters}<ul>{''.join(rows)}</ul></section>
    <footer>生成于 {now_str()} · 在各集审核页可返回本入口。</footer>"""
    return ui.page("双轨审核总入口", str(root_title), content, media=False, marker=INDEX_MARKER,
                   meta=f"{ready_count} / {len(pages)} 集两轨就绪", css="""
    .wrap{max-width:1056px}h2,label{display:inline-block}label{margin-left:16px;color:var(--warm);
    padding:10px 14px;background:var(--code);border-radius:8px;border:1px solid var(--edge)}
    #gaps:checked+label{border-color:var(--warm)}#gaps:checked+label:before{content:"✓ "}
    #gaps:checked~ul .good{display:none}ul{padding:0;list-style:none;margin-top:16px}
    li a{display:grid;grid-template-columns:1fr 1fr 1.5fr auto;gap:12px;align-items:center;
    padding:18px 12px;border-top:1px solid var(--line);text-decoration:none;color:var(--text)}
    li a:hover{background:var(--raised)}li a span{color:var(--muted);font-size:14px}
    @media(max-width:600px){li a{grid-template-columns:1fr auto auto;padding:14px 4px}
    li a span:nth-child(3){grid-row:2;grid-column:1/-1}label{display:block;margin:10px 0 0}}
    @media print{label{display:none}#gaps:checked~ul li.good{display:list-item}}
    """)


def _check_output(path, *, index=False):
    """仅刷新同类生成页。写前核对目录与文件，防止链接或手填 --out 覆盖其他产物。"""
    if path.suffix.lower() not in (".html", ".htm"):
        raise ValueError("审核页请使用独立的 .html 或 .htm 文件，已保留原文件。")
    for part in (path, *path.absolute().parents):
        if part.is_symlink() or (hasattr(part, "is_junction") and part.is_junction()):
            raise ValueError(f"审核页输出路径不能经过链接或目录联接：{part}")
    if not path.exists():
        return
    if not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError(f"审核页必须是独立文件：{path}")
    with path.open("rb") as stream:
        head = stream.read(65536)
    marker = INDEX_MARKER if index else MARKER
    old = ("<title>双轨审核总入口 · ", "每集一个双轨审核页 · 生成于") if index else (
        "<title>双轨审核 · ", "整片轨看段间，逐段轨看单镜")
    if head and marker.encode() not in head and not all(s.encode() in head for s in old):
        raise ValueError(f"保留已有文件，请选择其他审核页路径：{path}")


def _write_page(path, body, *, index=False):
    _check_output(path, index=index)
    path.parent.mkdir(parents=True, exist_ok=True)
    with atomic_writer(path) as stream:
        stream.write(body)


def _history_page(info):
    if "history" not in info and not info.get("other"):
        return
    folder = info["folder"]
    base = folder / "审核"
    out = base / versions.HISTORY
    rows = []

    def add(path, label):
        url = html.escape(rel_html(path, base))
        rows.append(f'<li><a href="{url}">{html.escape(label)} · {html.escape(path.name)}</a></li>')

    for path in info.get("other", []):
        add(path, "旧项目 · 未选用")
    if info.get("history"):
        root = state_io.shot_project(folder)[0]
        entries = history_index.entries(root)
        for row in reversed(info["history"]):
            status = {"pass": "曾通过", "fail": "驳回", "provisional": "暂定"}.get(row.get("verdict"), "未采用")
            label = f'{row["shot"]} · v{row["version"]:03d} · {row.get("reason", status)}'
            try:
                target = history_index.resolve(root, row["path"], row["sha256"], _rows=entries)
                add(root / target, label)
            except (ValueError, OSError):
                rows.append(f"<li>{html.escape(label)} · 文件失效，请核对位置与摘要</li>")
    items = "".join(rows) or "<li>暂无历史版本</li>"
    content = f'<h1>历史版本对比</h1><p>仅供复核。下列文件不进入当前播放列表。</p><ol>{items}</ol>'
    _write_page(out, ui.page("历史版本对比", folder.name, content, marker=MARKER))


def _playback(info):
    folder = info.get("folder")
    if not folder or folder.name != "04_分镜" or not versions.exists(folder):
        return
    dest = folder.parent / "02_项目/播放成片.html"
    if not dest.parent.is_dir() or dest.is_symlink():
        return
    if dest.exists():
        with dest.open("rb") as stream:
            if MARKER.encode() not in stream.read(1024):
                return  # 旧工程可能有自定义播放页，保留并交给 files --refs 检查。
    elif not info.get("delivered"):
        return
    content = "<h1>当前版本待验收</h1><p>请在双轨审核页核对进度。</p>"
    if info.get("delivered"):
        movie = info["whole"][0]
        src = html.escape(rel_html(movie, dest.parent))
        content = (f'<h1>{html.escape(movie.stem)}</h1>'
                   f'<video controls playsinline preload="metadata" src="{src}"></video>'
                   f'<p><a href="{src}" download>下载核准成片</a></p>')
    review = html.escape(rel_html(folder / "审核" / OUT_NAME, dest.parent))
    _write_page(dest, ui.page("播放成片", folder.parent.name, content, marker=MARKER,
                              nav=f'<a href="{review}">双轨审核</a>',
                              css="video{width:100%;max-height:75vh;background:#101114}"))


def _render(out, info, title):
    if "history" in info or info.get("other"):
        if out.resolve() == (info["folder"] / "审核" / versions.HISTORY).resolve():
            raise ValueError("不能覆盖历史版本对比入口")
    _check_output(out)
    _history_page(info)
    _write_page(out, render_html(info, title))
    if info.get("folder") and out == info["folder"] / "审核" / OUT_NAME:
        _playback(info)


def refresh_unit(folder):
    info = collect(folder)
    out = folder / "审核" / OUT_NAME
    info["out_dir"] = out.parent
    index = folder.parent / "审核" / INDEX_NAME
    if folder.parent.name == "07_分镜" and index.is_file():
        info["index"] = rel_html(index, out.parent)
    _render(out, info, folder.parent.name if folder.name == "04_分镜" else folder.name)


def refresh_history(root):
    if state_io.commerce_project(root):
        if __package__:
            from . import commerce
        else:
            import commerce
        return commerce.refresh_history(root)
    for folder in versions.units(root):
        _history_page(collect(folder))


def _summary(info, out):
    return {"segments": len(info["segments"]), "whole": len(info["whole"]),
            "ready": info["ready"], "gaps": info["gaps"], "out": str(out)}


def run_batch(shots: Path, title, args):
    """多集形态先核对全部目标。--json 和 --no-write 都不落页。"""
    eps = episode_dirs(shots)
    if not eps:
        print(f"未找到集目录（{shots} 下无 第N集/）")
        return 2
    custom = getattr(args, "out", None)
    idx = Path(custom) if custom else shots / "审核" / INDEX_NAME
    jobs = [(ep, collect(ep), ep / "审核" / OUT_NAME) for ep in eps]
    all_ready = all(info["ready"] for _, info, _ in jobs)
    if getattr(args, "json", False):
        rows = [{"episode": ep.name, **_summary(info, out)} for ep, info, out in jobs]
        print(json.dumps({"ready": all_ready, "out": str(idx), "episodes": rows}, ensure_ascii=False, indent=2))
        return 0 if all_ready else 1
    write = not getattr(args, "no_write", False)
    if write:
        _check_output(idx, index=True)
        for _, _, out in jobs:
            if idx.resolve() == out.resolve():
                raise ValueError("总入口与单集审核页不能使用同一路径。")
            _check_output(out)
    pages = []
    for ep, info, out in jobs:
        if write:
            info["out_dir"] = out.parent
            info["index"] = rel_html(idx, out.parent)
            _render(out, info, f"{title} · {ep.name}")
        pages.append((ep.name, rel_html(out, idx.parent), info["ready"], len(info["segments"]), len(info["whole"])))
        mark = "就绪" if info["ready"] else "未就绪"
        print(f"  {ep.name}: {len(info['segments'])} 段 · {len(info['whole'])} 片 · {mark}")
    if write:
        _write_page(idx, render_index(pages, title), index=True)
        print(f"\n已生成 {len(pages)} 集审核页 + 总入口：{idx}")
    else:
        print("\n（--no-write：未写文件）")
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
    ap.add_argument("--out", default=None, help="单页或 --all 总入口的 HTML 路径，默认保存在审核目录")
    ap.add_argument("--title", default=None, help="页面标题（默认取项目目录名）")
    ap.add_argument("--all", action="store_true", help="多集形态：每集一页 + 总入口页")
    ap.add_argument("--json", action="store_true", help="只输出摘要，不生成页面")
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
        try:
            return run_batch(shots, args.title or shots.parent.name, args)
        except (OSError, ValueError) as exc:
            print(f"审核页未能全部生成：{exc}", file=sys.stderr)
            return 2

    try:
        if shots.name == "04_分镜" and state_io.commerce_project(shots.parent) and (
                versions.exists(shots) or not any((shots / "视频段").glob("*.mp4"))):
            if __package__:
                from . import commerce
            else:
                import commerce
            if args.out:
                raise ValueError("带货审片沿用专用时间段页面，请勿另设输出路径")
            report = commerce.review_page(shots.parent, apply=not (args.no_write or args.json))
            print(json.dumps(report, ensure_ascii=False) if args.json else report["out"])
            return 0 if report["ready"] else 1
        info = collect(shots)
    except (OSError, ValueError) as exc:
        if args.json:
            print(json.dumps({"ready": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"无法读取审核文件：{exc}", file=sys.stderr)
        return 2
    title = args.title or (shots.parent.name if shots.name in ("07_分镜", "04_分镜") else shots.name)
    out = Path(args.out) if args.out else shots / "审核" / OUT_NAME
    info["out_dir"] = out.parent
    summary = _summary(info, out)
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if info["ready"] else 1

    print(f"分镜目录：{shots}")
    print(f"整片轨：{len(info['whole'])} 片")
    print(f"逐段轨：{len(info['segments'])} 段")
    if info["gaps"]:
        print("\n需要核对：")
        for g in info["gaps"]:
            print(f"  - {g}")

    if args.no_write:
        print("\n（--no-write：未写文件）")
        return 0 if info["ready"] else 1

    try:
        _render(out, info, title)
    except (OSError, ValueError) as exc:
        print(f"审核页未生成：{exc}", file=sys.stderr)
        return 2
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

        # 4 生成 HTML：含两条轨标题、两个片段入口和一个共用播放器
        info["out_dir"] = shots / "审核"
        page = render_html(info, "测试项目")
        assert "轨一 · 整片" in page and "轨二 · 逐段" in page
        # 段号从文件名提取（段01_v001 → 01），渲染为「段 01」
        assert "段 01" in page and "段 02" in page, page[:400]
        assert "段01_v001.mp4" in page and page.count("<video ") == 1
        assert rel_html(info["segments"][0], info["out_dir"]).startswith("../")
        # 转义检查：标题里的尖括号必须被转义
        page2 = render_html(info, "<script>x</script>")
        assert "<script>x</script>" not in page2, "标题未转义"

        # 5 账本 gate 影响徽章样式
        led = {"schema": 1, "kind": "episode_ledger",
               "episodes": [{"episode": 1, "shots": [
                   {"shot_number": "1", "gate": {"decision": "approved"},
                    "versions": [{"version": 1, "path": "视频段/段01_v001.mp4", "visual_review": "approve"}],
                    "adopted": {"version": 1, "path": "视频段/段01_v001.mp4",
                                "sha256": ledger_check.sha256_file(shots / "视频段/段01_v001.mp4")}},
                   {"shot_number": "2", "gate": {"decision": "revise"},
                    "versions": [1, 2]}]}]}
        (shots / "_ledger.json").write_text(json.dumps(led, ensure_ascii=False),
                                            encoding="utf-8")
        info = collect(shots)
        info["out_dir"] = shots / "审核"
        page3 = render_html(info, "t")
        assert 'badge ok">账本已通过' in page3, "approved 徽章样式错"
        assert '段02_v001.mp4' not in page3 and not info["ready"], "驳回片段不得进入当前播放队列"

        # 6 未 approved 时 gaps 报出账本缺口
        assert any("账本已通过 1 / 2 段" in g for g in info["gaps"]), info["gaps"]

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
        expected = rel_html(multi / "第1集" / "审核" / OUT_NAME, index.parent)
        assert f'href="{expected}"' in idx_html, idx_html[:600]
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
