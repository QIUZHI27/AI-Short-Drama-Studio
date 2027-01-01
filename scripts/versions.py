"""显式送审、逐镜复核与单份交付。旧回执始终指向当时的产物。"""
import argparse
import hashlib
import json
import os
import re
import sys
from contextlib import ExitStack
from pathlib import Path

if __package__:
    from . import generation_trace as trace, project_archive, project_files, short_plan, state_io, validate_storyboard
else:
    import generation_trace as trace
    import project_archive
    import project_files
    import short_plan
    import state_io
    import validate_storyboard

NAME = "当前版本清单.json"
HISTORY = "历史版本对比.html"
RECORDS = "审核/审核记录"
MEDIA = {".mp4", ".mov", ".webm"}


def _ledgers():
    if __package__:
        from . import review_ledger, task_ledger
    else:
        import review_ledger
        import task_ledger
    return review_ledger, task_ledger


def _index():
    if __package__:
        from . import history_index
    else:
        import history_index
    return history_index


def _key(value):
    match = re.fullmatch(r"(?:段|镜头?|shot|s)?\s*(\d{1,8})(?:[_ -]v\d+)?", str(value), re.I)
    if not match or not int(match[1]):
        raise ValueError(f"镜号无效：{value}")
    return f"{int(match[1]):02d}"


def _digest(obj):
    return hashlib.sha256(trace._canonical(obj)).hexdigest()


def _record(folder, version):
    return folder / RECORDS / f"送审_v{version:03d}.json"


def exists(folder):
    return os.path.lexists(folder / NAME) or any((folder / RECORDS).glob("送审_v*.json"))


def units(root):
    short = root / "04_分镜"
    if exists(short):
        yield short
    for folder in sorted((root / "07_分镜").glob("第*集")):
        if exists(folder):
            yield folder


def _location(folder):
    found = state_io.shot_project(folder)
    if not found or not folder.is_dir() or folder.is_symlink():
        raise ValueError("请指定项目内 04_分镜 或 07_分镜/第N集 目录")
    root, folder = found
    for p in (folder / NAME, folder / RECORDS):
        project_files._ordinary(root, p)
    return root, folder


def _load(path):
    obj = state_io.strict_json(path.read_text(encoding="utf-8-sig"))
    if not isinstance(obj, dict):
        raise ValueError(f"{path.name} 须为对象")
    return obj


def read(folder, cache=None):
    """只读。清单一旦启用，丢失或损坏时不允许退回扫目录。"""
    folder = Path(folder)
    if not exists(folder):
        return None
    root, folder = _location(folder)
    path = folder / NAME
    data = _load(state_io.watch_file(path, cache))
    if data.get("mode") == "commerce" and state_io.commerce_project(root):
        return data
    version = data.get("version")
    if (data.get("schema") != 1 or data.get("mode") != "shots" or type(version) is not int
            or version < 1 or not isinstance(data.get("shots"), dict) or not data["shots"]
            or not isinstance(data.get("film"), dict) or not isinstance(data.get("history"), list)):
        raise ValueError("当前版本清单结构无效")
    record = _record(folder, version)
    project_files._ordinary(root, record)
    records = list(record.parent.glob("送审_v*.json"))
    if any(int(m[1]) > version for p in records if (m := re.fullmatch(r"送审_v(\d+)\.json", p.name))):
        raise ValueError("当前清单早于送审记录，拒绝回退")
    saved = _load(state_io.watch_file(record, cache))
    initial = dict(data, film=dict(data["film"]))
    delivered = initial["film"].pop("delivered", False)
    if delivered:
        dest = f"{state_io.short_dir(root, 'final')}/核准成片_v{version:03d}.mp4"
        if folder.name != "04_分镜" or initial["film"].get("path") != dest:
            raise ValueError("核准成片路径与版本不一致")
        initial["film"]["path"] = initial["film"].get("artifact")
    if (saved.get("selection_sha256") != _digest(initial) or saved.get("shots") != initial["shots"]
            or saved.get("film") != initial["film"] or saved.get("version") != version):
        raise ValueError("清单与送审快照不一致，请核对当前版本、镜号和路径")
    return data


