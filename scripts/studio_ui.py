"""自包含工作室页面的公共样式、图标和原生播放器辅助。无运行时资源依赖。"""
from html import escape

_ICONS = {
    "studio": "M3 9h18v11H3z M3 9 2 5l18-3 1 4L3 9 M6 5l3 3m3-4 3 3 M10 12l5 2.5-5 2.5z",
    "play": "M6 4l13 8-13 8z",
    "stop": "M8 5v14m8-14v14",
    "prev": "M6 5v14M18 5 9 12l9 7z",
    "next": "M18 5v14M6 5l9 7-9 7z",
    "repeat": "M3 10a9 9 0 1 1 2 8M3 4v6h6",
    "open": "M14 4h6v6m0-6-9 9m8 0v7H4V5h7",
    "cue": "M3 12h3l2-6 4 13 3-15 3 10 1-2h2",
    "list": "M4 6h.1M4 12h.1M4 18h.1M9 6h11M9 12h11M9 18h11",
    "back": "M20 12H4m6-6-6 6 6 6",
    "go": "M4 12h16m-6-6 6 6-6 6",
    "copy": "M9 9h11v12H9zM5 15H3V3h11v2",
    "clock": "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0 M12 7v5l3 2",
    "check": "M4 12l5 5L20 6",
    "alert": "M12 3 2 20h20L12 3 M12 9v4m0 3v.2",
    "folder": "M3 6v13h18V7H11L9 5H3v1 M3 10h18",
    "terminal": "M4 5l7 7-7 7m9-1h7",
}


def icon(name):
    return ('<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
            'stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8" aria-hidden="true">'
            f'<path d="{_ICONS[name]}"/></svg>')


def page(section, title, content, *, css="", script="", nav="", meta="", marker="", media=True, brand=""):
    """标题与页眉名为纯文本，其他插槽只接收已转义的标记。看板不允许脚本或媒体。"""
    policy = "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"
    if media:
        policy += "; media-src 'self' file:; img-src 'self' file:"
    if script:
        policy += "; script-src 'unsafe-inline'"
    js = f"<script>{script}</script>" if script else ""
    links = f'<nav aria-label="页内导航">{nav}</nav>' if nav else ""
    stamp = f'<div class="stamp">{meta}</div>' if meta else ""
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">{marker}
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{policy}">
<title>{escape(section)} · {escape(title)}</title><style>{BASE}{css}</style></head>
<body id="top"><a class="skip-link" href="#main">跳到主要内容</a>
<header class="bar"><div class="wrap"><b class="brand">{icon('studio')}{escape(brand or section)}</b>{links}{stamp}</div></header>
<main id="main" class="wrap" tabindex="-1">{content}</main>{js}</body></html>
"""


def speed():
    return """<label class="speed">倍速<select aria-label="播放速度" id="speed">
