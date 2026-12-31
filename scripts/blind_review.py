"""本地匿名双片对照。每个同镜尝试组合一票，不写正式审片账本。

python scripts/blind_review.py prepare 项目 --unit 第1集 --shot S01 --attempts 1 2 --json
python scripts/blind_review.py vote 项目 --pair 编号 --choice A [--reviewer 匿名代号]
python scripts/blind_review.py report 项目 --json
"""
import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
from pathlib import Path, PureWindowsPath

if __package__:
    from . import generation_trace as trace
    from . import state_io, task_ledger
    from . import studio_ui as ui
else:
    import generation_trace as trace
    import state_io
    import studio_ui as ui
    import task_ledger


CHOICES = ("A", "B", "tie", "both_bad")
PAIR = re.compile("[a-f0-9]{32}")
VIDEO = {".mp4", ".webm", ".mov", ".m4v", ".ogv"}


class Refused(ValueError):
    """安全的用户提示。其余异常可能携带磁盘路径，不直接显示。"""


def _require(condition, message):
    if not condition:
        raise Refused(message)


def _hash(obj):
    raw = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _safe(path):
    _require(not path.is_symlink() and not (hasattr(path, "is_junction") and path.is_junction()),
             "盲评目录与记录不能是链接")
    return path


def _dirs(root, create=False):
    _require(root.is_dir(), "项目目录不存在")
    base = state_io.project_path(root, "_eval") / "blind"
    private, public = base / "private", base / "public"
    for path in (base.parent, base, private, public):
        _safe(path)
        if create:
            path.mkdir(mode=0o700, exist_ok=True)
    _safe(private / "index")
    _safe(private / ".index.lock")
    return private, public


def _history(root):
    _safe(task_ledger.ledger_path(root))
    rows, bad = task_ledger.history(root)
    _require(not bad, "任务台账有损坏或冲突，不能确认历史尝试")
    return {(r["unit"], r["shot"], r["attempt"]): r for r in rows}


def _attempts(history, unit, shot, attempts):
    _require(isinstance(attempts, (list, tuple)) and len(attempts) == 2
             and all(type(n) is int and n > 0 for n in attempts) and attempts[0] < attempts[1],
             "需要两个不同的正整数尝试号")
    rows = []
    for number in attempts:
        row = history.get((unit, shot, number))
        _require(row and row["status"] == "success" and row["trace"],
                 "只能选择同镜两次带生成快照的成功回执")
        _require(Path(row["artifact"]).suffix.lower() in VIDEO, "仅支持本地视频回执")
        for key in ("model", "model_version", "provider"):
            value = row["trace"].get(key, "")
            _require(not PureWindowsPath(value).anchor and "://" not in value and "\\" not in value,
                     "请使用不含本机路径的模型标识")
        rows.append(row)
    _require(rows[0]["artifact_sha256"] != rows[1]["artifact_sha256"], "同一份成片不能重复参评")
    return rows


def _reviewer(value):
    if value is not None:
        trace.check_text(value)
        _require(re.fullmatch(r"[a-zA-Z0-9\u4e00-\u9fff][a-zA-Z0-9\u4e00-\u9fff._-]{0,31}", value),
                 "请用简短匿名代号，勿写联系方式或凭证")
    return value


def _save(path, data):
    text = json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False)
    handle = path.open("x", encoding="utf-8")
    try:
        with handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError:
        path.unlink(missing_ok=True)
        raise


def _load(path):
    def unique(pairs):
        result = dict(pairs)
        _require(len(result) == len(pairs), "盲评记录存在重复字段")
        return result

    data = json.loads(_safe(path).read_bytes(), object_pairs_hook=unique)
    _require(isinstance(data, dict), "盲评记录格式错误")
    return data