def _sources(root, folder, cache):
    """按镜摘取实际分镜行，增删或调序也会使整片过期。"""
    shots, docs = {}, {}
    board = folder / "sb.json"
    short = folder.name == "04_分镜"
    script = root / ("03_脚本/脚本.md" if short else f"04_剧本/{folder.name}/剧本.md")
    for path in (board, script):
        state_io.watch_file(path, cache)
        if not path.exists():
            continue
        rel = path.relative_to(root).as_posix()
        docs[rel] = trace.hash_file(root, rel, _cache=cache)
        if path == board:
            rows = validate_storyboard.load(path)
            if not isinstance(rows, dict) or not isinstance(rows.get("shots"), list) or not rows["shots"]:
                raise ValueError("分镜为空或无法解析")
            for row in rows["shots"]:
                if not isinstance(row, dict):
                    raise ValueError("分镜条目无效")
                key = _key(row.get("shot_number"))
                if key in shots:
                    raise ValueError(f"分镜号重复：{key}")
                shots[key] = [row]
        elif short:
            seen = set()
            text = script.read_text(encoding="utf-8-sig")
            timed = {num: i for i, (num, _, _) in enumerate(short_plan._timeline(text), 1)}
            original_lines = text.splitlines()
            for num, headers, cols in short_plan.storyboard_rows(text):
                id_col = next((i for i, field in enumerate(headers)
                               if field in {"镜号", "镜头号", "分镜号", "shot"}), None)
                if id_col is not None and id_col < len(cols):
                    key = _key(cols[id_col])
                elif num in timed:
                    key = _key(timed[num])
                else:
                    continue
                if key in seen:
                    raise ValueError(f"脚本分镜号重复：{key}")
                seen.add(key)
                shots.setdefault(key, []).append(cols)
                timed.pop(num, None)
            for num, index in timed.items():
                key = _key(index)
                if key in seen:
                    raise ValueError(f"脚本分镜号重复：{key}")
                seen.add(key)
                shots.setdefault(key, []).append(original_lines[num - 1].strip())
    return {k: _digest(v) for k, v in shots.items()}, _digest(docs)


def draft_digest(root, unit, shot):
    """提交生成任务时绑定稿件，封住生成后、首次送审前的改稿窗口。"""
    if unit in {"本片", "短片", "04_分镜"}:
        folder = root / "04_分镜"
    elif re.fullmatch(r"第\d+集", unit):
        folder = root / "07_分镜" / unit
    else:
        return None
    if not folder.is_dir() or not state_io.shot_project(folder) or state_io.commerce_project(root):
        return None
    if shot != "整片" and not re.fullmatch(r"(?:段)?[0-9]{1,8}", shot):
        return None
    cache = {}
    sources, script = _sources(root.resolve(), folder.resolve(), cache)
    if trace.files_changed(cache):
        raise ValueError("登记期间分镜发生变化")
    return script if shot == "整片" else sources.get(_key(shot), _digest(None))


def _current_task(tasks, row):
    task = tasks.latest.get((row["unit"], row["shot"]))
    if not (task and task["status"] == "success" and task["trace"]
            and row["attempt"] == task["attempt"] and row["artifact"] == task["artifact"]
            and row["sha256"] == task["artifact_sha256"]
            and row["input_sha256"] == task["trace"]["sha256"]):
        raise ValueError("生成回执已过期或不一致")
    return task


def artifact_path(root, task, cache=None):
    """仅核准移交可改变当前回执的核验位置。历史索引不能替代缺失的采用版。"""
    rel = task["artifact"]
    if task["shot"] != "整片" or not rel.startswith("04_分镜/成片/"):
        return rel
    data = read(root / "04_分镜", cache)
    if not data or data.get("mode") != "shots":
        return rel
    film = data["film"]
    if (film.get("delivered") and film["artifact"] == rel and film["attempt"] == task["attempt"]
            and film["unit"] == task["unit"] and film["sha256"] == task["artifact_sha256"]):
        if os.path.lexists(root / rel) or _index().resolve(root, rel, film["sha256"]) != film["path"]:
            raise ValueError("移交记录与实际主片不一致")
        return film["path"]
    return rel


