"""工作室离线看板。仅投影 collect 和显式检查的摘要，不读取工程或执行命令。"""
import html
import re
from datetime import datetime
from pathlib import Path

if __package__:
    from . import studio_ui as ui
    from .studio_guide import location
else:
    import studio_ui as ui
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


def _command(op, flags="", script="studio"):
    # 共享页只含命令模板。精确的本机路径和参数留在 status/check 的终端与 JSON 输出。
    cmd = f'python scripts/{script}.py {op} "作品目录"{flags}'
    return f'<textarea readonly spellcheck="false" rows="3" aria-label="命令模板">{esc(cmd)}</textarea>'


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
    if action["kind"] == "archived":
        tag, verb = "封存中", "预览恢复"
        cmd = _command("archive", f" --restore {info['archive_id']}")
    elif check and not check["ok"] and check["repair"]["items"]:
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
    scope = f'<span>第{esc(ep)}集</span>' if ep else ""
    jump = ""
    if check and not check["ok"] and check["repair"]["items"]:
        jump = f'<a href="#issue-{check["repair"]["items"][0]["index"]}">查看修复建议 {ui.icon("go")}</a>'
    return f"""<section class="action {tint}" aria-label="当前建议">
  <div><div class="eyebrow">{ui.icon('go')}{tag}{scope}{jump}</div>
  <h2>{esc(title)}</h2><p>{esc(reason)}</p>
  <div class="target">{ui.icon('folder')}<span>{esc(target)}</span></div></div>
  <div class="terminal"><h3>{ui.icon('terminal')}{verb}</h3>{cmd}
  <p>选中并复制命令，替换“作品目录”后在工作室根目录运行。</p></div>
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
        current_attr = ' aria-current="step"' if now else ''
        track = ""
        if not replica and status != "skip" and s["total"] > 1:
            track = (f'<progress aria-label="{esc(s["name"])}已就位" value="{int(s["done"])}" '
                     f'max="{int(s["total"])}"></progress>')
        cells.append(f'<li class="st {status}{now}"{current_attr}><div><span>{index}</span><b>{label}</b></div>'
                     f'<h3>{esc(s["name"])}</h3><p>{esc(detail)}</p>{track}</li>')
    title = "复刻七步" if replica else "制作阶段"
    hint = "两个接缝和双轨审核都要保留" if replica else "按文件统计，可从已有材料接续"
    return (f'<section id="stages"><div class="section-head"><h2>{title}</h2><p>{hint}</p></div>'
            f'<ol class="rail{" seven" if replica else ""}">{"".join(cells)}</ol></section>')


def _issue_groups(report, eps):
    """同类问题保留一个定位锚点，按真实集目录回链。共用检查没有集号时不猜。"""
    labels = {ep["label"]: ep["num"] for ep in eps}
    groups, issues = {}, {}
    for item in report["repair"]["items"] if report else ():
        key = (item["level"], item["title"], tuple(item["rules"]), item["fix"])
        group = groups.setdefault(key, {"id": item["index"], "files": [], "episodes": {}})
        group["files"].append(esc(location(item)))
        for label in Path(item["target"]).parts:
            if label in labels and re.fullmatch(r"第\d+集", label):
                group["episodes"][label] = labels[label]
                if item["level"] == "FAIL":
                    issues.setdefault(label, (item, group["id"]))
                break
    return groups, issues


def _value(key, value):
    if isinstance(value, bool):
        value = "有" if value else 0
    return f'<td data-label="{key}" class="{"y" if value else "n"}">{esc(value) if value else "—"}</td>'


def _row_action(ep, report, issues):
    """附检查时优先呈现该集定位到的失败，不能在已通过的项目里继续催用户做相同检查。"""
    step = ep["step"]
    if step["kind"] == "archived":
        return step["title"], step["target"]
    if report:
        if report["ok"] and step["kind"] == "check":
            return "核对分镜与出片范围", step["target"]
        if entry := issues.get(ep["label"]):
            issue = entry[0]
            return "待修 · " + issue["title"], location(issue)
    return step["title"], step["target"]


def _episodes(info, issues):
    eps = info["episodes_detail"]
    if info.get("commerce"):
        return _commerce(info["commerce"])
    short = info["form"] == "short"
    title = "单条明细" if short else "分集明细"
    if not eps:
        return f'<section class="panel" id="episodes"><h2>{title}</h2><p>尚未识别到剧集，请先核对作品目录。</p></section>'
    report = info.get("inspection")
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
    if controls:
        controls = f'<legend class="sr">按剧集状态筛选</legend>{controls}'
    jump = ""
    if len(eps) > 8:
        links = "".join(f'<a href="#ep-{ep["num"]}">{esc(ep["label"])}</a>' for ep in eps)
        jump = f'<details class="jump"><summary>跳至指定集</summary><div class="jump-links">{links}</div></details>'
    overlap = "待修可与制作状态重叠。" if issues and controls else ""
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
        hint = f'<b>{esc(action)}</b>'
        if repair:
            _, anchor = issues[ep["label"]]
            hint = (f'<a href="#issue-{anchor}" aria-label="{esc(ep["label"])}，{esc(action)}，查看原因">'
                    f'{hint}{ui.icon("go")}</a>')
        badge = {"final": "有成片", "started": "制作中", "empty": "待开工"}.get(ep["state"], "")
        rows.append(f'<tr class="ep {ep["state"]}{repair}" id="ep-{ep["num"]}" tabindex="-1">'
                    f'<th scope="row">{esc(ep["label"])}<small>{badge}</small></th>'
                    f'{fields}<td class="suggest">{hint}<span>{esc(target)}</span>'
                    f'<a class="clear" href="#episodes">取消定位，返回筛选</a></td></tr>')
    return f"""<section id="episodes" class="panel episodes"><h2>{title}</h2>
    {jump}<fieldset>{controls}<table><caption class="sr">{title}与接续建议</caption>
    <thead><tr>{header}</tr></thead><tbody>{''.join(rows)}</tbody></table></fieldset>
    <p class="note">{overlap}“—” 表示未发现有效稿件或对应文件。分镜、关键帧、视频段和成片按文件数统计。</p></section>"""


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


def _audit(info, groups):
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
    items = []
    for (level, title_text, codes, hint), group in groups.items():
        files = group["files"]
        fail = level == "FAIL"
        rules = "、".join(codes)
        label = "待修" if fail else "提醒"
        links = "".join(f'<a href="#ep-{n}">{esc(ep)}</a>' for ep, n in group["episodes"].items())
        if links:
            links = f'<div class="jump-links">{links}</div>'
        paths = "<br>".join(files)
        if len(files) > 3:
            paths = f'<details><summary>查看 {len(files)} 个位置</summary>{paths}{links}</details>'
            links = ""
        items.append(f'<li id="issue-{group["id"]}" tabindex="-1">'
                     f'<b class="{"attention" if fail else "muted"}">{label} · {esc(title_text)} '
                     f'{esc(rules)}</b><p>{esc(hint)}</p><div class="locations">{paths}</div>{links}</li>')
    if report.get("warnings"):
        items.append('<li>改稿影响索引已过期，请在本机重新建立。</li>')
    heading = f'{summary["passed"]}/{summary["total"]} 项通过'
    scope = "含逐镜记录和生成回执" if plan["require_review"] else "未要求逐镜验收"
    return f"""<section id="audit" class="panel"><h2>{title}</h2>
    <div class="summary {tone}">{ui.icon("check" if report["ok"] else "alert")}{heading}</div>
    <progress aria-label="检查通过数" value="{summary['passed']}" max="{max(1, summary['total'])}"></progress>
    <p>{summary['failed']} 项失败 · {plan['warning_count']} 条提醒 · {scope}</p>
    <ul class="issues">{''.join(items)}</ul>
    <p class="note">已合并同类问题。运行 check 可查看完整明细。</p></section>"""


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
    groups, issues = _issue_groups(info.get("inspection"), [] if replica or info.get("commerce") else info["episodes_detail"])
    nav = "" if replica else '<a href="#episodes">单条进度</a>' if info["form"] == "short" else '<a href="#episodes">分集进度</a>'
    nav += '<a href="#audit">外部审核</a>' if replica else '<a href="#audit">检查结果</a>'
    nav += f'<a href="#stages">{"复刻七步" if replica else "制作阶段"}</a>'
    stage = _rail(info)
    side = _audit(info, groups) + _notes(info)
    if replica:
        main = stage + f'<div class="context">{side}</div>'
    else:
        main = f'<div class="columns">{_episodes(info, issues)}<aside>{side}</aside></div>' + stage
    content = f"""<div class="intro"><div><h1>{title}</h1><p>{' &nbsp;·&nbsp; '.join(meta)}</p></div>
    {_stats(info)}</div>{_action(info)}{main}
    <footer><p>离线快照 · 重新运行 board 更新进度。机检结果不代替人工审核和发布授权。</p>
    <a href="#top">返回顶部 ↑</a></footer>"""
    return ui.page(kind, str(info["title"]), content, nav=nav, meta=f'{ui.icon("clock")}快照 {stamp}',
                   marker=MARKER, css=CSS, media=False, brand="制作看板")


CSS = """
.section-head,.action .eyebrow,.terminal h3,.target,.stats,.summary,footer,.eyebrow a,.suggest a{
display:flex;align-items:center;gap:8px}
.section-head,footer{justify-content:space-between}
.stats{flex-shrink:0;gap:0}.stats div{padding:0 28px;border-left:1px solid var(--line);display:flex;flex-direction:column-reverse}
.stats div:last-child{padding-right:0}.stats dt{font-size:13px;color:var(--muted)}.stats dd{font-size:26px;font-weight:650;line-height:1.3}
.action,.columns,.context{display:grid;gap:20px;grid-template-columns:minmax(0,1.92fr) minmax(336px,1fr)}
.action{--accent:var(--green);--bright:var(--light);grid-template-columns:minmax(0,1.3fr) minmax(352px,1fr);
padding:18px 24px;border:1px solid var(--line);border-left:4px solid var(--accent);align-items:center;background:var(--panel);border-radius:12px}
.action.attention{--accent:var(--gold);--bright:var(--warm);color:var(--text)}
.eyebrow{font-size:14px;color:var(--bright);font-weight:650;flex-wrap:wrap}.eyebrow a{gap:4px;color:inherit;
font-weight:500;font-size:13px;min-height:32px;margin-left:8px}
.eyebrow span{font-weight:500;color:var(--text);padding:2px 8px;border-radius:6px;background:var(--raised)}
.action h2{font-size:22px;margin:4px 0}.target{margin-top:12px;font-size:14px}.target svg{color:var(--bright)}
.terminal{border-left:1px solid var(--line);padding-left:24px}.terminal h3{font-size:15px}
.terminal p,.panel .note{font-size:13px;line-height:1.55}
textarea{display:block;width:100%;background:var(--code);padding:10px 12px;margin:8px 0;border:1px solid var(--edge);
border-radius:8px;color:var(--text);font:14px/1.55 var(--mono);resize:vertical;overflow-wrap:anywhere;field-sizing:content}
.columns,.context{margin-top:18px;align-items:start}.panel p{margin-top:8px}
aside{display:grid;gap:16px}.notes h3:not(:first-child){margin-top:16px}
.episodes{position:relative}.episodes h2{display:inline-block;margin-right:16px;vertical-align:middle}
.jump{display:inline-block;vertical-align:middle}.jump[open]{display:block;margin-top:8px}
.jump-links{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}.jump-links a{padding:7px 10px;color:var(--text);background:var(--raised);
border:1px solid var(--edge);border-radius:8px;font-size:13px;text-decoration:none}.jump-links a:hover{border-color:var(--light);color:var(--light)}
fieldset{padding:0;border:none;margin-top:12px}.episodes input{position:absolute;width:1px;height:1px;opacity:0}
.episodes label{display:inline-block;padding:8px 12px;margin:2px 4px 2px 0;color:var(--muted);border:1px solid transparent;
border-radius:8px;font-size:14px;vertical-align:middle}.episodes label:hover{color:var(--text);background:var(--code)}
.episodes input:checked+label{color:var(--light);border-color:var(--green);background:var(--tint);font-weight:600}
#show-started:checked~table tr.ep:not(.started):not(:target),#show-final:checked~table tr.ep:not(.final):not(:target),
#show-empty:checked~table tr.ep:not(.empty):not(:target),#show-repair:checked~table tr.ep:not(.repair):not(:target){display:none}
#show-repair+label,.ep.repair .suggest b,.ep.repair .suggest a{color:var(--warm)}
#show-repair:checked+label{border-color:var(--gold);background:var(--code)}
table{border-collapse:collapse;width:100%;margin:12px 0 8px;table-layout:fixed}
th,td{text-align:center;padding:12px 3px;border-bottom:1px solid var(--line);font-weight:400;font-size:14px}
thead th{color:var(--muted);background:var(--code);font-size:13px;padding-block:8px}
.ep th{font-weight:650}.ep th small{display:block;font-weight:400;font-size:12px}
.ep.final th small,.y,.final .suggest b{color:var(--light)}.ep.started th small,.started .suggest b{color:var(--warm)}
.episodes th:last-child,.suggest{text-align:left;width:31%;padding-left:12px}
.suggest b{font-weight:550}.suggest a{width:fit-content;text-decoration:none;min-height:32px;gap:4px}
.suggest a:hover{text-decoration:underline}.suggest span,.locations{display:block;font-size:13px;color:var(--muted);margin-top:4px}
.suggest .clear{display:none}.ep:target .clear{display:flex;text-decoration:underline;font-size:13px;color:var(--text)}
.ep:target,.issues li:target{background:var(--code);outline:2px solid var(--focus);outline-offset:2px;scroll-margin:32px}
tbody tr:hover{background:var(--code)}.n{color:var(--gray)}.episodes .note{margin-top:12px}
.summary{margin-top:12px;font-size:17px;font-weight:600}.issues{padding:0;list-style:none}
.issues li,.notes h3:not(:first-child){border-top:1px solid var(--line);margin-top:16px;padding-top:12px}
.issues li:target{padding:12px;border-radius:8px}.issues p,.notes p,#audit p{font-size:14px}.issues p{margin-top:4px}
.issues b{font-size:15px;font-weight:600}.section-head{margin:24px 0 12px}.section-head p{font-size:14px}
progress{width:100%;height:6px;display:block;border:none;background:var(--line);border-radius:4px;overflow:hidden;accent-color:var(--green);margin-top:12px}
progress::-webkit-progress-bar{background:var(--line)}progress::-webkit-progress-value{background:var(--green)}
progress::-moz-progress-bar{background:var(--green)}
.rail{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));padding:0;list-style:none;overflow:hidden;
background:var(--line);border:1px solid var(--line);border-radius:12px;gap:1px}.seven{grid-template-columns:repeat(7,minmax(0,1fr))}
.st{display:flex;flex-direction:column;padding:16px;background:var(--panel);min-width:0}.st>div{display:flex;gap:8px;
justify-content:space-between;align-items:center;color:var(--muted);font-size:13px}.st b{font-weight:550}
.st b:before{content:"";display:inline-block;width:6px;height:6px;border-radius:50%;margin:0 6px 2px 0;background:var(--gray)}
.st.done b{color:var(--light)}.st.done b:before{background:var(--green)}.st.now{box-shadow:inset 0 3px 0 var(--gold)}
.st.now b,.st.active b{color:var(--warm)}.st.now b:before,.st.active b:before{background:var(--gold)}
.st.skip h3{color:var(--muted)}.st.skip b:before{background:none;border:1px solid var(--gray)}
.st h3{margin:8px 0 4px}.st p{flex:1;font-size:13px}.st progress{height:4px}
footer a{white-space:nowrap}.commerce tr td{font-weight:550}
@media(max-width:1190px){
.rail.seven{grid-template-columns:repeat(4,minmax(0,1fr))}.rail.seven .st:last-child{grid-column:span 2}
.wrap{padding-inline:20px}.columns{grid-template-columns:minmax(0,1.9fr) minmax(288px,1fr)}
.panel{padding:16px}.episodes label{padding:8px}.st{padding:12px}.ep th,.ep td{font-size:13px}}
@media(max-width:1000px){
.columns,.context{grid-template-columns:minmax(0,1fr)}
.action{grid-template-columns:minmax(0,1fr) minmax(288px,1fr);padding:16px}.terminal{padding-left:16px}
.rail,.rail.seven{grid-template-columns:repeat(3,minmax(0,1fr))}.rail .st:last-child,.rail.seven .st:last-child{grid-column:1/-1}
.stats div{padding:0 16px}.stats dd{font-size:22px}}
@media screen and (max-width:780px){
.wrap{padding-inline:16px}.stats{width:100%}.stats div{padding:0 16px;flex:1}.stats div:first-child{border-left:none;padding-left:0}
.action{grid-template-columns:minmax(0,1fr);gap:12px}.action h2{font-size:20px}
.terminal{border:0;border-top:1px solid var(--line);padding:12px 0 0}
.rail,.rail.seven{grid-template-columns:repeat(2,minmax(0,1fr))}.rail:not(.seven) .st:last-child{grid-column:auto}
.section-head{flex-wrap:wrap;gap:4px}.episodes label,.jump-links a,.suggest a{min-height:44px}
.episodes table,.episodes tbody,.episodes td{display:block}
.episodes thead{position:absolute;clip-path:inset(50%);height:1px;width:1px;overflow:hidden}
.ep{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px 4px;padding:12px 0;border-top:1px solid var(--line)}
.ep th,.ep td{border:none;padding:0}.ep th,.ep .suggest{grid-column:1/-1;width:auto;text-align:left}
.ep td[data-label]{font-size:14px;background:var(--code);padding:4px 0;border-radius:8px}
.ep td[data-label]:before{content:attr(data-label);display:block;font-size:12px;color:var(--muted)}
.ep .suggest span{margin:0}.ep th{font-size:16px}.ep th small{display:inline;margin-left:8px;font-size:13px}
footer{align-items:flex-start;gap:16px}}
@media(max-width:420px){.stats dt{font-size:12px}.st>div{align-items:flex-start;flex-direction:column;gap:4px}
.stats div{padding:0 8px}.episodes label{font-size:13px}.st h3{font-size:15px}.commerce th,.commerce td{font-size:13px}}
@media print{
.episodes label,.jump,.jump-links,footer a,.ep:target .clear{display:none}.columns,.context{display:block}
aside{margin-top:16px}.ep,.action,.st,.issues li{break-inside:avoid}.ep:target,.issues li:target{outline:0}
.episodes input:checked~table tr.ep{display:table-row!important}.rail,.rail.seven{grid-template-columns:repeat(3,minmax(0,1fr))}
}
"""