def _maps(private):
    """编号绑定随机盐、位次、尝试号及双方原始回执，避免重建相同对照刷票。"""
    maps, seen = {}, set()
    for path in sorted(private.glob("*.json")):
        if path.name.endswith(".vote.json"):
            continue
        data = _load(path)
        pair = path.stem
        # 页面内含编号，先验证含页面摘要的完整记录，再按建档基础字段复算编号。
        checksum = data.pop("checksum", None)
        _require(checksum == _hash(data), "盲评记录摘要不符")
        page_sha = data.pop("page_sha256", None)
        _require(PAIR.fullmatch(pair) and pair == _hash(data)[:32]
                 and data.keys() == {"version", "nonce", "unit", "shot", "attempts",
                                     "bindings", "newer_a", "template_sha256"}
                 and all(isinstance(v, str) and trace.HEX.fullmatch(v)
                         for v in (page_sha, data["template_sha256"]))
                 and data["version"] == 1 and type(data["newer_a"]) is bool
                 and isinstance(data["attempts"], list) and len(data["attempts"]) == 2
                 and all(type(n) is int for n in data["attempts"])
                 and data["attempts"][0] < data["attempts"][1],
                 "盲评映射与编号不符")
        data["page_sha256"] = page_sha
        for field in ("unit", "shot", "nonce"):
            trace.check_text(data[field])
        key = (data["unit"], data["shot"], *data["attempts"])
        _require(key not in seen, "同镜同一组尝试重复建档")
        seen.add(key)
        maps[pair] = data
    for path in private.glob("*.vote.json"):
        _require(path.name.removesuffix(".vote.json") in maps, "存在没有配对记录的投票")
    return maps


def _names(pair, sides):
    return [_hash([pair, side])[:32] + Path(row["artifact"]).suffix.lower()
            for side, row in zip(("A", "B"), sides, strict=True)]


def _binding(row):
    """仅绑定回执的稳定字段，后续历史查询增加展示字段不影响已投记录。"""
    keys = ("unit", "shot", "attempt", "job_id", "actual_credits", "artifact", "artifact_sha256")
    return _hash({**{key: row[key] for key in keys}, "input_sha256": row["trace"]["sha256"]})


def _page(pair, files):
    # 用户的标题、镜号、文件名、模型和提示词均不插入网页。
    return (PAGE.replace("__PAIR__", pair).replace("__LEFT__", files[0])
            .replace("__RIGHT__", files[1])).encode("utf-8")


def _check(root, public, pair, data, history, cache=None):
    rows = _attempts(history, data["unit"], data["shot"], data["attempts"])
    _require(data["bindings"] == [_binding(r) for r in rows], "生成回执已变化，不能沿用盲评")
    sides = rows[::-1] if data["newer_a"] else rows
    files = _names(pair, sides)
    folder = _safe(public / pair)
    page = (folder / "index.html").relative_to(root).as_posix()
    _require(trace.hash_file(root, page) == data["page_sha256"], "对照页面缺失或已变更")
    for row, name in zip(sides, files, strict=True):
        for rel in (row["artifact"], (folder / name).relative_to(root).as_posix()):
            _require(trace.hash_file(root, rel, _cache=cache) == row["artifact_sha256"],
                     "原片或盲评副本已改变，不能继续计票")
    return rows