def _items(data):
    return [*sorted(data["shots"].items(), key=lambda kv: int(kv[0])), ("整片", data["film"])]


def _verdict(review, events, task):
    for ev in reversed(events):
        if ev["shot"] == review.shot_id(task) and ev.get("attempt") in (None, task["attempt"]):
            return ev["verdict"] if review.matches(task, ev) else "pending"
    return "pending"


def _verify(root, row, tasks, sources, cache):
    task = _current_task(tasks, row)
    if sources != row["source_sha256"]:
        raise ValueError("分镜或稿件已改，须重新送审")
    if trace.hash_file(root, row["path"], _cache=cache) != row["sha256"]:
        raise ValueError("文件内容与送审指纹不符")
    if trace.capture(root, task["trace"]["spec_path"], _cache=cache)["sha256"] != row["input_sha256"]:
        raise ValueError("生成输入已变，须重新生成")
    return task


def inspect(folder, *, tasks=None, cache=None, require_pass=False):
    """不读取缓存结论。只返回本轮实际核验成功且未被驳回的文件。"""
    root, folder = _location(folder)
    review, ledger = _ledgers()
    cache = {} if cache is None else cache
    data = read(folder, cache)
    if not data or data["mode"] != "shots":
        raise ValueError("请先登记常规视频送审版本")
    tasks = tasks or ledger.snapshot(root)
    state_io.watch_file(review.ledger_path(root), cache)
    events, bad = review.load_events(root)
    if bad or tasks.bad_lines:
        raise ValueError("生成或审核账本异常")
    sources, script = _sources(root, folder, cache)
    gaps, clips, states, inactive, whole = [], [], {}, [], []
    for key, row in _items(data):
        is_film = key == "整片"
        try:
            task = _verify(root, row, tasks, script if is_film else sources.get(key), cache)
            verdict = _verdict(review, events, task)
            if verdict == "fail":
                raise ValueError("已驳回")
            if (require_pass or data["film"].get("delivered")) and verdict != "pass":
                raise ValueError("尚未终审通过")
            if is_film:
                if row["path"] != artifact_path(root, task, cache):
                    raise ValueError("成片登记路径不符")
                if row.get("delivered") and (state_io.short_master(root) != root / row["path"] or verdict != "pass"):
                    raise ValueError("交付主片未通过复核")
                if gaps:
                    raise ValueError("依赖的片段已失效")
                whole.append(root / row["path"])
            else:
                clip = root / row["path"]
                states[clip] = verdict
                clips.append(clip)
        except (OSError, ValueError) as exc:
            reason = str(exc) if isinstance(exc, ValueError) else "文件缺失或无法读取"
            gaps.append(f"{key} · {reason}")
            inactive.append(dict(row, reason=reason))
    if tasks.changed() or trace.files_changed(cache):
        raise ValueError("核对期间账本、分镜或送审文件变化")
    return dict(segments=clips, whole=whole, states=states, gaps=gaps, ready=not gaps,
                delivered=bool(whole and data["film"].get("delivered")),
                history=data["history"] + inactive, ledger_map={}, seg_dir=folder / "视频段",
                fin_dir=whole[0].parent if whole else folder / "成片", folder=folder)


def _entry(root, folder, key, file, version, tasks, source, cache):
    target = f"成片/当前送审版_v{version:03d}.mp4" if key == "整片" else f"视频段/段{key}_v{version:03d}.mp4"
    if trace.relative_path(file) != target:
        raise ValueError(f"请核对镜号、版本和路径，应为 {target}")
    rel = (folder / target).relative_to(root).as_posix()
    matches = [r for r in tasks.latest.values() if r.get("artifact") == rel]
    if len(matches) != 1 or not matches[0]["trace"] or matches[0]["status"] != "success":
        raise ValueError(f"{rel} 缺少唯一的带生成输入快照的成功回执")
    task = matches[0]
    if task.get("draft_sha256") and task["draft_sha256"] != (source or _digest(None)):
        raise ValueError(f"{rel} 生成任务提交后已改稿，请核对源稿并重生受影响的镜头或整片")
    allowed = {"短片", "本片", "04_分镜"} if folder.name == "04_分镜" else {folder.name}
    if task["unit"] not in allowed or (task["shot"] if key == "整片" else _key(task["shot"])) != key:
        raise ValueError(f"{rel} 的集号或逻辑镜号不符")
    row = dict(path=rel, artifact=rel, version=version, sha256=task["artifact_sha256"],
               shot=task["shot"], unit=task["unit"], attempt=task["attempt"],
               input_sha256=task["trace"]["sha256"], source_sha256=source)
    _verify(root, row, tasks, source, cache)
    if not (root / rel).stat().st_size:
        raise ValueError("不能送审空文件")
    return row


