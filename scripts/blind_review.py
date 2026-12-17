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
else:
    import generation_trace as trace
    import state_io
    import task_ledger


CHOICES = ("A", "B", "tie", "both_bad")
PAIR = re.compile("[a-f0-9]{32}")
BASE = Path("_eval/blind")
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
    base = root / BASE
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
                return _prepared(pair, True)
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
    return _prepared(pair, False)


def _prepared(pair, reused):
    return {"ok": True, "pair": pair, "page": f"_eval/blind/public/{pair}/index.html", "reused": reused}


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

    def invalid(message):
        result["ok"] = False
        result["findings"].append({"level": "FAIL", "rule": "B01", "file": BASE.as_posix(),
                                   "line": 0, "msg": message, "fix": "核对原始回执、盲评副本和私有映射"})
        summary["invalid"] += 1

    try:
        history = _history(root)
        private, public = _dirs(root)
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


PAGE = """<!doctype html>
<html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; media-src 'self' file:;
style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>分镜对照 · 匿名盲评</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#101417;color:#eff3ef;font:16px/1.65 system-ui,sans-serif}
main{max-width:1320px;margin:auto;padding:clamp(12px,3vw,42px)}
h1{margin:0;font-size:clamp(22px,3vw,36px)}p{color:#aebdbd;margin:6px 0 16px}
section{display:grid;grid-template-columns:1fr 1fr;gap:12px}article{min-width:0;border-radius:12px;
background:#1d252b;overflow:hidden}h2{font-size:18px;color:#b4f2ca;margin:7px 14px}
video{display:block;width:100%;height:clamp(220px,51vh,620px);background:black;object-fit:contain}
nav,footer{display:flex;flex-wrap:wrap;gap:8px;margin:14px 0;align-items:center}
button,input{border:1px solid #536568;background:#202a30;color:inherit;font:inherit;border-radius:7px;
padding:7px 14px}button{cursor:pointer}button:hover,button[aria-pressed=true]{background:#b4f2ca;color:#14271b}
button:focus-visible,input:focus-visible{outline:3px solid #87b5ff}
input{font:14px/2 monospace;flex:1 1 340px;min-width:0}hr{border:0;border-top:1px solid #344248}
small{color:#aebdbd}#info{font-size:14px}
@media(max-width:560px){video{height:36vh}section{gap:5px}button{padding:6px 10px}}
</style>
<main><h1>哪一版更适合这一镜？</h1>
<p>先看人物和动作是否自然，再看运镜、道具与切点。可同时播放两版，也可逐条核对声音。</p>
<section>
<article><h2>A</h2><video aria-label="片段 A" controls muted playsinline preload="auto" src="__LEFT__"></video></article>
<article><h2>B</h2><video aria-label="片段 B" controls muted playsinline preload="auto" src="__RIGHT__"></video></article>
</section>
<nav aria-label="播放控制"><button id="play">同时播放</button><button id="stop">暂停两版</button>
<button id="replay">从头对照</button><span id="info" role="status"></span></nav>
<hr><footer aria-label="选择偏好"><button data-choice="A">更喜欢 A</button><button data-choice="B">更喜欢 B</button>
<button data-choice="tie">平局</button><button data-choice="both_bad">都差</button>
<input readonly aria-label="投票参数" placeholder="选好后在这里复制投票参数"></footer>
<p>本页只生成投票参数。将选中的参数交给项目操作者，用 blind_review.py vote 登记。未登记视为未评。</p>
<small>盲评仅统计偏好。原片字节保持不变，声音、水印或嵌入信息可能透露来源。请另行完成正式审片。</small>
</main>
<script>
const videos = [...document.querySelectorAll('video')], infoBox = document.querySelector('#info');
let session = 0, linked = false;
function stopBoth() {
  session++; linked = false;
  videos.forEach(v => v.pause());
  infoBox.textContent = '';
}
const errorHint = () => { stopBoth(); infoBox.textContent = '无法同时播放，请检查浏览器是否支持原片格式。'; };
videos.forEach(v => {
  v.addEventListener('error', errorHint);
  v.addEventListener('pause', () => {if (linked && v.paused) stopBoth();});
  v.addEventListener('ended', () => {if (linked && v.ended) stopBoth();});
});
async function startBoth(reset) {
  stopBoth();
  const id = session, deadline = performance.now() + 12000;
  const t = reset || videos.some(v => v.ended) ? 0 : Math.min(...videos.map(v => v.currentTime));
  infoBox.textContent = '等待两版就绪…';
  try {
    videos.forEach(v => {if (v.currentTime !== t) v.currentTime = t; v.playbackRate = 1;});
    while (videos.some(v => v.seeking || v.readyState < 3)) {
      if (videos.some(v => v.error) || performance.now() > deadline) return errorHint();
      await new Promise(resolve => requestAnimationFrame(resolve));
      if (session !== id) return;
    }
    await Promise.all(videos.map(v => v.play()));
    if (session !== id) return;
    linked = true; infoBox.textContent = '';
    let nextCorrection = 0;
    function sync(now) {
      if (session !== id) return;
      if (videos.some(v => v.ended || v.paused)) return stopBoth();
      const [a, b] = videos, delta = a.currentTime - b.currentTime;
      if (Math.abs(delta) > 0.06 && now >= nextCorrection && !a.seeking && !b.seeking) {
        const ahead = delta > 0 ? a : b;
        ahead.currentTime = Math.min(a.currentTime, b.currentTime);
        nextCorrection = now + 250;
      }
      requestAnimationFrame(sync);
    }
    sync(performance.now());
  } catch {if (session === id) errorHint();}
}
document.querySelector('#play').onclick = () => startBoth(false);
document.querySelector('#stop').onclick = stopBoth;
document.querySelector('#replay').onclick = () => startBoth(true);
const buttons = [...document.querySelectorAll('[data-choice]')], output = document.querySelector('input');
buttons.forEach(b => b.onclick = () => {
  buttons.forEach(other => other.setAttribute('aria-pressed', String(b === other)));
  output.value = '--pair __PAIR__ --choice ' + b.dataset.choice;
  output.focus(); output.select();
});
</script></html>
"""


def selftest():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        assert report(root)["summary"]["total"] == 0
        assert not (root / BASE).exists()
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