def prepare(root, unit, shot, attempts):
    root = Path(root)
    history = _history(root)
    attempts = sorted(attempts)
    rows = _attempts(history, unit, shot, attempts)
    for value in (unit, shot):
        trace.check_text(value)
    for row in rows:
        _require(trace.hash_file(root, row["artifact"]) == row["artifact_sha256"],
                 "原片与回执不符，不能建档")
    private, public = _dirs(root, create=True)
    with state_io.write_lock(private / "index"):
        maps = _maps(private)
        for pair, data in maps.items():
            if (data["unit"], data["shot"], data["attempts"]) == (unit, shot, attempts):
                _require(not (private / f"{pair}.vote.json").exists(), "此对照已投票")
                _check(root, public, pair, data, history)
                return _prepared(root, public, pair, True)
        # 数量相等时随机，下一对补齐较少的一侧。同一对再次打开沿用原顺序。
        imbalance = 2 * sum(m["newer_a"] for m in maps.values()) - len(maps)
        newer_a = imbalance < 0 if imbalance else bool(secrets.randbits(1))
        data = {"version": 1, "nonce": secrets.token_hex(16), "unit": unit, "shot": shot,
                "attempts": attempts, "bindings": [_binding(r) for r in rows], "newer_a": newer_a,
                "template_sha256": hashlib.sha256(PAGE.encode("utf-8")).hexdigest()}
        pair = _hash(data)[:32]
        destination = _safe(public / pair)
        _require(not destination.exists() and pair not in maps, "编号冲突，保留原有盲评")
        sides = rows[::-1] if newer_a else rows
        files = _names(pair, sides)
        with tempfile.TemporaryDirectory(dir=private) as tmp:
            folder = Path(tmp)
            for row, name in zip(sides, files, strict=True):
                target = folder / name
                shutil.copyfile(root / row["artifact"], target)
                _require(trace.hash_file(folder, name) == row["artifact_sha256"],
                         "复制时原片有变更，盲评未建立")
                os.utime(target, (946684800, 946684800))
            page = _page(pair, files)
            (folder / "index.html").write_bytes(page)
            data["page_sha256"] = hashlib.sha256(page).hexdigest()
            data["checksum"] = _hash(data)
            # 先完成独占建档，原子发布公开目录。失败仅回收本次新建的映射和暂存。
            mapping = private / f"{pair}.json"
            _save(mapping, data)
            try:
                folder.rename(destination)
            except OSError:
                mapping.unlink(missing_ok=True)
                raise
    return _prepared(root, public, pair, False)


def _prepared(root, public, pair, reused):
    page = (public / pair / "index.html").relative_to(root).as_posix()
    return {"ok": True, "pair": pair, "page": page, "reused": reused}


def vote(root, pair, choice, reviewer=None):
    root = Path(root)
    _require(PAIR.fullmatch(pair) and choice in CHOICES, "盲评编号或选项无效")
    reviewer = _reviewer(reviewer)
    private, public = _dirs(root)
    _require(private.is_dir(), "未找到盲评记录")
    with state_io.write_lock(private / "index"):
        data = _maps(private).get(pair)
        _require(data, "盲评编号未登记")
        path = _safe(private / f"{pair}.vote.json")
        _require(not path.exists(), "此对照已投票，不能重复登记")
        _check(root, public, pair, data, _history(root))
        event = {"pair": pair, "choice": choice, "reviewer": reviewer}
        event["checksum"] = _hash([data["nonce"], event])
        _save(path, event)
    return {"ok": True, "pair": pair, "choice": choice}


def _count():
    return dict.fromkeys(("older", "newer", "tie", "both_bad"), 0)


def _candidate_count():
    return dict.fromkeys(("wins", "losses", "tie", "both_bad"), 0)


def _rates(counts):
    if "older" in counts:
        n = counts["older"] + counts["newer"]
        counts.update(decisive=n, newer_win_rate=counts["newer"] / n if n else None)
    else:
        n = counts["wins"] + counts["losses"]
        counts.update(decisive=n, win_rate=counts["wins"] / n if n else None)


def _record(result, models, pair, data, rows, event):
    checksum = event.pop("checksum", None)
    _require(event.keys() == {"pair", "choice", "reviewer"} and event["pair"] == pair
             and event["choice"] in CHOICES and checksum == _hash([data["nonce"], event]),
             "投票与盲评记录不匹配")
    reviewer = _reviewer(event["reviewer"])
    choice = event["choice"]
    fields = trace.diff_fields(rows[0]["trace"], rows[1]["trace"])
    group = "prompt_only" if fields == ["prompt"] and rows[0]["trace"]["seed"] is not None else "mixed"
    outcome = choice
    winner = None
    if choice in ("A", "B"):
        newer = (choice == "A") == data["newer_a"]
        outcome = "newer" if newer else "older"
        winner = rows[int(newer)]["attempt"]
    result["groups"][group][outcome] += 1
    candidates = []
    identities = [(t.get("provider", ""), t["model"], t["model_version"], group)
                  for t in (rows[0]["trace"], rows[1]["trace"])]
    for i, (row, key) in enumerate(zip(rows, identities, strict=True)):
        t = row["trace"]
        counts = models.setdefault(key, {**_candidate_count(), "within_version": _count(),
                                         "cross_version": _candidate_count()})
        metric = outcome if winner is None else "wins" if row["attempt"] == winner else "losses"
        counts[metric] += 1
        # 同版本对照的胜负双方属于同一模型，条次胜率对称，另按对核算新旧稿偏好。
        if identities[0] != identities[1]:
            counts["cross_version"][metric] += 1
        elif i == 0:
            counts["within_version"][outcome] += 1
        candidates.append({"attempt": row["attempt"], "input_sha256": t["sha256"],
                           "artifact_sha256": row["artifact_sha256"]})
    result["pairs"].append({"pair": pair, "status": "voted", "unit": data["unit"], "shot": data["shot"],
                            "group": group, "changed": fields, "reviewer": reviewer, "choice": choice,
                            "outcome": outcome, "winner": winner, "candidates": candidates})
    result["summary"]["voted"] += 1


