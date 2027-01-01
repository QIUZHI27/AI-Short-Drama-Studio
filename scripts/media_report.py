"""按内容指纹保存本地质检证据，回看片页仅引用本地原片。"""
import hashlib
import os
import stat
import tempfile
from html import escape
from pathlib import Path
from urllib.parse import quote

if __package__:
    from . import generation_trace, history_index, state_io
    from . import studio_ui as ui
else:
    import generation_trace
    import history_index
    import state_io
    import studio_ui as ui


def _directory(root, tag, create=False):
    if not isinstance(tag, str) or not generation_trace.HEX.fullmatch(tag):
        raise ValueError("请填写完整的质检报告 SHA-256")
    base = Path(root).resolve(strict=True)
    folder = state_io.project_path(base, "_eval") / "media" / tag
    for part in folder.relative_to(base).parts:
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
    relative = target.relative_to(Path(root).resolve(strict=True))
    page = _bound_page(report, tag, depth=len(relative.parts))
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
    return (relative / "index.html").as_posix()


def _at(report, path):
    return {**report, "source": {**report["source"], "path": path}}


def relocate(root, moves):
    """在位置索引锁内重建受影响的播放页。校验旧模板，原报告及其指纹不变。"""
    base = state_io.project_path(root, "_eval")
    folder = base / "media"
    for directory in (base, folder):
        if not os.path.lexists(directory):
            return
        if not directory.is_dir() or directory.is_symlink() or getattr(directory, "is_junction", lambda: False)():
            raise ValueError("质检证据包目录不能使用链接")
    changes = []
    previous = history_index.entries(root)
    for item in folder.iterdir():
        tag = item.name
        if not generation_trace.HEX.fullmatch(tag):
            continue
        report = load(root, tag)
        if not isinstance(report, dict) or not isinstance(report.get("source"), dict):
            raise ValueError("质检报告无有效来源")
        source = report["source"]
        digest = source.get("sha256")
        old = source.get("path")
        for row in previous:
            if row["sha256"] == digest and old == row["source"]:
                old = row["target"]
        for src, dst, sha in moves:
            # 索引写入失败后的反向调用，索引仍指向恢复目标。
            if sha != digest or old not in (src, dst):
                continue
            if hashlib.sha256(generation_trace._canonical(report)).hexdigest() != tag:
                raise ValueError("质检记录与指纹不符，停止移位")
            path = generation_trace._file(item, "index.html")
            depth = len(item.relative_to(root).parts)
            before = _bound_page(_at(report, src), tag, depth=depth)
            after = _bound_page(_at(report, dst), tag, depth=depth)
            if path.stat().st_nlink != 1 or path.read_bytes() != before.encode("utf-8"):
                raise ValueError("质检回看片页曾被修改，拒绝覆盖")
            changes.append((path, before, after))
            break
    done = []
    try:
        for path, before, after in changes:
            with state_io.atomic_writer(path) as out:
                out.write(after)
            done.append((path, before))
    except Exception:
        for path, before in reversed(done):
            with state_io.atomic_writer(path) as out:
                out.write(before)
        raise


def verify_page(root, tag, report):
    folder = _directory(root, tag)
    depth = len(folder.relative_to(Path(root).resolve(strict=True)).parts)
    path = generation_trace._file(folder, "index.html")
    source = report["source"]
    actual = history_index.resolve(root, source["path"], source["sha256"])
    expected = _bound_page(_at(report, actual), tag, depth=depth).encode("utf-8")
    if path.stat().st_nlink != 1 or path.read_bytes() != expected:
        raise ValueError("回看片页内容已变化或模板已更新，请核对本地副本")


def _bound_page(report, tag, *, depth=3):
    # 模板版本跟随已绑定指纹的报告；不能仅凭页面自身的内容决定校验方式。
    if "page_version" not in report:
        if __package__:
            from . import review_legacy
        else:
            import review_legacy
        return review_legacy.media_page(report, tag, depth=depth)
    if type(report["page_version"]) is not int or report["page_version"] != 2:
        raise ValueError("无法识别回看片页版本")
    return render(report, tag, depth=depth)


def _jump(time, frame, text, roi=None):
    region = ",".join(str(float(n)) for n in roi) if roi else ""
    label = f" · 帧 {int(frame)}" if frame is not None else ""
    return (f'<button data-time="{float(time):.6f}" data-roi="{region}" disabled>'
            f'{ui.icon("cue")}<b>{float(time):.3f}s{label}</b><span>{escape(text)}</span></button>')


