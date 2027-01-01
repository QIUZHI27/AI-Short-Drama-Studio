"""带货单片的版本清单与交付移位。镜头是同一条主片上的帧区间。"""
import html
import os
import posixpath
import re
from contextlib import contextmanager
from urllib.parse import quote

if __package__:
    from . import commerce_script as script, generation_trace as trace, project_files, state_io, studio_ui as ui
    from .commerce import _require, _safe
else:
    import commerce_script as script
    import generation_trace as trace
    import project_files
    import state_io
    import studio_ui as ui
    from commerce import _require, _safe


MANIFEST = "04_分镜/当前版本清单.json"
REVIEW = "04_分镜/审核/双轨审核.html"
HISTORY = "04_分镜/审核/历史版本对比.html"
MARKER = '<meta name="generator" content="ai-short-drama-studio/commerce-review">'
HISTORY_LINK = '<a href="历史版本对比.html">历史与驳回版</a>'


def url(path):
    return quote(posixpath.relpath(path, posixpath.dirname(REVIEW)))


def paths(key, version):
    _require(trace.HEX.fullmatch(key) and type(version) is int and version > 0, "带货成片版本无效")
    tag = f"v{version:03}-{key[:16]}"
    folder = f"04_分镜/审核/审核记录/{tag}"
    return {"artifact": f"04_分镜/成片/当前送审版_v{version:03}.mp4", "review": REVIEW,
            "timeline": folder + "/timeline.json", "layers": folder + "/layers.ass",
            "receipt": f"02_项目/commerce/render-{tag}.json"}


def destination(root, version, status):
    if status == "approved":
        return state_io.short_dir(root, "final") + f"/核准成片_v{version:03}.mp4"
    return f"04_分镜/历史版本/整片/v{version:03}.mp4"


def manifest(root):
    records = [int(m[1]) for p in _safe(root, script.META).glob("render-v*.json")
               if (m := re.fullmatch(r"render-v([0-9]+)-[0-9a-f]{16}\.json", p.name))]
    if not os.path.lexists(_safe(root, MANIFEST)):
        _require(not records, "已有带货合成回执但缺失当前版本清单，请先恢复清单")
        return None
    doc = script._load(root, MANIFEST)
    _require(doc.get("schema") == 1 and doc.get("mode") == "commerce" and isinstance(doc.get("shots"), dict)
             and isinstance(doc.get("history"), list) and isinstance(doc.get("film"), dict),
             "当前版本清单不是有效的带货工程清单")
    _require(sorted(records) == list(range(1, len(doc["history"]) + 2)), "回执与当前版本不连续，禁止回退或猜测")
    _require(type(doc.get("version")) is int and doc["version"] == doc["film"].get("version"), "清单版本与成片不一致")
    for i, film in enumerate([*doc["history"], doc["film"]], 1):
        _require(isinstance(film, dict) and film.get("version") == i
                 and type(film["version"]) is int and film.get("status") in ("candidate", "approved", "rejected")
                 and all(isinstance(film.get(k), str) and trace.HEX.fullmatch(film[k])
                         for k in ("sha256", "receipt_sha256", "render_sha256")),
                 "成片版本不连续或摘要无效")
        initial = paths(film["render_sha256"], i)
        _require(film.get("receipt") == initial["receipt"], "成片回执版本不一致")
        if film is doc["film"]:
            path = (initial["artifact"] if film["status"] == "candidate" else destination(root, i, film["status"]))
            _require(film.get("path") == path, "当前版本清单指向错误的成片位置")
            receipt = script._load(root, initial["receipt"])
            _require(receipt.get("artifact") == initial["artifact"] and receipt.get("artifact_sha256") == film["sha256"]
                     and receipt.get("render_sha256") == film["render_sha256"]
                     and trace.hash_file(root, initial["receipt"]) == film["receipt_sha256"],
                     "当前清单与原合成收据不符")
        else:
            _require(film.get("path") == destination(root, i, "history"), "历史成片登记位置不符")
    return doc


def intervals(edit, film):
    """帧区间与实际媒体同源。不给实拍源伪造独立生成任务或独立成片。"""
    return {s["shot_number"]: {"start_frame": s["output_start_frame"], "end_frame": s["output_end_frame"],
                               "fps": edit["fps"], "path": film["path"], "sha256": film["sha256"],
                               "version": film["version"]} for s in edit["segments"]}


def blocked(reason):
    return ui.page("带货短片核验", "当前版本不可送审",
                   f'<h1>当前版本不可送审</h1><p>{html.escape(reason)}</p>',
                   marker=MARKER, nav=HISTORY_LINK)


STALE = blocked("当前稿、媒体或审核依据已变化。请核对清单，恢复文件或重新渲染。")


