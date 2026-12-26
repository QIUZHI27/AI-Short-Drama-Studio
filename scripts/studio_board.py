"""工作室离线看板。仅投影 collect 和显式检查的摘要，不读取工程或执行命令。"""
import html
import re
from datetime import datetime
from pathlib import Path

if __package__:
    from .studio_guide import location
else:
    from studio_guide import location

MARKER = '<meta name="generator" content="ai-short-drama-studio/board">'
LABELS = {"done": "已就位", "active": "进行中", "pending": "待开始", "skip": "可跳过"}
KINDS = {"drama": "短剧工作室", "short": "短视频工作室", "replica": "视频复刻工作室"}


def is_board(head):
    """兼容旧版生成页，不能将审核页或其他已有 HTML 当成看板覆盖。"""
    return (MARKER.encode() in head or
            ("工作室 · ".encode() in head and b'<div class="track">' in head and b'<div class="st ' in head))


def esc(value):
    return html.escape(str(value))


def _icon(name):
    paths = {
        "board": "M3 9h18v11H3z M3 9V5l17-3 1 4L3 9 M6 5l3 3m3-4 3 3m-8 6h6m-6 3h10",
        "clock": "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0 M12 7v5l3 2",
        "folder": "M3 6v13h18V7H11L9 5H3v1 M3 10h18",
        "arrow": "M4 12h16m-6-6 6 6-6 6",
        "check": "M4 12l5 5L20 6",
        "terminal": "M4 5l7 7-7 7m9-1h7",
        "warning": "M12 3 2 20h20L12 3 M12 9v4m0 3v.2",
    }
    return ('<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" '
            'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
            f'<path d="{paths[name]}"/></svg>')


def _command(op, flags="", script="studio"):
    # 共享页只含命令模板。精确的本机路径和参数留在 status/check 的终端与 JSON 输出。
    return f'<code>python scripts/{script}.py {op} "作品目录"{flags}</code>'


def _action(info):
    action = info["guide"]
    check = info.get("inspection")
    business = info.get("commerce")
    tag = "下一步"
    ep = action.get("episode")
    title = action["title"]
    reason, target = action["reason"], action["target"]
    tint = "attention" if action["kind"] in ("review", "recover", "repair") else ""
    verb = "更新进度"
    cmd = _command("status", " --brief" + (f" --episode {ep}" if ep else ""))
    if check and not check["ok"] and check["repair"]["items"]:
        item = check["repair"]["items"][0]
        tag, tint, verb = "先修", "attention", "修复后复查"
        ep = next((m[1] for part in Path(item["target"]).parts if (m := re.fullmatch(r"第(\d+)集", part))), None)
        title = item["title"] + (f" · {item['rule']}" if item["rule"] else "")
        target, reason = location(item), item["fix"]
        cmd = _command("board", " --require-review" if check["repair"]["require_review"] else " --check")
    elif action["kind"] == "recover":
        cmd, verb = _command("recover", script="task_ledger"), "查询回执"
    elif business:
        stage = "release" if business.get("script_ready") else "script"
        cmd, verb = _command("check", f" --stage {stage} --json", "commerce"), "核对当前版本"
    elif info["form"] != "replica":
        if action["kind"] == "review":
            cmd, verb = _command("check", " --require-review"), "定稿前复查"
        elif action["kind"] == "check":
            scope = f" --episode {ep}" if ep and info["episodes"] > 1 else ""
            cmd, verb = _command("check", scope + " --brief"), "检查分镜"
            if check and check["ok"]:
                title = "核对分镜与出片范围"
                reason = "机检通过。确认提示词、镜头范围和预算后再提交任务。"
                cmd, verb = _command("status", " --brief"), "更新进度"
    scope = f'<span>第{ep}集</span>' if ep else ""
    return f"""<section class="action {tint}" aria-label="当前建议">
  <div><div class="eyebrow">{_icon('arrow')}{tag}{scope}</div>
  <h2>{esc(title)}</h2><p>{esc(reason)}</p>
  <div class="target">{_icon('folder')}<span>{esc(target)}</span></div></div>
  <div class="terminal"><h3>{_icon('terminal')}{verb}</h3>{cmd}
  <p>在工作室根目录运行，将“作品目录”替换为实际路径。</p></div>
</section>"""