def assembly_inputs(folder, selected):
    root, folder = _location(folder)
    review, ledger = _ledgers()
    tasks = ledger.snapshot(root)
    events, bad = review.load_events(root)
    if tasks.bad_lines or bad:
        raise ValueError("账本异常")
    cache, clips = {}, {}
    previous = read(folder, cache) or {}
    sources, _ = _sources(root, folder, cache)
    for name in selected:
        m = re.fullmatch(r"段([0-9]+)_v([0-9]+)\.mp4", name)
        if not m or int(m[2]) < 1 or _key(m[1]) in clips:
            raise ValueError("片段命名无效或同镜多选")
        key = _key(m[1])
        row = _entry(root, folder, key, "视频段/" + name, int(m[2]), tasks, sources.get(key), cache)
        prior = previous.get("shots", {}).get(key)
        if prior and row["path"] == prior["path"] and prior != row:
            raise ValueError("片段与原送审版本不符，请重生并使用新版本号")
        if _verdict(review, events, _current_task(tasks, row)) == "fail":
            raise ValueError(f"段{key} 已被驳回")
        clips[key] = root / row["path"]
    required = sources or previous.get("shots", {})
    if not clips or required and set(required) != set(clips):
        raise ValueError("片段与分镜不齐")
    if tasks.changed() or trace.files_changed(cache):
        raise ValueError("核验期间输入变化")
    return [clips[k] for k in sorted(clips, key=int)]


def _submit(root, folder, previous, version, clips, film, tasks, cache):
    if version <= (previous or {}).get("version", 0):
        raise ValueError("须使用新的递增送审版号，不能覆盖或回退")
    review, _ = _ledgers()
    events, bad = review.load_events(root)
    if tasks.bad_lines or bad:
        raise ValueError("生成或审核账本异常")
    sources, script = _sources(root, folder, cache)
    retained = dict((previous or {}).get("shots", {}))
    history = list((previous or {}).get("history", []))
    moves, seen = [], set()

    def retire(key, row):
        area = "整片" if key == "整片" else f"片段/段{key}"
        dest = folder / "历史版本" / area / f"v{row['version']:03d}.mp4"
        moves.append((root / row["path"], dest, row["sha256"]))
        verdict = next((ev["verdict"] for ev in reversed(events)
                        if ev["shot"] == f"{row['unit']}/{row['shot']}"
                        and ev.get("attempt") == row["attempt"]), "pending")
        history.append(dict(row, path=dest.relative_to(root).as_posix(), verdict=verdict))

    for param in clips:
        raw, sep, path = param.partition("=")
        if not sep:
            raise ValueError("用 --clip 01=视频段/段01_v001.mp4 指定送审片段")
        key = _key(raw)
        if key in seen:
            raise ValueError(f"重复镜号：{key}")
        seen.add(key)
        new = _entry(root, folder, key, path, version, tasks, sources.get(key), cache)
        if key in retained:
            retire(key, retained[key])
        retained[key] = new
    if not retained or (sources and set(sources) != set(retained)):
        raise ValueError("送审片段与实际分镜不齐或镜号不一致")
    for key, row in retained.items():
        task = _verify(root, row, tasks, sources.get(key), cache)
        if _verdict(review, events, task) == "fail":
            raise ValueError(f"段{key} 已驳回，不能沿用")
    if previous:
        retire("整片", previous["film"])
    movie = _entry(root, folder, "整片", film, version, tasks, script, cache)
    if _verdict(review, events, _current_task(tasks, movie)) == "fail":
        raise ValueError("不能送审已驳回的整片")
    data = dict(schema=1, mode="shots", version=version, shots=retained, film=movie, history=history)
    allowed = {root / row["path"] for _, row in _items(data)} | {s for s, _, _ in moves}
    for area in ("视频段", "成片"):
        for path in (folder / area).glob("*"):
            if path.suffix.lower() in MEDIA and path not in allowed:
                raise ValueError(f"{path.name} 未登记，请先明确隔离旧件")
    if folder.name == "04_分镜" and (master := state_io.short_master(root)) and master not in allowed:
        raise ValueError("独立交付目录已有未登记主片，请先核对并隔离")
    return data, moves