def report(root):
    root = Path(root)
    summary = {"total": 0, "voted": 0, "pending": 0, "invalid": 0}
    result = {"ok": True, "summary": summary, "findings": [], "pairs": [], "by_model": [],
              "groups": {"prompt_only": _count(), "mixed": _count()}}
    models, cache = {}, {}
    location = "."

    def invalid(message):
        result["ok"] = False
        result["findings"].append({"level": "FAIL", "rule": "B01", "file": location,
                                   "line": 0, "msg": message, "fix": "核对原始回执、盲评副本和私有映射"})
        summary["invalid"] += 1

    try:
        private, public = _dirs(root)
        location = public.parent.relative_to(root).as_posix()
        history = _history(root)
        maps = _maps(private)
    except (ValueError, OSError, RecursionError):
        invalid("任务台账或盲评记录损坏，未计算偏好")
        maps = {}
    for pair, data in maps.items():
        try:
            rows = _check(root, public, pair, data, history, cache)
            ballot = _safe(private / f"{pair}.vote.json")
            if not ballot.exists():
                summary["pending"] += 1
                result["pairs"].append({"pair": pair, "status": "pending"})
            else:
                _record(result, models, pair, data, rows, _load(ballot))
        except (OSError, ValueError, RecursionError):
            invalid(f"盲评 {pair} 校验失败，已排除")
            result["pairs"].append({"pair": pair, "status": "invalid"})
    summary["total"] = len(maps)
    for counts in result["groups"].values():
        _rates(counts)
    for (provider, model, version, group), counts in sorted(models.items()):
        for obj in (counts, counts["within_version"], counts["cross_version"]):
            _rates(obj)
        result["by_model"].append({"provider": provider, "model": model, "model_version": version,
                                   "group": group, **counts})
    return result


COMPARE_CSS = """
.pair{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}.pair article{position:relative}
.pair video{width:100%;height:clamp(216px,43vh,620px);border-radius:12px;border:1px solid var(--line)}
.pair h2{position:absolute;z-index:1;top:12px;left:12px;width:34px;height:34px;display:grid;place-items:center;
font:650 19px var(--mono);color:#fff;border-radius:8px;background:#101419e8;border:1px solid #ffffff55;pointer-events:none}
.pair.stacked{grid-template-columns:minmax(0,1fr)}.pair.stacked video{height:36vh}
.scrub{display:flex;align-items:center;gap:16px;margin:8px 0}.scrub input{flex:1;height:36px;margin:0;cursor:pointer}
#time{color:var(--light);font:15px var(--mono)}.tools{gap:8px 12px}.tools .speed{margin-left:auto}
.sound{display:flex;align-items:center;gap:8px;font-size:14px;color:var(--muted)}
#info,#selection{font-size:14px;margin-top:10px}.panel{margin-top:20px}
.decision{display:flex;flex-wrap:wrap;gap:12px;align-items:center;margin-top:14px}
.choices,.result{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.choices button[aria-pressed=true]{border-color:var(--light);box-shadow:inset 0 -3px var(--green)}
.result{flex:1 1 446px}.result input{flex:1;font:14px var(--mono);background:var(--code)}
#selection{color:var(--light)}#selection.error{color:var(--bad)}
@media(max-width:1000px){.tools .speed{margin-left:0}.tools{gap:8px}.decision{gap:10px}.choices{width:100%}}
@media(max-width:680px){.pair{gap:6px}.pair h2{top:6px;left:6px;width:26px;height:26px;font-size:16px}
.pair video{height:clamp(156px,30vh,300px)}.pair.stacked video{height:clamp(170px,29vh,310px)}
.tools button,.choices button{padding:8px}.tools{gap:6px}.scrub{gap:8px}#time{font-size:13px}
.choices{display:grid;grid-template-columns:repeat(2,1fr)}.result input{flex-basis:100%}
.result button{width:100%}.sound{order:2}.sound select{padding-inline:8px}}
"""