def _stats(info):
    form = info["form"]
    if form == "replica":
        pairs = [("切片数", info["segments"]), ("有记录的步骤", f'{info["done"]}/7')]
    elif form == "short":
        ep = info["episodes_detail"][0] if info["episodes_detail"] else {}
        pairs = [("分镜表", len(ep.get("storyboard", []))), ("视频段", ep.get("segments", 0)),
                 ("成片文件", ep.get("final", 0))]
    else:
        eps = info["episodes_detail"]
        pairs = [("总集数", len(eps)), ("已有分镜", sum(bool(e["storyboard"]) for e in eps)),
                 ("已有成片", sum(bool(e["final"]) for e in eps))]
    return '<dl class="stats">' + "".join(f'<div><dt>{label}</dt><dd>{value}</dd></div>'
                                         for label, value in pairs) + '</dl>'


def _rail(info):
    replica = info["form"] == "replica"
    current = info["next"]["key"] if info["next"] else None
    cells = []
    for n, s in enumerate(info["steps"] if replica else info["stages"], 1):
        if replica:
            status, label = ("done", "有记录") if s["done"] else ("pending", "待确认")
            detail = s["detail"] if s["key"] != "dualtrack" else ("两轨已确认" if s["done"] else "整片与逐片均须确认")
        else:
            status, label = s["status"], LABELS[s["status"]]
            detail = s["detail"].replace("\\", "/")
            if info.get("commerce") and s["key"] in ("script", "post"):
                detail = "详见单条核验"
            if status != "skip" and s["total"] > 1:
                label += f' {s["done"]}/{s["total"]}'
        now = ' now' if s["key"] == current else ''
        if now and status == "pending":
            label = "当前步骤" if replica else "接续点"
        index = f'{"步骤" if replica else "阶段"} {n:02}'
        cells.append(f'<li class="st {status}{now}"><div><span>{index}</span><b>{label}</b></div>'
                     f'<h3>{esc(s["name"])}</h3><p>{esc(detail)}</p></li>')
    title = "复刻七步" if replica else "制作阶段"
    hint = "两个接缝和双轨审核都要保留" if replica else "按文件统计，可从已有材料接续"
    return (f'<section id="stages"><div class="section-head"><h2>{title}</h2><p>{hint}</p></div>'
            f'<ol class="rail{" seven" if replica else ""}">{"".join(cells)}</ol></section>')


def _episode_issues(report):
    """按目标文件所在集分组，同一集保留优先级最高的一项。"""
    issues = {}
    if report and not report["ok"]:
        for item in report["repair"]["items"]:
            if item["level"] == "FAIL":
                for part in Path(item["target"]).parts:
                    if re.fullmatch(r"第\d+集", part):
                        issues.setdefault(part, item)
                        break
    return issues


def _value(key, value):
    if isinstance(value, bool):
        value = "有" if value else 0
    return f'<td data-label="{key}" class="{"y" if value else "n"}">{esc(value) if value else "—"}</td>'


def _row_action(ep, report, issues):
    """附检查时优先呈现该集定位到的失败，不能在已通过的项目里继续催用户做相同检查。"""
    step = ep["step"]
    if report:
        if report["ok"] and step["kind"] == "check":
            return "核对分镜与出片范围", step["target"]
        if issue := issues.get(ep["label"]):
            return "待修 · " + issue["title"], location(issue)
    return step["title"], step["target"]