<option value="0.5">0.5×</option><option value="0.75">0.75×</option>
<option value="1" selected>1×</option><option value="1.25">1.25×</option>
<option value="1.5">1.5×</option><option value="2">2×</option></select></label>"""


BASE = """
:root{color-scheme:dark;--bg:#0f1115;--panel:#191d23;--raised:#222830;--line:#343b44;--edge:#56606c;
--text:#f2f5f7;--muted:#aeb9c5;--green:#5ed5aa;--light:#91edc9;--tint:#17362f;--gold:#ecb74e;
--warm:#ffd180;--code:#101419;--gray:#85909c;--bad:#ffabab;--focus:#ffe18c;--mono:Consolas,monospace}
*{box-sizing:border-box}body,h1,h2,h3,p,ul,ol,dl,dd,figure,fieldset{margin:0}
body{background:var(--bg);color:var(--text);font:15px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif;
overflow-wrap:anywhere;font-variant-numeric:tabular-nums}h1,h2,h3{line-height:1.35;font-weight:650}
h1{font-size:clamp(23px,2.2vw,32px);letter-spacing:-.02em}h2{font-size:18px}h3{font-size:16px}
.wrap{max-width:1392px;margin-inline:auto;padding-inline:clamp(16px,3.4vw,48px)}
main.wrap{padding-block:24px 32px}section,aside,article,div,fieldset{min-width:0}
p,small,.muted{color:var(--muted)}small,.note{font-size:13px}.good{color:var(--light)}.attention{color:var(--warm)}
a{color:var(--light);text-underline-offset:4px}a:hover{text-decoration-thickness:2px}
svg{flex-shrink:0;vertical-align:middle}a,button,input,select,summary,label{touch-action:manipulation}
[hidden]{display:none!important}button,select,input{font:inherit;min-width:0;max-width:100%;accent-color:var(--green)}
input::placeholder{color:var(--muted);opacity:1}
button,select,input[type=search],input[readonly],.button{background:var(--raised);color:var(--text);
border:1px solid var(--edge);border-radius:8px;font-size:14px;padding:8px 12px;min-height:42px}
button,.button,.tools,.brand,.stamp,.bar .wrap,.bar nav,.speed,.status{display:flex;align-items:center;gap:8px}
button,.button{justify-content:center;line-height:1.45;text-decoration:none;font-weight:550}
button,select,summary,label,input[type=checkbox]{cursor:pointer}
button:hover:enabled,.button:hover,select:hover,summary:hover{background:#303944;border-color:var(--muted)}
button:disabled{cursor:default;opacity:.6}button[aria-pressed=true],button.active{background:var(--tint);color:var(--light);border-color:var(--green)}
button.primary{color:#09231c;background:var(--green);border-color:var(--green)}
button.primary:enabled:hover{background:var(--light);border-color:var(--light)}
:focus-visible,input:focus-visible+label{outline:3px solid var(--focus);outline-offset:3px}
main:focus{outline:0}:target{scroll-margin-top:16px}.skip-link,.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
.skip-link:focus{width:auto;height:auto;clip-path:none;top:8px;left:8px;z-index:10;background:var(--panel);padding:8px}
.bar{border-bottom:1px solid var(--line);background:#13161b}.bar .wrap{min-height:60px;gap:32px;flex-wrap:wrap}
.brand{font-size:17px;letter-spacing:.02em;white-space:nowrap}.brand svg{width:25px;height:25px;color:var(--green)}
.bar nav{gap:24px;flex-wrap:wrap}.bar nav a,.stamp{font-size:14px;color:var(--muted)}
.bar a{display:inline-flex;gap:8px;align-items:center;min-height:42px;text-decoration:none}.bar a:hover{color:var(--text);text-decoration:underline}
.stamp{margin-left:auto;font-size:13px}.stamp svg{color:var(--green)}
.tools{flex-wrap:wrap}.speed{font-size:13px;color:var(--muted)}.speed select{padding:6px 8px}
.status{padding:4px 10px;border:1px solid var(--line);border-radius:6px;font-size:13px;width:fit-content}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:20px}
.intro{display:flex;gap:20px;justify-content:space-between;align-items:center;margin-bottom:20px}
.intro p{margin-top:6px;font-size:14px}video{display:block;max-width:100%;background:#07090b;object-fit:contain}
.split{display:grid;grid-template-columns:minmax(0,1.7fr) minmax(350px,1fr);align-items:start;gap:20px}
.deck{position:sticky;top:16px}.deck video{width:100%;height:clamp(226px,49vh,640px);border-radius:10px;scroll-margin-block:12px}
.deck .tools{margin-top:12px}.deck .speed{margin-left:auto}.feedback{font-size:14px;color:var(--light);margin-top:10px}
.feedback.error,.error{color:var(--bad)}.hint{font-size:13px;margin-top:10px}
summary{min-height:42px;line-height:1.6;padding:9px 4px;color:var(--light);font-size:14px;border-radius:6px}
footer{border-top:1px solid var(--line);margin-top:24px;padding-top:16px;color:var(--muted);font-size:13px}
@media(max-width:960px){.split{grid-template-columns:minmax(0,1.25fr) minmax(310px,1fr);gap:16px}.panel{padding:16px}
.bar .wrap{gap:16px}.bar nav{gap:16px}.deck video{height:40vh}}
@media(max-height:640px){.deck{position:static}}
@media(max-width:780px){main.wrap{padding-block:16px 24px}.bar .wrap{gap:8px;padding-block:10px;min-height:52px}
.bar nav{order:3;width:100%;gap:4px 16px}.bar nav a{font-size:13px}.stamp{font-size:12px}
.intro{flex-direction:column;align-items:flex-start;gap:12px;margin-bottom:16px}
.split{grid-template-columns:minmax(0,1fr)}.deck{position:static}.deck video{height:clamp(184px,38vh,420px)}
button,.button,select,summary{min-height:44px}.deck .speed{margin-left:0}}
@media(forced-colors:active){button[aria-pressed=true],button.active,[aria-current=true],input:checked+label{
outline:2px solid Highlight;outline-offset:-3px}button:disabled{opacity:1;color:GrayText}}
@media(prefers-reduced-motion:reduce){*{scroll-behavior:auto!important;transition:none!important;animation:none!important}}
@media print{:root{color-scheme:light;--bg:white;--panel:white;--raised:white;--line:#b8bdc4;--edge:#727982;
--text:#111;--muted:#39434d;--green:#126141;--light:#126141;--warm:#784600;--tint:#eef8f2;--code:#f3f5f6;--bad:#8e2727}
.bar,.wrap,.panel{background:white}.wrap{padding-inline:0}.bar nav,.tools,.skip-link,video{display:none}.split{display:block}
.deck{position:static}.panel{margin-block:12px}.stamp{margin-left:auto}}
"""

# 只在明确支持的页面绑定。焦点停在播放器、表单和链接上时，保留原生键盘操作。
CONTROLS = """
const $ = (s, root=document) => root.querySelector(s);
const $$ = (s, root=document) => Array.from(root.querySelectorAll(s));
function message(el,text,error=false) {
  el.textContent=text;
  el.classList.toggle('error',error);
}
function reveal(video,item) {
  const rect=video.getBoundingClientRect();
  if(rect.top<0 || rect.bottom>innerHeight)video.scrollIntoView({block:'start'});
  if(!item || !item.getClientRects().length)return;
  const row=item.getBoundingClientRect();
  if(row.top>=0 && row.bottom<=innerHeight)return;
  const deck=video.closest('.deck');
  if(deck && getComputedStyle(deck).position==='sticky' && deck.offsetHeight+16<=innerHeight){
    item.scrollIntoView({block:'nearest'});
  }else if(document.activeElement===item){
    video.focus({preventScroll:true});
  }
}
function speedControl(players) {
  const speed=$('#speed');
  const apply=()=>players.forEach(v=>{v.defaultPlaybackRate=+speed.value;v.playbackRate=+speed.value;});
  speed.addEventListener('change',apply);
  players.forEach(v=>v.addEventListener('loadedmetadata',apply));
  return apply;
}
function browse(previous,next) {
  document.addEventListener('keydown',e=>{
    if(e.defaultPrevented || !e.shiftKey || e.ctrlKey || e.altKey || e.metaKey || e.repeat ||
       e.target.closest('input,select,textarea,video,[contenteditable],a,button,summary'))return;
    const target=e.key==='ArrowLeft'?previous:e.key==='ArrowRight'?next:null;
    if(target&&!target.disabled){e.preventDefault();target.click();}
  });
}
"""