COMPARE_SCRIPT = """
const videos=$$('video'), info=$('#info'), play=$('#play'), slider=$('#position');
const sound=$('#sound'), applySpeed=speedControl(videos);
const corrections=new WeakMap();
for(const control of $$('[data-enhanced]'))control.hidden=false;
let session=0, linked=false, seeking=false, busy=false;
function limit(){return Math.min(...videos.map(v=>v.duration));}
function clock(){
  const end=limit(), time=Math.min(...videos.map(v=>v.currentTime));
  if(Number.isFinite(end)&&end>0){
    slider.disabled=false;slider.max=end;
    if(!seeking)slider.value=time;
    $('#time').textContent=(+slider.value).toFixed(2)+' / '+end.toFixed(2)+' s';
    slider.setAttribute('aria-valuetext',(+slider.value).toFixed(2)+' 秒');
  }
}
function signal(text,error=false){
  message(info,text,error);
  play.disabled=linked||busy;
}
function stopBoth(text='已暂停',error=false){
  session++;linked=false;busy=false;
  videos.forEach(v=>v.pause());
  signal(text,error);
}
function finishBoth(){
  // 解码较快的一侧可能先结束。两侧都回到共同末点，不用先到的事件判定片长。
  const end=limit();
  stopBoth('已到共同末点，两版已暂停。较长片段可单独继续播放。');
  for(const v of videos)if(v.currentTime!==end)v.currentTime=end;
  clock();
}
function failure(){
  const index=videos.findIndex(v=>v.error);
  stopBoth(index<0?'播放受限，请检查视频格式，或分别点击两侧播放器。':
    '片段 '+(index?'B':'A')+' 无法播放，请检查文件和编码。另一版可单独播放。',true);
}
function setSound(value){
  videos.forEach((v,i)=>v.muted=String(i)!==value);
  sound.value=value;
}
sound.onchange=()=>setSound(sound.value);
videos.forEach((v,i)=>{
  v.addEventListener('volumechange',()=>{
    if(!v.muted)setSound(String(i));
    else if(videos.every(p=>p.muted))sound.value='mute';
  });
  v.addEventListener('error',failure);
  v.addEventListener('seeking',()=>{
    const target=corrections.get(v);
    corrections.delete(v);
    if(!linked || (target!==undefined && Math.abs(v.currentTime-target)<.06))return;
    const time=Math.min(limit(),v.currentTime);
    stopBoth('已暂停 · 两版对齐到所选时间');
    for(const side of videos)if(side.currentTime!==time)side.currentTime=time;
    clock();
  });
  v.addEventListener('pause',()=>{
    if(!linked || !v.paused)return;
    if(v.ended || v.currentTime>=limit())finishBoth();
    else stopBoth();
  });
  v.addEventListener('ended',()=>{if(linked&&v.ended)finishBoth();});
  v.addEventListener('loadedmetadata',clock);
  v.addEventListener('timeupdate',clock);
});
async function startBoth(reset){
  stopBoth();busy=true;
  const id=session, deadline=performance.now()+12000;
  signal('等待两版就绪…');
  try{
    const t=reset||videos.some(v=>v.ended||v.currentTime>=limit())?0:Math.min(...videos.map(v=>v.currentTime));
    for(const v of videos)if(v.currentTime!==t)v.currentTime=t;
    applySpeed();
    while(videos.some(v=>v.seeking||v.readyState<3)){
      if(videos.some(v=>v.error)||performance.now()>deadline)return failure();
      await new Promise(resolve=>requestAnimationFrame(resolve));
      if(id!==session)return;
    }
    await Promise.all(videos.map(v=>v.play()));
    if(id!==session)return;
    busy=false;linked=true;signal('同步播放中 · 任一版暂停时两版同时停下');
    let nextCorrection=0;
    function sync(now){
      if(id!==session)return;
      if(videos.some(v=>v.ended||v.currentTime>=limit()))return finishBoth();
      if(videos.some(v=>v.paused))return stopBoth();
      const [a,b]=videos, delta=a.currentTime-b.currentTime;
      if(Math.abs(delta)>0.06&&now>=nextCorrection&&!a.seeking&&!b.seeking){
        const ahead=delta>0?a:b, time=Math.min(a.currentTime,b.currentTime);
        corrections.set(ahead,time);ahead.currentTime=time;
        nextCorrection=now+250;
      }
      requestAnimationFrame(sync);
    }
    sync(performance.now());
  } catch {if(id===session)failure();}
}
play.onclick=()=>startBoth(false);
$('#stop').onclick=()=>stopBoth();
$('#replay').onclick=()=>startBoth(true);
slider.oninput=()=>{
  const t=Number(slider.value);
  seeking=true;stopBoth('两版已暂停 · 拖动进度条核对同一时刻');
  for(const v of videos)v.currentTime=t;
  clock();
};
slider.onchange=slider.onblur=()=>{seeking=false;clock();};
$('#stack').onclick=e=>{
  const stacked=$('.pair').classList.toggle('stacked');
  e.currentTarget.setAttribute('aria-pressed',String(stacked));
};
clock();if(videos.some(v=>v.error))failure();
const choices=$$('[data-choice]'), output=$('#vote'), copy=$('#copy'), selection=$('#selection');
let revision=0;
choices.forEach(b=>b.onclick=()=>{
  revision++;
  choices.forEach(other=>other.setAttribute('aria-pressed',String(b===other)));
  output.value='--pair __PAIR__ --choice '+b.dataset.choice;
  copy.disabled=false;
  message(selection,'已选「'+b.textContent+'」 · 复制参数交给项目操作者登记。可继续改选。');
});
copy.onclick=async()=>{
  const id=++revision, text=output.value;
  try{
    await navigator.clipboard.writeText(text);
    if(id===revision)message(selection,'参数已复制，尚未登记。请交给项目操作者。');
  }catch{
    if(id!==revision)return;
    output.focus();output.select();
    message(selection,'浏览器未允许复制。已选中参数，请手动复制，尚未登记。',true);
  }
};
"""