def _deliver(root, folder, data):
    if not data or folder.name != "04_分镜":
        raise ValueError("仅支持已登记送审版本的普通短片")
    review, _ = _ledgers()
    film = data["film"]
    if film.get("delivered") or state_io.short_master(root):
        raise ValueError("交付目录已有主片，请勿重复交付")
    result = review.gate(root)
    if not result["ok"]:
        raise ValueError("不能交付：" + "；".join(item["msg"] for item in result["findings"] if item["level"] == "FAIL"))
    dest = root / state_io.short_dir(root, "final") / f"核准成片_v{film['version']:03d}.mp4"
    moved = dict(film, path=dest.relative_to(root).as_posix(), delivered=True)
    return dict(data, film=moved), [(root / film["path"], dest, film["sha256"])]


def _transfer(root, src, dst, digest):
    # 同卷移动，目标必须独占创建。
    for path in (src, dst):
        project_files._ordinary(root, path)
    if src.stat().st_nlink != 1 or trace.hash_file(root, src.relative_to(root).as_posix()) != digest:
        raise ValueError(f"旧文件不是独立原件或内容已变化：{src.name}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    project_files._move(src, dst)


def _manifest_changes(root, folder, previous, data):
    """保留同源清单的手填信息。新片退回待核，绝不沿用旧版的定稿状态。"""
    if __package__:
        from . import manifest
    else:
        import manifest
    if not previous:
        return []
    changes = []
    for base in (folder, folder / "视频段"):
        target = base / manifest.MANIFEST_NAME
        if not os.path.lexists(target):
            continue
        project_files._ordinary(root, target)
        _, doc = manifest.read_manifest(base)
        changed = False
        for entry in doc["shots"]:
            key = _key(entry["shot"])
            old, new = previous["shots"].get(key), data["shots"].get(key)
            if old == new:
                continue
            if not old or not new or base / entry["file"] != root / old["path"] or (
                    entry.get("sha256", old["sha256"]) != old["sha256"]):
                raise ValueError("旧清单与上轮送审文件不符，请核实后再换版")
            entry.update(shot=key, file=(root / new["path"]).relative_to(base).as_posix(),
                         version=new["version"], sha256=new["sha256"], status="待核",
                         prompt_sha256="", note="", mtime="")
            changed = True
        if changed:
            if doc.get("prompt_mode", "batch") == "batch":
                doc.update(prompt_sha256="", prompt_source="")
            changes.append((target, doc))
    return changes


def _commit(root, folder, data, moves, snapshot, manifests):
    if __package__:
        from . import dual_review
    else:
        import dual_review
    out = folder / "审核"
    for name in (dual_review.OUT_NAME, HISTORY):
        dual_review._check_output(out / name)
    if __package__:
        from . import archive_history
    else:
        import archive_history
    done, written, indexed = [], False, False
    originals = {}
    try:
        for target, doc in manifests:
            archive_history.backup_file(root, target)
            originals[target] = target.read_bytes()
            state_io.write_json(target, doc)
        if snapshot:
            snapshot.parent.mkdir(parents=True, exist_ok=True)
            with snapshot.open("x", encoding="utf-8") as stream:
                written = True
                json.dump({"schema": 1, "version": data["version"], "selection_sha256": _digest(data),
                           "shots": data["shots"], "film": data["film"]}, stream, ensure_ascii=False, indent=2)
        for src, dst, digest in moves:
            _transfer(root, src, dst, digest)
            done.append((dst, src, digest))
        if moves:
            _index().record_moves(root, moves, action="supersede" if snapshot else "deliver")
            indexed = True
        state_io.write_json(folder / NAME, data)
    except Exception:
        for move in reversed(done):
            _transfer(root, *move)
        if indexed:
            _index().record_moves(root, done, action="rollback")
        for target, original in originals.items():
            with state_io.atomic_writer(target) as stream:
                stream.buffer.write(original)
        if written:
            snapshot.unlink()
        raise
    try:
        dual_review.refresh_unit(folder)
    except (OSError, ValueError) as exc:
        return f"已完成版本登记，审核页刷新失败，请单独重建双轨页：{exc}"
    return ""


def change(folder, *, version=None, clips=(), film=None, apply=False):
    root, folder = _location(Path(folder))
    if state_io.commerce_project(root):
        raise ValueError("带货请使用 commerce 专用流程")
    project_archive.require_open(root)
    review, ledger = _ledgers()
    with ExitStack() as stack:
        if apply:
            for path in (folder / NAME, ledger.ledger_path(root), review.ledger_path(root)):
                project_files._ordinary(root, path.with_name(f".{path.name}.lock"))
                stack.enter_context(state_io.write_lock(path))
            if version is not None:
                for base in (folder, folder / "视频段"):
                    target = base / "_manifest.json"
                    if os.path.lexists(target):
                        project_files._ordinary(root, target)
                        project_files._ordinary(root, base / "._manifest.json.lock")
                        stack.enter_context(state_io.write_lock(target))
        project_archive.require_open(root)
        cache = {}
        previous = read(folder, cache)
        tasks = ledger.snapshot(root)
        state_io.watch_file(review.ledger_path(root), cache)
        snapshot = None
        if version is None:
            data, moves = _deliver(root, folder, previous)
        else:
            data, moves = _submit(root, folder, previous, version, clips, film, tasks, cache)
            snapshot = _record(folder, version)
            if os.path.lexists(snapshot):
                raise ValueError("该版送审记录已存在，禁止覆盖")
        for src, dst, digest in moves:
            project_files._ordinary(root, dst)
            if os.path.lexists(dst) or trace.hash_file(root, src.relative_to(root).as_posix(), _cache=cache) != digest:
                raise ValueError(f"旧版内容变化或目标已存在：{dst.name}")
        if tasks.changed() or trace.files_changed(cache):
            raise ValueError("登记期间输入或回执变化，请重新核对")
        manifests = _manifest_changes(root, folder, previous, data) if snapshot else []
        warning = _commit(root, folder, data, moves, snapshot, manifests) if apply else ""
    return dict(ok=True, applied=apply, version=data["version"], shots=len(data["shots"]),
                film=data["film"], warning=warning, recheck=[p.relative_to(root).as_posix() for p, _ in manifests],
                moves=[dict(source=a.relative_to(root).as_posix(), target=b.relative_to(root).as_posix())
                       for a, b, _ in moves])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("submit", "deliver"):
        op = sub.add_parser(name)
        op.add_argument("folder", type=Path, help="04_分镜 或 07_分镜/第N集")
        if name == "submit":
            op.add_argument("--version", type=int, required=True)
            op.add_argument("--clip", action="append", default=[], help="镜号=视频段/段01_v001.mp4，可重复")
            op.add_argument("--film", required=True, help="成片/当前送审版_v001.mp4")
        op.add_argument("--apply", action="store_true", help="写清单并转移旧件，默认仅预演")
        op.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        report = change(args.folder, version=getattr(args, "version", None),
                        clips=getattr(args, "clip", []), film=getattr(args, "film", None), apply=args.apply)
    except (ValueError, OSError, RecursionError) as exc:
        report = dict(ok=False, error=str(exc))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif report["ok"]:
        print(("已执行" if args.apply else "预演") + f" · v{report['version']:03d} · {report['shots']} 段")
        print(report["film"]["path"])
        for item in report["moves"]:
            print(item["source"], "→", item["target"])
        for path in report["recheck"]:
            print(f"变更片段须重新核对：{path}")
        if report["warning"]:
            print(report["warning"], file=sys.stderr)
    else:
        print(report["error"], file=sys.stderr)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