def render(data, tag, *, depth=3):
    source, signals, sem = data["source"], data["signals"], data["semantics"]
    v = signals["video"]
    path = generation_trace.relative_path(source["path"])
    src = "../" * depth + quote(path, safe="/")
    title = f'{source["unit"]} / {source["shot"]} · 第 {source["attempt"]} 次' if "unit" in source else Path(path).name
    notes = []
    for f in data["findings"]:
        failed = f["level"] == "FAIL"
        tone, label = ("error", "失败") if failed else ("attention", "提示")
        name = f["msg"]
        if "start" in f:
            if "end" in f:
                name += f' · 至 {f["end"]:.3f}s'
            start = f["start"]
            if start < 0 or start >= v["duration"]:
                # 音频可以早于首帧或晚于尾帧，保留实际时间，不将它冒充成画面帧。
                name = f'{start:.3f}s · {name}'
                if start < 0 < f.get("end", 0):
                    link = _jump(0, f.get("frame"), "从首帧回看 · " + name)
                else:
                    link = f'<h3>{escape(name)}</h3><p>此时间在画面范围外，请核对音轨。</p>'
            else:
                link = _jump(start, f.get("frame"), name)
        else:
            link = f'<h3>{escape(name)}</h3>'
        notes.append(f'<li><span class="{tone}">{label} · {escape(f["rule"])}</span>'
                     f'{link}<p>{escape(f["fix"])}</p></li>')
    if signals.get("omitted"):
        notes.append(f'<li>另有 {int(signals["omitted"])} 项因报告上限未展示，请人工复查全片。</li>')
    if not notes:
        notes.append('<li>未触发技术提示。请继续逐镜审片。</li>')
    status = {"not_requested": "本次未启用", "unavailable": "无法检查", "invalid": "输入无效",
              "checked": sem.get("model") or "已测量"}.get(sem["status"], "未检查")
    blocks = []
    for e in sem["evidence"]:
        worst, roi = e["worst"], e["effective_roi"]
        kind = "正例与反例的余弦差" if e["kind"] == "text" else "余弦相似度"
        buttons = "".join(_jump(s["time"], s["frame"], f'{s["score"]:+.3f}', roi) for s in e["frames"])
        lowest = _jump(worst["time"], worst["frame"], f'最低 {worst["score"]:+.3f}', roi)
        blocks.append(f'<article><h3>{escape(e["label"])}</h3><p>{kind} · 均值 {e["mean"]:+.3f}</p>'
                      f'{lowest}<details><summary>查看 {len(e["frames"])} 个采样点</summary>{buttons}</details></article>')
    summary = data["summary"]
    check, tone = ("技术检查完成", "good") if data["ok"] else ("检查有缺项或失败", "error")
    audio = "有音轨" if signals["audio"]["present"] else "无音轨"
    content = f"""<div class="intro"><div><h1>{escape(title)}</h1>
    <p>{int(v['width'])} × {int(v['height'])}　·　{int(v['frames'])} 帧　·　{v['fps']:.3f} fps　·　{v['duration']:.3f}s　·　{audio}</p></div>
    <span class="status {tone}">{ui.icon('check' if data['ok'] else 'alert')}{check}</span></div>
    <div class="split"><section class="deck" aria-label="回看原片">
    <div id="monitor"><video id="clip" aria-label="复核原片" controls preload="metadata" playsinline src="{src}"></video>
    <div id="roi" hidden></div></div>
    <div class="tools" id="transport" hidden>
    <button id="prev">{ui.icon('prev')}上一处</button><button class="primary" id="next">下一处{ui.icon('next')}</button>
    <button id="region" aria-pressed="true" disabled>观察框</button>{ui.speed()}</div>
    <p id="cursor" class="feedback" role="status">按列表时间回看原片。</p>
    <p class="hint">绿色框表示本次抽样观察区。浏览器定位可能有偏差，精确核对请用报告帧号与原片。
    <a href="{src}">打开原片{ui.icon('open')}</a></p>
    <noscript>请用播放器手动定位至列表时间。</noscript></section>
    <aside><section class="panel" id="notes"><h2>需要复查</h2><ol>{''.join(notes)}</ol></section>
    <section class="panel" id="samples"><h2>抽样对照</h2><p>{escape(status)} · 低分仅提示复查。</p>{''.join(blocks)}</section></aside></div>
    <footer>只在本地定位，不写入审片结论。按 Shift + ← / → 切换列表中的时间点，展开可查看逐帧抽样。
    <details><summary>核对报告与原片指纹</summary>报告 SHA-256　{escape(tag)}<br>原片 SHA-256　{escape(source['sha256'])}</details></footer>"""
    return ui.page("实片复核", title, content, css=STYLE, script=ui.CONTROLS + SCRIPT,
                   meta=f"{int(summary['warn'])} 提示 · {int(summary['fail'])} 失败",
                   nav='<a href="#notes">复查项</a><a href="#samples">抽样对照</a>')