def _episodes(info):
    eps = info["episodes_detail"]
    if info.get("commerce"):
        return _commerce(info["commerce"])
    short = info["form"] == "short"
    title = "单条明细" if short else "分集明细"
    if not eps:
        return f'<section class="panel" id="episodes"><h2>{title}</h2><p>尚未识别到剧集，请先核对作品目录。</p></section>'
    report = info.get("inspection")
    issues = _episode_issues(report)
    categories = {"all": "全部", "repair": "待修", "started": "制作中", "empty": "待开工", "final": "已有成片"}
    controls = ""
    if len(eps) > 1:
        states = [ep["state"] for ep in eps]
        for k, label in categories.items():
            count = len(eps) if k == "all" else states.count(k)
            if k == "repair":
                count = sum(ep["label"] in issues for ep in eps)
            if count:
                checked = " checked" if k == "all" else ""
                controls += (f'<input type="radio" id="show-{k}" name="view"{checked}>'
                             f'<label for="show-{k}">{label} {count}</label>')
    cols = ["脚本", "分镜", "关键帧", "视频段", "成片", "发布包"] if short else [
        "分场", "剧本", "表演", "分镜", "关键帧", "视频段", "成片"]
    header = "".join(f'<th scope="col">{key}</th>' for key in ["片名" if short else "集号", *cols, "接续建议"])
    rows = []
    for ep in eps:
        vals = [ep["script"], len(ep["storyboard"]), len(ep["plates"]), ep["segments"], ep["final"]]
        if short:
            vals.append(info["publish_files"])
        else:
            vals = [ep["treatment"], vals[0], bool(ep["acting"]), *vals[1:]]
        fields = "".join(_value(key, v) for key, v in zip(cols, vals, strict=True))
        action, target = _row_action(ep, report, issues)
        repair = ' repair' if ep["label"] in issues else ''
        rows.append(f'<tr class="ep {ep["state"]}{repair}" id="ep-{ep["num"]}"><th scope="row">{esc(ep["label"])}</th>'
                    f'{fields}<td class="suggest"><b>{esc(action)}</b>'
                    f'<span>{esc(target)}</span></td></tr>')
    return f"""<section id="episodes" class="panel episodes"><h2>{title}</h2>
    {controls}<table><thead><tr>{header}</tr></thead><tbody>{''.join(rows)}</tbody></table>
    <p class="note">“—” 表示未发现有效稿件或对应文件。分镜、关键帧、视频段和成片按文件数统计。</p></section>"""


def _commerce(business):
    statuses = (("脚本与证据", business.get("script_ready")),
                ("当前成片", business.get("artifact_sha256")),
                ("发布包", business["ok"] and business.get("release_sha256")),
                ("发布授权", business.get("publication_authorized")))
    headers = "".join(f'<th scope="col">{name}</th>' for name, _ in statuses)
    cells = "".join('<td class="y">已核对</td>' if done else '<td class="n">待核对</td>' for _, done in statuses)
    msg = str(business["message"])
    if re.search(r"[/\\]|[A-Za-z]:|密钥|token|api.key|https?:", msg, re.IGNORECASE):
        msg = "请在本机运行带货检查查看明细。"
    return f"""<section id="episodes" class="panel"><h2>单条核验</h2>
    <table class="commerce"><thead><tr>{headers}</tr></thead><tbody><tr>{cells}</tr></tbody></table>
    <p>{esc(msg)}</p><p>发布包和发布授权分别核对。本页不会执行外发。</p></section>"""


def _audit(info):
    report = info.get("inspection")
    if info["form"] == "replica":
        return """<section id="audit" class="panel"><h2>外部审核</h2>
        <p>看板只读取已有记录。先由用户确认切片，再确认整片与逐片审核结果。</p>
        <p>整片看接缝、音轨和时长。逐片看人物、动作与道具。</p></section>"""
    if not report:
        return ('<section id="audit" class="panel"><h2>本次未机检</h2>'
                '<p>运行下面的命令，生成含全量检查结果的看板。</p>'
                + _command("board", " --check") + '</section>')
    plan, summary = report["repair"], report["summary"]
    title = "定稿联合检查" if plan["require_review"] else "制作检查"
    tone = "good" if report["ok"] else "attention"
    groups = {}
    for item in plan["items"]:
        key = (item["level"], item["title"], tuple(item["rules"]), item["fix"])
        groups.setdefault(key, []).append(esc(location(item)))
    items = []
    for (level, title_text, codes, hint), files in groups.items():
        fail = level == "FAIL"
        rules = "、".join(codes)
        label = "待修" if fail else "提醒"
        items.append(f'<li><b class="{"attention" if fail else "muted"}">{label} · {esc(title_text)} '
                     f'{esc(rules)}</b><span>{"<br>".join(files)}</span><p>{esc(hint)}</p></li>')
    if report.get("warnings"):
        items.append('<li>改稿影响索引已过期，请在本机重新建立。</li>')
    heading = f'{summary["passed"]}/{summary["total"]} 项通过'
    scope = "含逐镜记录和生成回执" if plan["require_review"] else "未要求逐镜验收"
    return f"""<section id="audit" class="panel"><h2>{title}</h2>
    <div class="summary {tone}">{_icon("check" if report["ok"] else "warning")}{heading}</div>
    <p>{summary['failed']} 项失败 · {plan['warning_count']} 条提醒 · {scope}</p>
    <p class="note">同类问题已合并，每项优先显示失败。完整明细请运行 check。</p>
    <ul class="issues">{''.join(items)}</ul></section>"""


