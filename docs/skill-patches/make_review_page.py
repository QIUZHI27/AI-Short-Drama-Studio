# -*- coding: utf-8 -*-
"""生成/更新逐片双轨审核页：每段并列源片切片与一采成片，附提示词全文。

用法：
    python make_review_page.py "<项目目录>"
输出：
    <项目>/04_审核/逐片审核.html
    <项目>/04_审核/审核清单.json
"""
from __future__ import annotations

import html
import json
import subprocess
import sys
from pathlib import Path

FPS = 24


def probe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "stream=codec_type,codec_name,nb_frames,duration",
                        "-of", "json", str(path)],
                       capture_output=True, text=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    d = json.loads(r.stdout)
    v = next((x for x in d["streams"] if x["codec_type"] == "video"), {})
    a = [x for x in d["streams"] if x["codec_type"] == "audio"]
    return {
        "frames": int(v.get("nb_frames") or 0),
        "duration": float(v.get("duration") or 0),
        "has_audio": bool(a),
        "audio_codec": a[0].get("codec_name") if a else None,
    }


def main(project: str):
    proj = Path(project).resolve()
    state = json.loads((proj / "project.json").read_text(encoding="utf-8"))
    out_dir = proj / "04_审核"
    out_dir.mkdir(exist_ok=True)

    blocks, manifest = [], []
    for seg in state["segments"]:
        label = seg["label"]
        src = proj / "01_切片" / f"{label}.mp4"
        gen = proj / "03_一采" / f"{label}.mp4"
        status = seg["status"]
        prompt_path = (seg.get("prompt") or {}).get("path")
        prompt_text = Path(prompt_path).read_text(encoding="utf-8") if prompt_path and Path(prompt_path).is_file() else ""

        entry = {"label": label, "status": status,
                 "prompt_revision": (seg.get("prompt") or {}).get("revision"),
                 "pins": (seg.get("prompt") or {}).get("pins")}
        if gen.is_file():
            entry["media"] = probe(gen)

        if not gen.is_file():
            blocks.append(
                f'<section class="pending"><h2>段 {html.escape(label)} · 待生成</h2>'
                f'<p class="note">该段尚未生成成片，暂无可审内容。</p></section>')
            manifest.append(entry)
            continue

        meta = entry["media"]
        # 用相对路径，HTML 放在 04_审核/ 下
        src_rel = html.escape(f"../01_切片/{label}.mp4")
        gen_rel = html.escape(f"../03_一采/{label}.mp4")

        blocks.append(f"""
<section>
  <h2>段 {html.escape(label)} · {html.escape(status)}</h2>
  <p class="meta">源片 {meta['frames']} 帧 / {meta['duration']:.3f}s ｜ 音轨 {html.escape(meta['audio_codec'] or '无')} ｜ 提示词 rev{entry['prompt_revision']} ｜ pins {html.escape(str(entry['pins'] or '留空'))}</p>
  <div class="pair">
    <div><h3>源片切片</h3><video controls preload="metadata" src="{src_rel}"></video></div>
    <div><h3>一采成片</h3><video controls preload="metadata" src="{gen_rel}"></video></div>
  </div>
  <details><summary>本段提示词全文（点击展开）</summary><pre>{html.escape(prompt_text)}</pre></details>
</section>""")
        manifest.append(entry)

    page = f"""<!doctype html><meta charset="utf-8"><title>人物替换 · 逐片审核</title>
<style>
body{{background:#111827;color:#e5e7eb;font:15px/1.6 system-ui,-apple-system,"Segoe UI",sans-serif;max-width:1400px;margin:0 auto;padding:24px}}
h1{{font-size:20px;margin:0 0 6px}}
.sub{{color:#9ca3af;font-size:13px;margin:0 0 22px}}
section{{background:#1a2233;border:1px solid #2b3650;border-radius:10px;padding:16px 18px;margin:0 0 18px}}
section.pending{{border-color:#4b3a1f;background:#231c10}}
h2{{font-size:15px;margin:0 0 8px;color:#93c5fd}}
h3{{font-size:12px;margin:0 0 6px;color:#9ca3af;font-weight:500}}
.meta{{color:#9ca3af;font-size:12px;margin:0 0 12px}}
.note{{color:#d1a35c;font-size:13px;margin:0}}
.pair{{display:grid;grid-template-columns:1fr 1fr;gap:14px}}
@media(max-width:900px){{.pair{{grid-template-columns:1fr}}}}
video{{width:100%;background:#000;border-radius:6px;display:block}}
details{{margin-top:12px}}
summary{{cursor:pointer;color:#6b9bd1;font-size:13px}}
pre{{background:#0d1420;border:1px solid #2b3650;border-radius:6px;padding:12px;white-space:pre-wrap;font-size:12px;line-height:1.55;max-height:340px;overflow:auto}}
</style>
<h1>人物替换 · 逐片双轨审核</h1>
<p class="sub">左＝源片切片，右＝一采成片。逐段核对：换人是否正确、有无重复人物、开头是否残留参考图排版、动作与站位是否跟随源片。共 {len(manifest)} 段。</p>
{''.join(blocks)}
"""
    (out_dir / "逐片审核.html").write_text(page, encoding="utf-8")
    (out_dir / "审核清单.json").write_text(
        json.dumps({"segments": manifest}, ensure_ascii=False, indent=1), encoding="utf-8")

    ready = sum(1 for m in manifest if m["status"] != "ready")
    print(f"已生成逐片审核页：{out_dir / '逐片审核.html'}")
    print(f"有片可审 {ready} 段 / 共 {len(manifest)} 段")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else ".")