PAGE = ui.page(
    "匿名盲评", "分镜对照", f"""
    <div class="intro"><div><h1>哪一版更适合这一镜？</h1>
    <p>先看人物、动作与运镜，再切换声音核对口型。同步播放以较短片段为准。</p></div>
    <button id="stack" aria-pressed="false" data-enhanced hidden>上下排列</button></div>
    <section class="pair" aria-label="匿名片段">
    <article><h2>A</h2><video aria-label="片段 A" controls muted playsinline preload="auto" src="__LEFT__"></video></article>
    <article><h2>B</h2><video aria-label="片段 B" controls muted playsinline preload="auto" src="__RIGHT__"></video></article>
    </section>
    <div class="scrub" data-enhanced hidden><input type="range" aria-label="同步定位两版（秒）" id="position" min="0" step="0.01" value="0" disabled>
    <span id="time">— / — s</span></div>
    <div class="tools" role="group" aria-label="播放控制" data-enhanced hidden>
    <button class="primary" id="play">{ui.icon('play')}同时播放</button>
    <button id="stop">{ui.icon('stop')}暂停两版</button><button id="replay">{ui.icon('repeat')}从头对照</button>
    {ui.speed()}<label class="sound">声音<select id="sound" aria-label="声音来源">
    <option value="mute">静音</option><option value="0">只听 A</option><option value="1">只听 B</option></select></label></div>
    <p id="info" role="status" data-enhanced hidden>拖动进度条可同步定位。也可以单独播放任一版。</p>
    <noscript>请分别播放两版，将对照编号 __PAIR__ 和偏好（A、B、平局、都差）交给项目操作者登记。</noscript>
    <section class="panel" id="preference" data-enhanced hidden><h2>选择偏好</h2>
    <div class="decision"><div class="choices" role="group" aria-label="选择偏好">
    <button data-choice="A" aria-pressed="false">更喜欢 A</button><button data-choice="B" aria-pressed="false">更喜欢 B</button>
    <button data-choice="tie" aria-pressed="false">平局</button><button data-choice="both_bad" aria-pressed="false">都差</button></div>
    <div class="result"><input id="vote" readonly aria-label="投票参数" placeholder="选择后生成投票参数">
    <button id="copy" disabled>{ui.icon('copy')}复制参数</button></div></div>
    <p id="selection" role="status">本页只生成参数。项目操作者需用 blind_review.py vote 登记。</p></section>
    <footer>对照播放可能有少量时间偏差。声音、水印或嵌入信息可能透露来源。盲评仅统计偏好，请另行完成正式审片。</footer>
    """, css=COMPARE_CSS, script=ui.CONTROLS + COMPARE_SCRIPT, meta="双片对照 · 不自动投票")