STYLE = """
#monitor{position:relative}#roi{position:absolute;border:2px solid var(--green);pointer-events:none;box-shadow:0 0 0 1px #14261e}
ol{list-style:none;padding:0}li,article{margin-top:14px;padding-top:14px;border-top:1px solid var(--line)}
li>span{font-size:13px}aside p{margin-top:6px;font-size:14px}li h3{margin-top:4px}
#samples{margin-top:16px}button[data-time]{width:100%;justify-content:flex-start;flex-wrap:wrap;text-align:left;
margin-top:8px;gap:4px 8px;padding:10px}button[data-time] b{font:600 14px var(--mono);color:var(--light)}
button[data-time] span{flex:1 1 110px}li button[data-time] span{flex-basis:100%}
button[aria-current=true]{background:var(--tint);border-color:var(--green)}
#cursor{min-height:1.6em}#region[aria-pressed=true]:disabled{opacity:.6;background:var(--panel);border-color:var(--line);color:var(--muted)}
@media(max-width:500px){#transport{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}.speed{justify-content:center}}
@media print{#roi{display:none}button:disabled{opacity:1}}
"""
SCRIPT = """
const clip=$('#clip'), box=$('#roi'), cursor=$('#cursor'), region=$('#region');
const cues=$$('button[data-time]'), prev=$('#prev'), next=$('#next');
let selected=null, waiting=false;
function jumps(){
  return cues.filter(b=>!b.closest('details:not([open])')).sort((a,b)=>+a.dataset.time - +b.dataset.time);
}
function adjacent(dir){
  const points=jumps();
  if(!selected)return dir>0?points[0]:null;
  const time=+selected.dataset.time;
  return dir>0?points.find(b=>+b.dataset.time>time):points.reverse().find(b=>+b.dataset.time<time);
}
function update(){prev.disabled=!adjacent(-1);next.disabled=!adjacent(1);}
function draw(){
  box.hidden=true;
  if(region.disabled || region.getAttribute('aria-pressed')!=='true' || !clip.videoWidth)return;
  const [x,y,r,d]=selected.dataset.roi.split(',').map(Number);
  const scale=Math.min(clip.clientWidth/clip.videoWidth,clip.clientHeight/clip.videoHeight);
  const w=clip.videoWidth*scale, h=clip.videoHeight*scale;
  Object.assign(box.style,{left:((clip.clientWidth-w)/2+x*w)+'px',top:((clip.clientHeight-h)/2+y*h)+'px',
                           width:((r-x)*w)+'px',height:((d-y)*h)+'px'});
  box.hidden=false;
}
function clearCue(){
  waiting=false;box.hidden=true;region.disabled=true;
  if(selected)selected.removeAttribute('aria-current');
}
function failure(){
  clearCue();
  message(cursor,'未能定位。请核对时间、原片路径或浏览器编码支持。',true);
}
function seek(){
  if(clip.error){failure();return;}
  if(!waiting || !clip.readyState)return;
  const time=+selected.dataset.time;
  if(!Number.isFinite(time) || time<0 || time>=clip.duration){failure();return;}
  try{clip.currentTime=time;}catch{failure();}
}
function confirmCue(){
  if(!waiting || clip.seeking || clip.readyState<2)return;
  if(Math.abs(clip.currentTime - +selected.dataset.time)>.05){failure();return;}
  waiting=false;selected.setAttribute('aria-current','true');
  region.disabled=!selected.dataset.roi;
  draw();
  message(cursor,'已定位 · '+$('b',selected).textContent+' · '+$('span',selected).textContent);
}
function choose(button){
  if(!button)return;
  clip.pause();clearCue();selected=button;waiting=true;
  message(cursor,'正在定位 · '+$('b',button).textContent);
  reveal(clip,button);update();seek();
}
function leave(){
  if(!selected || !selected.hasAttribute('aria-current'))return;
  clearCue();message(cursor,'已离开抽样点。选择列表时间可重新定位。');
}
for(const cue of cues){
  cue.disabled=false;
  cue.addEventListener('click',()=>choose(cue));
}
for(const detail of $$('#samples details'))detail.addEventListener('toggle',update);
clip.addEventListener('loadedmetadata',seek);
clip.addEventListener('seeked',confirmCue);
clip.addEventListener('loadeddata',confirmCue);
clip.addEventListener('seeking',leave);
clip.addEventListener('play',()=>{if(waiting){clearCue();message(cursor,'已取消定位。');}else leave();});
clip.addEventListener('error',failure);
if(window.ResizeObserver)new ResizeObserver(draw).observe(clip);
else window.addEventListener('resize',draw);
region.onclick=()=>{region.setAttribute('aria-pressed',String(region.getAttribute('aria-pressed')!=='true'));draw();};
speedControl([clip]);
prev.onclick=()=>choose(adjacent(-1));next.onclick=()=>choose(adjacent(1));browse(prev,next);
$('#transport').hidden=false;update();
if(!cues.length)message(cursor,'本次没有可跳转的时间点，可直接播放原片。');
if(clip.error)failure();
"""
