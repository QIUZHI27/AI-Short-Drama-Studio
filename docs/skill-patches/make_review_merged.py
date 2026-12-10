# -*- coding: utf-8 -*-
"""人物替换一采 · 合一审核页

一张页面同时承载双轨审核：
  第一轨（整片）：顶部播放器 + 逐段帧数核对表
  第二轨（逐片）：下方逐段源片 vs 成片并排播放器 + 提示词

用法：
    python make_review_merged.py "<项目目录>"
输出：
    <项目>/04_审核/一采审核.html
"""
from __future__ import annotations

import html
import json
import subprocess
import sys
from pathlib import Path


def probe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "stream=codec_type,codec_name,nb_frames,duration,width,height",
                        "-of", "json", str(path)],
                       capture_output=True, text=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    d = json.loads(r.stdout)
    v = next((x for x in d["streams"] if x["codec_type"] == "video"), {})
    a = [x for x in d["streams"] if x["codec_type"] == "audio"]
    return {
        "frames": int(v.get("nb_frames") or 0),
        "duration": float(v.get("duration") or 0),
        "width": v.get("width"),
        "height": v.get("height"),
        "audio_codec": a[0].get("codec_name") if a else None,
    }


def build_clip(proj: Path, seg: dict) -> str:
    label = seg["label"]
    gen = proj / "03_一采" / f"{label}.mp4"
    if not gen.is_file():
        return (f'<div class="clip pending" id="c{label}"><h3>段 {html.escape(label)}</h3>'
                f'<p class="meta">尚未生成</p></div>')
    info = probe(gen)
    prompt_path = (seg.get("prompt") or {}).get("path")
    prompt_text = Path(prompt_path).read_text(encoding="utf-8") if prompt_path and Path(prompt_path).is_file() else ""
    return f"""
<div class="clip" id="c{label}">
  <h3>段 {html.escape(label)} <span class="meta">{info['frames']} 帧 / {info['duration']:.2f}s</span></h3>
  <div class="pair">
    <div><h4>源片</h4><video controls preload="metadata" src="../01_切片/{label}.mp4"></video></div>
    <div><h4>成片</h4><video controls preload="metadata" src="../03_一采/{label}.mp4"></video></div>
  </div>
  <details><summary>提示词</summary><pre>{html.escape(prompt_text)}</pre></details>
</div>"""


