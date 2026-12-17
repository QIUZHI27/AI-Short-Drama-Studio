"""按内容指纹保存本地质检证据，回看片页仅引用本地原片。"""
import os
import stat
import tempfile
from html import escape
from pathlib import Path
from urllib.parse import quote

if __package__:
    from . import generation_trace, state_io
else:
    import generation_trace
    import state_io


def _directory(root, tag, create=False):
    if not isinstance(tag, str) or not generation_trace.HEX.fullmatch(tag):
        raise ValueError("请填写完整的质检报告 SHA-256")
    base = Path(root).resolve(strict=True)
    for part in ("_eval", "media", tag):
        base /= part
        if create and part != tag:
            base.mkdir(exist_ok=True)
        try:
            info = base.lstat()
        except FileNotFoundError:
            if create and part == tag:
                return base
            raise
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("报告目录不能使用链接或特殊文件")
    return base


def load(root, tag):
    folder = _directory(root, tag)
    path = generation_trace._file(folder, "report.json")
    if path.stat().st_nlink != 1:
        raise ValueError("报告须为独立文件")
    return generation_trace._json(path)


def save(root, report, tag):
    target = _directory(root, tag, create=True)
    page = render(report, tag)
    if not target.exists():
        # 先在私有临时目录里完成两份文件，最终只发布完整的目录。
        with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            stage = Path(tmp) / "staged"
            stage.mkdir()
            state_io.write_json(stage / "report.json", report)
            (stage / "index.html").write_text(page, encoding="utf-8", newline="\n")
            try:
                os.rename(stage, target)
            except FileExistsError:
                pass
    verify_page(root, tag, report)
    if load(root, tag) != report:
        raise ValueError("已有报告与本次结果不符，未覆盖")
    return f"_eval/media/{tag}/index.html"


def verify_page(root, tag, report):
    path = generation_trace._file(_directory(root, tag), "index.html")
    if path.stat().st_nlink != 1 or path.read_text(encoding="utf-8") != render(report, tag):
        raise ValueError("回看片页内容已变化或模板已更新，请核对本地副本")


def _jump(time, frame, text, roi=None):
    region = ",".join(str(float(n)) for n in roi) if roi else ""
    label = f" · 帧 {int(frame)}" if frame else ""
    return (f'<button data-time="{float(time):.6f}" data-roi="{region}">'
            f'<b>{float(time):.3f}s{label}</b> {escape(text)}</button>')


def render(data, tag):
    source = data["source"]
    signals, sem = data["signals"], data["semantics"]
    v = signals["video"]
    path = generation_trace.relative_path(source["path"])
    src = "../../../" + quote(path, safe="/")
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