def selftest():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        assert report(root)["summary"]["total"] == 0
        assert not (root / "_eval").exists()
        pair = secrets.token_hex(16)
        names = _names(pair, [{"artifact": "原始1.mp4"}, {"artifact": "原始2.mp4"}])
        page = _page(pair, names).decode("utf-8")
        assert names[0] != names[1] and page.count("<video ") == 2
        assert all(item in page for item in (*names, pair, *CHOICES)) and "原始" not in page
    print("selftest PASS（空项目只读、匿名双片与四种选择）")


def main(argv=None):
    parser = argparse.ArgumentParser(description="生成本地双片盲评、登记偏好或汇总")
    parser.add_argument("--selftest", action="store_true")
    sub = parser.add_subparsers(dest="command")
    build = sub.add_parser("prepare")
    cast = sub.add_parser("vote")
    for item in (build, cast, sub.add_parser("report")):
        item.add_argument("root", type=Path)
        item.add_argument("--json", action="store_true")
    build.add_argument("--unit", required=True)
    build.add_argument("--shot", required=True)
    build.add_argument("--attempts", type=int, nargs=2, required=True)
    cast.add_argument("--pair", required=True)
    cast.add_argument("--choice", choices=CHOICES, required=True)
    cast.add_argument("--reviewer", help="可选匿名代号，一个对照仅登记一次")
    args = parser.parse_args(argv)
    if args.selftest:
        selftest()
        return 0
    if not args.command:
        parser.print_help()
        return 2
    if not args.root.is_dir():
        print("请指定已有项目目录", file=sys.stderr)
        return 2
    try:
        if args.command == "prepare":
            data = prepare(args.root, args.unit, args.shot, args.attempts)
        elif args.command == "vote":
            data = vote(args.root, args.pair, args.choice, args.reviewer)
        else:
            data = report(args.root)
    except (ValueError, OSError, RecursionError) as exc:
        msg = str(exc) if isinstance(exc, Refused) else "盲评记录或原片无法核对，请检查文件与权限"
        if args.json:
            print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False))
        else:
            print(msg, file=sys.stderr)
        return 3
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    elif args.command == "prepare":
        print(f"盲评页 {data['page']}（相对项目目录）")
    elif args.command == "vote":
        print("已登记偏好，正式审片状态保持不变")
    else:
        summary = data["summary"]
        print(f"有效投票 {summary['voted']} 对，未评 {summary['pending']} 对，异常 {summary['invalid']} 项")
        for key, label in (("prompt_only", "仅改正文且种子已知"), ("mixed", "其他对照")):
            g = data["groups"][key]
            print(f"{label}  旧版 {g['older']}  新版 {g['newer']}  平局 {g['tie']}  都差 {g['both_bad']}")
        for m in data["by_model"]:
            same, other = m["within_version"], m["cross_version"]
            print(f"{m['provider']} {m['model']} {m['model_version']} {m['group']}  "
                  f"同版本旧/新 {same['older']}/{same['newer']}  跨版本胜/负 {other['wins']}/{other['losses']}")
        for item in data["findings"]:
            print(item["msg"])
    return 0 if data["ok"] else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