def _notes(info):
    blocks = []
    if cost := info.get("cost"):
        blocks.append(f'<h3>任务与用量</h3><p>已记 {cost["total_credits"]:.12g} 积分 · '
                      f'{cost["pending"]} 镜待回执 · {cost["unsettled_superseded"]} 次待核销</p>')
        if cost.get("bad_lines"):
            blocks.append(f'<p class="attention">{cost["bad_lines"]} 条异常记录未计入。</p>')
    if info.get("warnings"):
        blocks.append('<h3>需要核对</h3>' + "".join(f"<p>{esc(w)}</p>" for w in info["warnings"]))
    return '<section class="panel notes">' + "".join(blocks) + '</section>' if blocks else ""


def render_board(info):
    replica = info["form"] == "replica"
    kind = "带货短视频工作室" if info.get("commerce") else KINDS[info["form"]]
    stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %z")
    title = esc(info["title"])
    meta = [kind]
    if not replica:
        meta.extend([esc(info["aspect"]), esc(info["model"])])
    if info.get("target_seconds"):
        seconds = info["target_seconds"]
        meta.append(f'{seconds:g} 秒' if isinstance(seconds, (float, int)) else f'{esc(seconds)} 秒')
    entries = "" if replica else _episodes(info)
    nav = "" if replica else '<a href="#episodes">单条进度</a>' if info["form"] == "short" else '<a href="#episodes">分集进度</a>'
    nav += '<a href="#audit">外部审核</a>' if replica else '<a href="#audit">检查结果</a>'
    stage = _rail(info)
    notes = _notes(info)
    if replica:
        main = stage + '<div class="context">' + _audit(info) + notes + '</div>'
    else:
        main = f'<div class="columns">{entries}<aside>{_audit(info)}{notes}</aside></div>' + stage
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">{MARKER}
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>{kind} · {title}</title><style>{CSS}</style></head>
<body id="top"><header><div class="wrap"><b>{_icon("board")}制作看板</b>
<nav aria-label="页内导航">{nav}<a href="#stages">{"复刻七步" if replica else "制作阶段"}</a></nav>
<span>{_icon('clock')}快照 {stamp}</span></div></header>
<main class="wrap"><div class="intro"><div><h1>{title}</h1><p>{' &nbsp;·&nbsp; '.join(meta)}</p></div>
{_stats(info)}</div>{_action(info)}{main}</main>
<footer class="wrap"><p>离线快照 · 重新运行 board 更新进度。机检结果不代替人工审核和发布授权。</p>
<a href="#top">返回顶部 ↑</a></footer></body></html>
"""

CSS = """
:root{color-scheme:dark;--bg:#0f1115;--panel:#171a20;--line:#30353c;--text:#edf1f4;--muted:#a9b2bf;
--green:#3fb950;--light:#80dc92;--gold:#d29922;--warm:#f3bf59;--gray:#6e7681;--code:#101317;--tint:#15241d}
*{box-sizing:border-box}
body{margin:0;color:var(--text);background:var(--bg);font:14px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif;
font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.wrap{max-width:1344px;margin:0 auto;padding-inline:32px}
h1,h2,h3,p,ul,ol,dl,dd{margin:0}
h1,h2,h3{font-weight:600;line-height:1.4}
h1{font-size:30px}h2{font-size:18px}h3{font-size:15px}
p,.muted,header span,.note,.n,.suggest span,.issues span,dt{color:var(--muted)}
a{color:var(--muted);text-decoration:none}
a:hover{color:var(--text);text-decoration:underline}
a:focus-visible,input:focus-visible+label{outline:2px solid var(--light);outline-offset:4px}
section{scroll-margin-top:16px}
svg{flex-shrink:0}
header{border-bottom:1px solid var(--line)}
header .wrap,header b,header span,nav,.intro,.section-head,.action .eyebrow,.terminal h3,.target,.stats,.summary,footer{
display:flex;align-items:center;gap:8px}
header .wrap{min-height:60px;gap:32px}header b{font-size:16px;white-space:nowrap}
header b svg{width:24px;height:24px;color:var(--light)}
nav{gap:24px}header span{margin-left:auto;font-size:12px}
.intro,.section-head,footer{justify-content:space-between}
.intro{padding:24px 0;gap:24px}.intro p{margin-top:4px}
.stats{flex-shrink:0;gap:0}
.stats div{padding:0 24px;border-left:1px solid var(--line);display:flex;flex-direction:column-reverse}
.stats div:last-child{padding-right:0}.stats dt{font-size:13px}.stats dd{font:600 24px/1.3 "Segoe UI",sans-serif}
.action,.panel,.rail{border:1px solid var(--line);border-radius:8px;background:var(--panel);min-width:0}
.action,.columns,.context{display:grid;gap:16px;grid-template-columns:minmax(0,1.95fr) minmax(324px,1fr)}
.action{--accent:var(--green);--bright:var(--light);grid-template-columns:minmax(0,1.3fr) minmax(356px,1fr);
padding:20px 24px;border-left:4px solid var(--accent);align-items:center}
.attention{color:var(--warm)}.action.attention{--accent:var(--gold);--bright:var(--warm);color:var(--text)}
.eyebrow{font-size:13px;color:var(--bright);font-weight:600}
.eyebrow span{font-weight:400;border-left:1px solid var(--line);padding-left:12px;margin-left:4px;color:var(--muted)}
.action h2{font-size:22px;margin:4px 0}.target{margin-top:12px;font-size:13px}.target svg{color:var(--bright)}
.terminal{border-left:1px solid var(--line);padding-left:24px;min-width:0}
.terminal h3{font-size:14px}.terminal p,.note{font-size:12px;line-height:1.5}
code{display:block;background:var(--code);padding:12px;margin:8px 0;border:1px solid var(--line);border-radius:8px;
color:var(--text);font:13px/1.6 Consolas,monospace;user-select:all;overflow-wrap:anywhere}
.columns,.context{margin-top:16px;align-items:start}.panel{padding:20px}.panel p{margin-top:8px}
aside{display:grid;gap:16px;min-width:0}.notes h3:not(:first-child){margin-top:16px}
.episodes{position:relative}.episodes h2{display:inline-block;margin-right:20px;vertical-align:middle}
.episodes input{position:absolute;width:1px;height:1px;opacity:0}
.episodes label{display:inline-block;padding:4px 12px;color:var(--muted);border:1px solid transparent;
border-radius:8px;cursor:pointer;font-size:13px;vertical-align:middle}
.episodes label:hover{color:var(--text);background:var(--code)}
.episodes input:checked+label{color:var(--light);border-color:#31583b;background:var(--tint)}
#show-started:checked~table tr.ep:not(.started),#show-final:checked~table tr.ep:not(.final),
#show-empty:checked~table tr.ep:not(.empty),#show-repair:checked~table tr.ep:not(.repair){display:none}
#show-repair+label,.ep.repair .suggest b{color:var(--warm)}
#show-repair:checked+label{border-color:var(--gold);background:var(--code)}
table{border-collapse:collapse;width:100%;margin:16px 0 8px;table-layout:fixed}
th,td{text-align:center;padding:12px 4px;border-bottom:1px solid var(--line);font-weight:400;font-size:13px}
thead th{color:var(--muted);background:var(--code);font-size:12px;padding-block:8px}
.ep th{font-weight:600}.y,.good,.final .suggest b{color:var(--light)}.started .suggest b{color:var(--warm)}
.episodes th:last-child,.suggest{text-align:left;width:31%;padding-left:12px}
.suggest b{font-weight:500;font-size:14px}.suggest span,.issues span{display:block;font-size:12px;margin-top:4px}
tbody tr:hover{background:var(--code)}.episodes .note{margin-top:12px}
.summary{margin-top:12px;font-size:16px;font-weight:600}.issues{padding:0;list-style:none}
.issues li,.notes h3:not(:first-child){border-top:1px solid var(--line);margin-top:12px;padding-top:12px}
.issues p,.notes p{font-size:13px}.issues p{margin-top:4px}.issues b{font-size:14px;font-weight:500}
.section-head{margin:24px 0 12px}.section-head p{font-size:13px}
.rail{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));list-style:none;padding:0;overflow:hidden;
background:var(--line);gap:1px}.seven{grid-template-columns:repeat(7,minmax(0,1fr))}
.st{padding:16px;background:var(--panel);min-width:0}.st>div{display:flex;gap:8px;justify-content:space-between;
align-items:center;color:var(--muted);font-size:12px}.st b{font-weight:500}
.st b:before{content:"";display:inline-block;width:6px;height:6px;border-radius:50%;margin:0 6px 2px 0;background:var(--gray)}
.st.done b{color:var(--light)}.st.done b:before{background:var(--green)}
.st.now{box-shadow:inset 0 3px 0 var(--gold);background:var(--panel)}
.st.now b{color:var(--warm)}.st.now b:before{background:var(--gold)}
.st.active b{color:var(--warm)}.st.active b:before{background:var(--gold)}
.st.skip h3{color:var(--muted)}.st.skip b:before{background:none;border:1px solid var(--gray)}
.st h3{margin:8px 0 4px}.st p{font-size:12px}
footer{border-top:1px solid var(--line);font-size:12px;padding-block:16px 24px}
footer.wrap{margin-top:28px}footer a{white-space:nowrap}
@media(max-width:1120px){
.rail.seven{grid-template-columns:repeat(4,minmax(0,1fr))}
.rail.seven .st:last-child{grid-column:span 2}
.wrap{padding-inline:20px}.columns{grid-template-columns:minmax(0,1.9fr) minmax(280px,1fr)}
.panel{padding:16px}.episodes label{padding:4px 8px}.st{padding:12px}
}
@media(max-width:960px){
.columns,.context{grid-template-columns:minmax(0,1fr)}
.action{grid-template-columns:minmax(0,1fr) minmax(288px,1fr);padding:16px}.terminal{padding-left:16px}
.rail,.rail.seven{grid-template-columns:repeat(3,minmax(0,1fr))}
.rail .st:last-child,.rail.seven .st:last-child{grid-column:1/-1}
.stats div{padding:0 16px}.stats dd{font-size:20px}header .wrap{gap:16px}nav{gap:16px}
}
@media screen and (max-width:720px){
.wrap{padding-inline:16px}header .wrap{flex-wrap:wrap;gap:8px;padding-block:12px}
nav{order:3;width:100%;gap:20px;font-size:13px}header span{font-size:11px;gap:4px}
.intro{align-items:flex-start;flex-direction:column;gap:12px;padding:16px 0}
h1{font-size:24px}.stats{width:100%}.stats div{padding:0 16px;flex:1}
.stats div:first-child{border-left:none;padding-left:0}
.action{grid-template-columns:minmax(0,1fr);gap:12px}.action h2{font-size:20px}
.terminal{border:0;border-top:1px solid var(--line);padding:12px 0 0}
.rail,.rail.seven{grid-template-columns:repeat(2,minmax(0,1fr))}
.rail:not(.seven) .st:last-child{grid-column:auto}
.section-head{flex-wrap:wrap;gap:4px}.episodes h2{display:block;margin-bottom:8px}
.episodes label{margin:4px 0}.episodes table,.episodes tbody,.episodes td{display:block}
.episodes thead{position:absolute;clip-path:inset(50%);height:1px;width:1px;overflow:hidden}
.ep{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px 4px;padding:12px 0;border-top:1px solid var(--line)}
.ep th,.ep td{border:none;padding:0}.ep th,.ep .suggest{grid-column:1/-1;width:auto;text-align:left}
.ep td[data-label]{font-size:14px;background:var(--code);padding:4px 0;border-radius:8px}
.ep td[data-label]:before{content:attr(data-label);display:block;font-size:12px;color:var(--muted)}
.ep .suggest span{margin:0}.ep th{font-size:15px}
footer{align-items:flex-start;gap:16px}
}
@media(max-width:400px){.stats dt{font-size:12px}.st>div{align-items:flex-start;flex-direction:column;gap:4px}
.stats div{padding:0 8px}.episodes label{font-size:12px}.st h3{font-size:14px}}
@media print{
:root{color-scheme:light;--bg:white;--panel:white;--line:#bdc2c9;--text:#111;--muted:#43484e;
--light:#17642a;--warm:#754d00;--code:#f6f6f6;--tint:#edf7ee}
.wrap{padding-inline:0}.episodes label,nav,footer a{display:none}.columns,.context{display:block}
aside{margin-top:16px}.ep,.action,.st,.issues li{break-inside:avoid}
.episodes input:checked~table tr.ep{display:table-row!important}
.rail,.rail.seven{display:grid;grid-template-columns:repeat(3,minmax(0,1fr))}
}
"""