def main(project: str):
    proj = Path(project).resolve()
    state = json.loads((proj / "project.json").read_text(encoding="utf-8"))
    review_dir = proj / "04_审核"
    review_dir.mkdir(exist_ok=True)

    film = review_dir / "一采成片.mp4"
    cuts_path = proj / "分析" / "剪切" / "cuts.json"
    expected = {}
    if cuts_path.is_file():
        cuts = json.loads(cuts_path.read_text(encoding="utf-8"))
        expected = {s["label"]: s["owner_frames"] for s in cuts["segments"]}

    # ── 第一轨
    rows, all_ok = [], True
    for seg in state["segments"]:
        label = seg["label"]
        exp = expected.get(label)
        clip = proj / "03_一采" / f"{label}.mp4"
        act = probe(clip)["frames"] if clip.is_file() else None
        ok = act == exp
        all_ok = all_ok and ok
        rows.append(f'<tr><td>{html.escape(label)}</td><td>{exp}</td>'
                    f'<td{" class=bad" if not ok else ""}>{act}</td>'
                    f'<td{" class=bad" if not ok else ""}>{"✓" if ok else "✗"}</td></tr>')

    if film.is_file():
        fi = probe(film)
        total_exp = sum(expected.values()) if expected else 0
        track1 = f"""
<section id="track1">
  <h2>第一轨 · 整片<span class="tag">段间跳变 / 色温 / 人物大小 / 动作衔接 / 音轨连续性 / 总时长</span></h2>
  <p class="meta">{fi['width']}×{fi['height']} ｜ {fi['frames']} 帧 ｜ {fi['duration']:.3f}s ｜ 音轨 {html.escape(fi['audio_codec'] or '无')}
   ｜ 期望总帧 {total_exp} ｜ 逐段 {'全部一致' if all_ok else '存在不一致'}</p>
  <video controls preload="metadata" src="一采成片.mp4"></video>
  <details><summary>逐段帧数核对（{len(rows)} 段）</summary>
  <table><thead><tr><th>段</th><th>期望</th><th>实际</th><th>一致</th></tr></thead><tbody>{''.join(rows)}</tbody></table>
  </details>
</section>"""
    else:
        track1 = ('<section id="track1"><h2>第一轨 · 整片</h2>'
                  '<p class="meta">尚未生成 一采成片.mp4</p></section>')

    clips = "\n".join(build_clip(proj, seg) for seg in state["segments"])
    nav = "".join(f'<a href="#c{seg["label"]}">{seg["label"]}</a>' for seg in state["segments"])

    page = f"""<!doctype html>
<meta charset="utf-8">
<title>人物替换 · 一采审核</title>
<style>
:root{{color-scheme:dark}}
body{{background:#0f172a;color:#e5e7eb;font:15px/1.65 system-ui,"Microsoft YaHei",sans-serif;max-width:1400px;margin:0 auto;padding:22px}}
h1{{font-size:22px;margin:0 0 4px}}
h2{{font-size:16px;margin:0 0 10px}}
h3{{font-size:14px;margin:0 0 8px;color:#93c5fd}}
h4{{font-size:11px;margin:0 0 5px;color:#94a3b8;font-weight:500}}
.lead{{color:#94a3b8;font-size:13px;margin:0 0 18px}}
section{{background:#1e293b;border:1px solid #334155;border-radius:11px;padding:16px 18px;margin:0 0 18px}}
.meta{{color:#94a3b8;font-size:12px;font-weight:400}}
video{{width:100%;background:#000;border-radius:6px;display:block}}
.pair{{display:grid;grid-template-columns:1fr 1fr;gap:12px}}
@media(max-width:900px){{.pair{{grid-template-columns:1fr}}}}
.clip{{background:#1e293b;border:1px solid #334155;border-radius:10px;padding:14px 16px;margin:0 0 12px}}
.clip.pending{{border-color:#4b3a1f;background:#231c10}}
details{{margin-top:10px}}
summary{{cursor:pointer;color:#7dd3fc;font-size:12px}}
pre{{background:#0b1120;border:1px solid #334155;border-radius:6px;padding:11px;white-space:pre-wrap;font-size:11.5px;line-height:1.55;max-height:280px;overflow:auto}}
table{{border-collapse:collapse;width:100%;font-size:12px;margin-top:8px}}
th,td{{border:1px solid #334155;padding:4px 9px;text-align:left}}
th{{background:#0b1120;color:#94a3b8}}
td.bad{{color:#f87171;font-weight:600}}
.tag{{display:inline-block;font-size:10.5px;padding:2px 8px;border-radius:9px;background:#334155;color:#cbd5e1;margin-left:8px;vertical-align:middle;font-weight:400}}
.nav{{margin:0 0 16px;font-size:12.5px}}
.nav a{{color:#7dd3fc;text-decoration:none;margin-right:14px}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(58px,1fr));gap:5px;margin-top:8px}}
.grid a{{background:#0b1120;border:1px solid #334155;border-radius:5px;padding:4px 0;text-align:center;color:#cbd5e1;font-size:11.5px;text-decoration:none}}
</style>

<h1>人物替换 · 一采审核</h1>
<p class="lead">双轨合一。第一轨看整片（段间接缝、节奏、音轨连续性）；第二轨逐片对照源片与成片（换人质量、崩脸、动作与手部保留）。两轨都过才记录审核通过。</p>
<div class="nav"><a href="#track1">↓ 第一轨 · 整片</a><a href="#track2">↓ 第二轨 · 逐片</a></div>

{track1}

<section id="track2">
  <h2>第二轨 · 逐片对照<span class="tag">换人质量 / 崩脸 / 动作与道具手部</span></h2>
  <p class="meta">左＝源片切片，右＝一采成片，共 {len(state['segments'])} 段。点段号跳转。</p>
  <div class="grid">{nav}</div>
</section>

{clips}
"""
    (review_dir / "一采审核.html").write_text(page, encoding="utf-8")

    for old in ("双轨审核.html", "逐片审核.html"):
        p = review_dir / old
        if p.is_file():
            p.write_text(
                '<!doctype html><meta charset="utf-8"><title>已合并</title>'
                '<style>body{background:#0f172a;color:#e5e7eb;font:15px system-ui;'
                'display:flex;align-items:center;justify-content:center;height:100vh;margin:0}</style>'
                '<div>审核页已合并 → <a style="color:#7dd3fc" href="一采审核.html">打开「一采审核.html」</a></div>',
                encoding="utf-8")

    print(f"已生成：{review_dir / '一采审核.html'}")
    print(f"整片 {'有' if film.is_file() else '缺'} ｜ 逐片 {len(state['segments'])} 段 ｜ 帧数校验 {'全通过' if all_ok else '有不一致'}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else ".")