def history_page(root, doc, *, fresh=None):
    if __package__:
        from . import history_index
    else:
        import history_index
    cards = []
    films = doc["history"] + ([doc["film"]] if doc["film"]["status"] == "rejected" else [])
    for film in reversed(films):
        label = {"rejected": "驳回", "candidate": "曾送审", "approved": "曾核准"}[film["status"]]
        title = f'v{film["version"]:03} · {label}'
        try:
            # 本次刚移位的文件已核验，索引仍在事务末尾等待提交。
            path = (fresh if film["path"] == fresh else history_index.resolve(root, film["path"], film["sha256"]))
            media = f'<video preload="none" controls playsinline src="{url(path)}"></video>'
        except (ValueError, OSError):
            media = '<p class="attention">文件缺失或摘要不一致，已禁止播放。</p>'
        cards.append(f'<article class="panel"><h2>{title}</h2>{media}<p>SHA-256 {film["sha256"]}</p></article>')
    body = "".join(cards) or "<p>暂无历史版本。</p>"
    return ui.page("带货短片核验", "历史版本对比", '<h1>历史版本对比</h1><div class="films">' + body + '</div>',
                   marker=MARKER, nav='<a href="双轨审核.html">返回当前审核</a>',
                   css=".films{display:grid;gap:16px;grid-template-columns:repeat(auto-fit,minmax(min(320px,100%),1fr))}"
                       ".films video{width:100%;max-height:55vh}")


def write_page(root, name, content):
    target = _safe(root, name)
    if target.exists():
        old = target.read_text(encoding="utf-8")
        _require(MARKER in old, f"{name} 已有其他页面，拒绝覆盖")
        if content == old:
            return
    target.parent.mkdir(parents=True, exist_ok=True)
    with state_io.atomic_writer(target) as stream:
        stream.write(content)


def refresh_history(root):
    doc = manifest(root)
    if doc:
        write_page(root, HISTORY, history_page(root, doc))


@contextmanager
def _updates(root):
    """最后登记移动轨迹。写页、清单或索引失败时原位还原已移动的文件。"""
    if __package__:
        from . import history_index
    else:
        import history_index
    moved, previous = [], {}
    for name in (REVIEW, HISTORY, MANIFEST):
        file = _safe(root, name)
        previous[name] = file.read_text(encoding="utf-8") if file.exists() else None
        if name != MANIFEST and previous[name] is not None:
            _require(MARKER in previous[name], f"{name} 已有其他页面，拒绝覆盖")

    def move(src, dst, sha):
        if src == dst:
            return
        file, target = _safe(root, src), _safe(root, dst)
        _require(not target.exists() and trace.hash_file(root, src) == sha, "成片目标已占用或来源指纹已变")
        target.parent.mkdir(parents=True, exist_ok=True)
        project_files._move(file, target)
        moved.append((src, dst, sha))

    try:
        yield move
        if moved:
            history_index.record_moves(root, moved, action="commerce")
    except Exception:
        for src, dst, sha in reversed(moved):
            _require(not (root / src).exists() and trace.hash_file(root, dst) == sha, "回退时媒体已变化，保留现场")
            project_files._move(root / dst, root / src)
        for name, text in previous.items():
            if text is None:
                (root / name).unlink(missing_ok=True)
            else:
                with state_io.atomic_writer(root / name) as stream:
                    stream.write(text)
        raise


def activate(root, doc, film, edit, page, *, new=False):
    history = doc["history"][:] if doc else []
    old = doc["film"] if doc else None
    final = state_io.short_master(root)
    if final:
        _require(old and old["status"] == "approved" and final == root / old["path"],
                 "已有未登记的交付主片，请先核对归属")
    with _updates(root) as move:
        if old and old["status"] == "approved" and (new or film["status"] == "rejected"):
            # 撤回交付时同步归档旧包，避免仍从发布入口读到旧主片。
            release = script.release_file(root)
            package = script._load(root, release, optional=True)
            if package is not None:
                if __package__:
                    from .commerce_jobs import digest
                else:
                    from commerce_jobs import digest
                signed = {k: v for k, v in package.items() if k != "release_sha256"}
                _require(digest(signed) == package.get("release_sha256") and package.get("artifact") == old["path"]
                         and package.get("artifact_sha256") == old["sha256"], "旧发布包校验失败，请核对主片与收据")
                backup = script.release_file(root, "history/" + package["release_sha256"] + ".json")
                move(release, backup, trace.hash_file(root, release))
        if new and old:
            target = destination(root, old["version"], "history")
            _require(trace.hash_file(root, old["receipt"]) == old["receipt_sha256"]
                     and trace.hash_file(root, old["path"]) == old["sha256"], "上一版回执或视频已变，请先核对")
            move(old["path"], target, old["sha256"])
            history.append({**old, "path": target})
        elif not new:
            move(old["path"], film["path"], film["sha256"])
        _require(trace.hash_file(root, film["path"]) == film["sha256"], "当前带货成片摘要不符")
        value = {"schema": 1, "mode": "commerce", "version": film["version"],
                 "shots": intervals(edit, film), "film": film, "history": history}
        write_page(root, REVIEW, page)
        fresh = target if new and old else film["path"]
        write_page(root, HISTORY, history_page(root, value, fresh=fresh))
        state_io.write_json(root / MANIFEST, value)
