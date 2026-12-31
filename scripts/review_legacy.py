"""仅重建 v4.5.0 及以前的审片证据页，供逐字节校验。旧模板冻结，禁止用于新报告。"""
import html
from html import escape
from pathlib import Path
from urllib.parse import quote

if __package__:
    from . import generation_trace
else:
    import generation_trace

FPS = 24
WHOLE_CHECKS = ("段间接缝", "节奏", "色温一致性", "人物大小一致性", "音轨连续性", "总时长")


def _jump(time, frame, text, roi=None):
    region = ",".join(str(float(n)) for n in roi) if roi else ""
    label = f" · 帧 {int(frame)}" if frame else ""
    return (f'<button data-time="{float(time):.6f}" data-roi="{region}">'
            f'<b>{float(time):.3f}s{label}</b> {escape(text)}</button>')


def media_page(data, tag, *, depth=3):
    source = data["source"]
    signals, sem = data["signals"], data["semantics"]
    v = signals["video"]
    path = generation_trace.relative_path(source["path"])
    src = "../" * depth + quote(path, safe="/")
    title = f'{source["unit"]} / {source["shot"]} · 第 {source["attempt"]} 次' if "unit" in source else Path(path).name
    notes = []
    for f in data["findings"]:
        name = f'{f["rule"]}  {f["msg"]}'
        if "start" in f:
            if "end" in f:
                name += f' · 至 {f["end"]:.3f}s'
            link = _jump(f["start"], f.get("frame"), name)
        else:
            link = escape(name)
        notes.append(f'<li class="{f["level"]}">{link}<p>{escape(f["fix"])}</p></li>')
    if signals.get("omitted"):
        notes.append(f'<li>另有 {int(signals["omitted"])} 项因报告上限未展示，请人工复查全片。</li>')
    status = {"not_requested": "本次未启用", "unavailable": "无法检查", "invalid": "输入无效",
              "checked": sem.get("model") or "已测量"}.get(sem["status"], "未检查")
    blocks = []
    for e in sem["evidence"]:
        worst = e["worst"]
        roi = e["effective_roi"]
        kind = "正例与反例的余弦差" if e["kind"] == "text" else "余弦相似度"
        buttons = "".join(_jump(s["time"], s["frame"], f'{s["score"]:+.3f}', roi) for s in e["frames"])
        blocks.append(f'<article><h3>{escape(e["label"])}</h3><p>{kind} · 均值 {e["mean"]:+.3f}</p>'
                      f'{_jump(worst["time"], worst["frame"], "最低 " + format(worst["score"], "+.3f"), roi)}'
                      f'<details><summary>查看 {len(e["frames"])} 个采样点</summary>{buttons}</details></article>')
    summary = data["summary"]
    check = "检查已完成" if data["ok"] else "检查有缺项或失败"
    audio = "有音轨" if signals["audio"]["present"] else "无音轨"
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; media-src 'self' file:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>实片复核 · {escape(title)}</title><style>{STYLE}</style>
<main><header>短剧工作室　/　实片复核 <span>{check} · {summary['warn']} 提示 · {summary['fail']} 失败</span></header>
<h1>{escape(title)}</h1>
<div class="grid"><section><div id="monitor"><video id="clip" controls preload="metadata" playsinline src="{src}"></video><div id="roi" hidden></div></div>
<div class="meta">{v['width']} × {v['height']}　 ·　{v['frames']} 帧　 ·　{v['fps']:.3f} fps　 ·　{v['duration']:.3f}s　 ·　{audio}</div>
<p id="cursor" role="status">点击时间定位原片。绿色框标出模型实际观察的区域。</p>
<p>播放定位受浏览器与编码影响。精确核对以报告中的帧号、时间戳和原片为准。</p></section>
<aside><h2>需要复查</h2><ul>{''.join(notes) or '<li>未触发技术提示。请继续逐镜审片。</li>'}</ul>
<h2>抽样对照</h2><p>{escape(status)} · 低分只提示复查，不能据此认定穿帮。</p>
{''.join(blocks)}</aside></div>
<footer>报告 {tag}<br>原片 {source['sha256']}<br>仅供本地复核，未写入审片结论。</footer></main>
<script>{SCRIPT}</script></html>"""


STYLE = """
*{box-sizing:border-box}body{margin:0;background:#101718;color:#f5f4e9;font:15px/1.6 system-ui,"Microsoft YaHei",sans-serif}
main{max-width:1450px;margin:auto;padding:26px 4vw}h1{font-size:clamp(23px,3vw,36px);margin:24px 0;overflow-wrap:anywhere}
header,footer,.meta{color:#a9bbbc;font-size:13px;letter-spacing:.04em}header{border-bottom:1px solid #344245;padding-bottom:16px}
header span{float:right;color:#9be8c7}.grid{display:grid;grid-template-columns:1.75fr 1fr;gap:3.4vw;align-items:start}
section{position:sticky;top:20px}#monitor{position:relative;width:fit-content;margin:auto;max-width:100%}
video{max-height:66vh;max-width:100%;width:auto;display:block;background:#000}#roi{position:absolute;outline:2px solid #81f6ba;pointer-events:none}
h2{font-size:19px;margin:0 0 10px}h3{margin:0;font-size:16px}p{font-size:14px;color:#adbfbd;margin:6px 0 14px}
ul{padding:0;list-style:none;margin:0 0 25px}li,article{padding:14px 0;border-top:1px solid #344245;overflow-wrap:anywhere}
li{color:#ffd481}.FAIL{color:#ffa99e}.meta,#cursor{margin-top:14px}#cursor{color:#93e3c3}
button{font:inherit;color:inherit;border:1px solid #3f5151;background:#1c292a;border-radius:6px;cursor:pointer;text-align:left;padding:7px 10px;margin:0 4px 5px 0}
button:hover,button:focus-visible,button.active{outline:1px solid #8bf2c7;background:#243e38}b{font:600 13px monospace;color:#9be8c7}
summary{cursor:pointer;color:#b9cfca;margin:8px 0;font-size:13px}footer{margin-top:32px;border-top:1px solid #344245;padding-top:16px;overflow-wrap:anywhere}
@media(max-width:800px){.grid{display:block}section{position:static}header span{display:block;float:none}aside{margin-top:24px}}
"""
SCRIPT = """
const clip=document.querySelector('#clip'), box=document.querySelector('#roi'), msg=document.querySelector('#cursor');
let selected;
function seek(){
  if(!selected || !clip.readyState)return;
  clip.pause();
  clip.currentTime=Math.min(clip.duration,Math.max(0,Number(selected.dataset.time)));
}
clip.addEventListener('loadedmetadata',seek);
clip.addEventListener('error',()=>msg.textContent='无法播放，请确认原片位置与浏览器编码支持。');
document.querySelectorAll('button').forEach(b=>b.addEventListener('click',()=>{
  if(selected)selected.classList.remove('active');
  selected=b;b.classList.add('active');msg.textContent='已定位　'+b.textContent;
  box.hidden=!b.dataset.roi;
  if(!box.hidden){
    const [x,y,r,d]=b.dataset.roi.split(',').map(Number);
    Object.assign(box.style,{left:x*100+'%',top:y*100+'%',width:(r-x)*100+'%',height:(d-y)*100+'%'});
  }
  seek();
}));
"""


def commerce_page(edit, paths):
    """逐段与整片共用同一份实际成片，避免另编码一套失去字幕和声音的分段文件。"""
    esc = html.escape
    movie = "../../成片/" + Path(paths["artifact"]).name
    checks = " · ".join(WHOLE_CHECKS)
    cards, pictures = [], []
    images = {k: v["path"] for k, v in edit["sources"].items() if v["role"] == "image"}
    for asset_id, path in {**images, **edit["originals"]}.items():
        src = "../../../" + quote(path)
        pictures.append(f'<figure><a href="{src}"><img loading="lazy" src="{src}" alt="商品原图"></a>'
                        f'<figcaption>{esc(asset_id)}</figcaption></figure>')
    def evidence(cid):
        record = edit["evidence"].get(cid)
        if not record:
            return esc(cid)
        label = esc(f'{cid} · {record["text"]} · {record["locator"]}')
        path = record["path"]
        if Path(path).suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".pdf", ".txt", ".mp4", ".mov"}:
            return label + " · " + esc(path)
        return f'<a href="../../../{quote(path)}">{label}</a>'
    for s in edit["segments"]:
        a, z = s["output_start_frame"] / FPS, s["output_end_frame"] / FPS
        source = {"capture": "实拍", "generated": "生成", "image": "原图"}[s["source"]]
        frames = (f' · 源帧 [{s["start_frame"]}, {s["end_frame"]})' if s["start_frame"] is not None else "")
        group = f' · 证明组 {esc(s["proof_group"])}' if s["proof_group"] else ""
        price = f'<strong>报价　{esc(s["price_text"])}</strong>' if s["price_text"] else ""
        src = "../../../" + quote(edit["sources"][s["asset_id"]]["path"])
        cards.append(f"""<article>
<button data-start="{a:.6f}" data-end="{z:.6f}">▶ 镜 {esc(s['shot_number'])}　{a:g}–{z:g} 秒</button>
<b>{esc(s['purpose'])}</b>　{source} · <a href="{src}">{esc(s['asset_id'])}</a>{frames}{group}
<p>{esc(s['visual'])}</p>
<div>口播　{esc(s['spoken']) or '—'}</div><div>字幕　{esc(s['subtitle']) or '—'}</div>
<small>主张　{' / '.join(evidence(cid) for cid in s['claim_ids']) or '—'}</small>　{price}</article>""")
    return f"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>带货短片核验 · {esc(edit['sku_id'])}</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;background:#12202b;color:#edf5f6;font:16px/1.65 system-ui,"Microsoft YaHei",sans-serif}}
main{{max-width:1130px;margin:auto;padding:24px;display:grid;gap:24px;grid-template-columns:36% 1fr}}
aside{{position:sticky;top:18px;align-self:start}}video{{width:100%;height:68vh;display:block;background:#080d10}}
h1,h2{{font-size:21px;margin:8px 0}}a,small,figcaption{{color:#a5dcd9}}strong{{color:#ffdf88}}
p{{margin:.4em 0}}article,section{{background:#1c303d;border:1px solid #39505d;padding:16px;margin:0 0 12px;border-radius:12px;overflow-wrap:anywhere}}
button{{color:#102026;background:#a5e5dd;border:0;border-radius:7px;padding:9px 12px;cursor:pointer;font:inherit;margin:8px 12px 8px 0}}
button:focus,button:hover{{outline:3px solid #ffdf88}}figure{{display:inline-block;margin:10px 12px 0 0}}img{{height:115px;max-width:180px;object-fit:contain}}
@media(max-width:760px){{main{{display:block;padding:12px}}aside{{background:#12202b;top:0}}video{{height:38vh}}aside small{{display:none}}}}
</style><main><aside>
<video id="movie" preload="metadata" playsinline controls src="{movie}"></video>
<button id="all">▶ 播放整片</button><a href="{movie}">打开 MP4</a>
<p><small>整片核对　{checks}</small></p></aside><div>
<h1>商品核验　{esc(edit['sku_id'])}</h1>
<section>对照原图检查款式、标签、数量和手部动作。连续演示要看前因后果，报价须看全限定条件。
<p>主音轨　{esc(edit['audio_master'] or '无声片')}　·　{edit['frames']} 帧　·　{FPS} fps</p>
<a href="../../../02_项目/commerce/product.json">商品与证据</a>　<a href="timeline.json">剪辑单</a>　<a href="layers.ass">字幕与报价</a>
<div>{''.join(pictures)}</div></section><h2>逐段回看　{len(cards)} 镜</h2>
{''.join(cards)}<small>内部审片，播放不代表批准。版本 {edit['render_sha256'][:16]}</small></div></main>
<script>
const movie=document.getElementById('movie');
let stop=Infinity;
function playRange(a,b){{stop=b;movie.currentTime=a;movie.play()}}
document.querySelectorAll('[data-start]').forEach(b=>b.onclick=()=>playRange(+b.dataset.start,+b.dataset.end));
document.getElementById('all').onclick=()=>playRange(0,Infinity);
function checkEnd(){{
  if(movie.currentTime>=stop){{
    movie.pause();
    if(stop<movie.duration) movie.currentTime=stop-0.5/{FPS};
    stop=Infinity;
  }}
}}
movie.onplay=()=>{{function tick(){{checkEnd();if(!movie.paused)requestAnimationFrame(tick)}}tick()}};
</script></html>"""
