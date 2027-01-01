# -*- coding: utf-8 -*-
"""分镜生成清单（manifest）工具（2026-10-17 建）。

用途：记录每段分镜视频的生成信息（提示词版本、参考图、定稿/候选状态），
供验收前核对「相邻两段是否同源」——混源批次是接缝跳跃的常见结构性来源。

数据文件：<分镜目录>/视频段/_manifest.json，兼容 <分镜目录>/_manifest.json。

用法：
  python scripts/manifest.py init <分镜目录> --batch demo [--script-version v1] [--scene-state S-01@day-crowd] [--force]
  python scripts/manifest.py backfill-hash <分镜目录> --backfill-hash <分镜.json> [--by-order]
  python scripts/manifest.py set  <分镜目录> --shot "LOOK 01" --status 定稿 --script-version v1 --scene-state S-01@day-crowd
  python scripts/manifest.py list <分镜目录>
  python scripts/manifest.py verify <分镜目录> [--expect-version v21] [--expect-scene S-01@day-crowd] [--json]
  python scripts/manifest.py selftest

约定：
  - 只维护元数据，不动视频文件；--status: 定稿/候选/待核（默认 待核）。
  - verify 检查：①同一提示词版本（或与 --expect-version 一致）②状态是否齐为定稿
    ③文件是否仍在目录中 ④场景 state 是否全片一致（混用两版场景即混源）
    ⑤默认校验整批提示词哈希，backfill-hash 绑定后逐镜对照分镜原文；
    输出不一致清单（退出码 1＝有问题）。
  - script_version 是人手填的标签，不绑定提示词正文；prompt_sha256 才是内容指纹。
    老清单无该字段时降级为警告，不阻断（--strict-hash 可升级为错误）。
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime
from functools import wraps
from pathlib import Path

if __package__:
    from .input_freeze import project_root, sha256_file
    from .state_io import source_files, strict_json, watch_file, write_json, write_lock
    from .validate_storyboard import SHOT_STEM, load as load_storyboard, shot_key
else:
    from input_freeze import project_root, sha256_file
    from state_io import source_files, strict_json, watch_file, write_json, write_lock
    from validate_storyboard import SHOT_STEM, load as load_storyboard, shot_key

MANIFEST_NAME = "_manifest.json"


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def normalize_prompt(text: str) -> str:
    """提示词规范化，哈希口径的唯一入口。

    去首尾空白、内部连续空白压成单空格、换行统一 \\n、不做大小写变换
    （中文无大小写，英文大小写有语义）。
    改本函数等于改变哈希口径——历史清单的 prompt_sha256 会全部失效，需配迁移脚本。
    """
    s = text.replace("\r\n", "\n").replace("\r", "\n")
    s = re.sub(r"[ \t\f\v]+", " ", s)
    s = re.sub(r"\n{2,}", "\n", s)
    return s.strip()


def prompt_hash(text: str) -> str:
    """提示词正文的 sha256 前 12 位。"""
    return hashlib.sha256(normalize_prompt(text).encode("utf-8")).hexdigest()[:12]


def _storyboard_hashes(d, source, field):
    """只读取清单同目录的分镜 JSON。视频段目录还允许使用上一级的分镜。"""
    if field not in ("video_prompt", "prompt_text"):
        raise ValueError("未知的提示词字段")
    if not isinstance(source, str) or not source:
        raise ValueError("缺少分镜来源 prompt_source")
    directory = d.resolve()
    name = source
    if directory.name == "视频段" and source.startswith("../"):
        directory = directory.parent
        name = source[3:]
    if (not re.fullmatch(r"[^/\\:\0]+\.json", name, re.IGNORECASE)
            or name.casefold() == MANIFEST_NAME):
        raise ValueError("分镜来源须是同目录的 JSON 文件名，视频段目录也可用 ../文件名.json")
    sb = directory / name
    if sb.is_symlink() or not sb.is_file() or sb.resolve().parent != directory:
        raise ValueError(f"分镜来源缺失或为外部链接：{source}")
    payload = load_storyboard(sb)
    shots = payload.get("shots") if isinstance(payload, dict) else None
    if not isinstance(shots, list) or not shots:
        raise ValueError(f"{source} 缺少非空 shots 数组")
    hashes, seen = {}, set()
    for i, row in enumerate(shots, 1):
        if not isinstance(row, dict) or not row:
            raise ValueError(f"{source} 第 {i} 镜须为非空对象")
        key = row.get("shot_number", row.get("shot"))
        if type(key) not in (int, str) or not str(key).strip():
            raise ValueError(f"{source} 第 {i} 镜缺少有效镜号")
        key = str(key).strip()
        if shot_key(key) in seen:
            raise ValueError(f"{source} 镜号重复：{key}")
        seen.add(shot_key(key))
        text = row.get(field) if field == "video_prompt" else row.get(field, row.get("prompt"))
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"{source} 镜号 {key} 的 {field} 须为非空文本")
        hashes[key] = prompt_hash(text)
    return hashes


def _order_key(row):
    n = row.get("order")
    return str(n) if type(n) is int and n > 0 else None


def _bound_hashes(d, data):
    """按已记录的绑定对照当前分镜。校验时不重新猜测镜号。"""
    shots = data["shots"]
    if not shots:
        return {}
    source = shots[0].get("prompt_source")
    if any(s.get("prompt_source") != source for s in shots):
        raise ValueError("逐镜清单混用了不同的分镜来源")
    field = data.get("prompt_field", "prompt_text")
    return _match_hashes(shots, source, _storyboard_hashes(d, source, field))


def _match_hashes(shots, source, hashes):
    keys = {shot_key(k): k for k in hashes}
    bound, used = {}, set()
    for s in shots:
        key = s.get("prompt_shot")
        if not isinstance(key, str) or shot_key(key) not in keys:
            raise ValueError(f"{s['shot']} 绑定的分镜号缺失：{source}#{key}")
        key = shot_key(key)
        if key != shot_key(s["shot"]) and (SHOT_STEM.fullmatch(s["shot"]) or key != _order_key(s)):
            raise ValueError(f"{s['shot']} 与绑定的分镜号 {key} 不符")
        if key in used or s["shot"] in bound:
            raise ValueError(f"重复绑定：{s['shot']} → {source}#{key}")
        used.add(key)
        bound[s["shot"]] = hashes[keys[key]]
    return bound


def read_manifest(d: Path):
    mf = d / MANIFEST_NAME
    data = strict_json(mf.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or not isinstance(data.get("shots"), list):
        raise ValueError(f"清单缺少 shots 数组：{mf}")
    for i, row in enumerate(data["shots"], 1):
        if (not isinstance(row, dict)
                or not all(isinstance(row.get(k), str) and row[k].strip()
                           for k in ("shot", "file", "status"))
                or not all(isinstance(row.get(k) or "", str)
                           for k in ("script_version", "scene_state", "prompt_sha256"))):
            raise ValueError(f"清单第 {i} 条字段无效：{mf}")
    return mf, data


def tracked_shot(unit, shot, tracked):
    """恢复实际任务号，拒绝同一集对同一数字镜号使用两个独立任务名。"""
    key = shot_key(shot)
    matches = {name for u, name in tracked if unit == u and shot_key(name) == key}
    if len(matches) > 1:
        raise ValueError(f"{unit} 镜号 {shot} 对应多个任务名，无法唯一核对")
    return next(iter(matches), str(shot))


def shot_unit(root, folder, shot, tracked):
    """分镜清单和审片枚举共用。仅有同镜任务时才把单条工程的目录名映射到「本片」。"""
    if folder.name == "分镜" and folder.parent.name.startswith("第") and folder.parent.name.endswith("集"):
        return folder.parent.name
    if folder == root or (folder.parent == root and folder.name in {
            "04_分镜", "07_分镜", "05_shots", "05_分镜", "分镜"}):
        units = {u for u, name in tracked if u in {"本片", "短片"} and shot_key(name) == shot_key(shot)}
        if len(units) > 1:
            raise ValueError(f"镜号 {shot} 同时登记为本片和短片")
        if units:
            return units.pop()
    return folder.name


def trace_issues(root: Path, latest_successes, *, _cache=None):
    """核对已存在的清单。与任务表按集和镜号或精确产物路径交叉查找。"""
    root = root.resolve()
    issues = []
    by_file = {}
    by_shot = {}
    for row in latest_successes:
        if row["shot"] == "整片":
            continue
        key = row["unit"], row["shot"]
        path = root / row["artifact"]
        if path in by_file:
            other = by_file[path]
            issues.append(f"{'/'.join(key)} 与 {other['unit']}/{other['shot']} 使用相同回执文件")
        by_file[path] = by_shot[key] = row

    for mf in source_files(root, (MANIFEST_NAME,)):
        if mf.name != MANIFEST_NAME:
            continue
        folder = mf.parent.parent if mf.parent.name == "视频段" else mf.parent
        try:
            if not mf.resolve().is_relative_to(root):
                raise ValueError
            watch_file(mf, _cache)
            _, data = read_manifest(mf.parent)
        except (OSError, ValueError, RuntimeError):
            issues.append(f"清单无法核对生成记录：{mf.relative_to(root)}")
            continue
        for shot in data["shots"]:
            try:
                unit = shot_unit(root, folder, shot["shot"], by_shot)
                name = tracked_shot(unit, shot["shot"], by_shot)
            except ValueError as exc:
                issues.append(str(exc))
                continue
            path = mf.parent / shot["file"]
            row = by_shot.get((unit, name)) or by_file.get(path)
            if row is None:
                continue
            where = f"{row['unit']}/{row['shot']} 第 {row['attempt']} 次"
            episode_mismatch = unit.startswith("第") and unit.endswith("集") and unit != row["unit"]
            if episode_mismatch or shot_key(shot["shot"]) != shot_key(row["shot"]) or path != root / row["artifact"]:
                issues.append(f"{where} 清单的集号、镜号或产物路径与回执不符")
            expected = shot.get("prompt_sha256") or data.get("prompt_sha256")
            if expected and expected != row["prompt_sha256"]:
                issues.append(f"{where} 清单提示词与实际生成正文不符")
    return issues


def load_dir(d: Path):
    try:
        return read_manifest(d)
    except (ValueError, OSError) as exc:
        print(f"清单读取失败，请核对 {d / MANIFEST_NAME}：{exc}", file=sys.stderr)
        sys.exit(2)


def save(mf: Path, data: dict):
    data["updated"] = now()
    write_json(mf, data, indent=1)


def _locked(command):
    @wraps(command)
    def run(args):
        folder = Path(args.dir)
        if not folder.is_dir():
            print(f"目录不存在：{folder}", file=sys.stderr)
            sys.exit(2)
        try:
            with write_lock(folder / MANIFEST_NAME):
                return command(args)
        except OSError as exc:
            print(f"清单写入失败：{exc}", file=sys.stderr)
            sys.exit(4)
        except ValueError as exc:
            print(f"清单未修改：{exc}", file=sys.stderr)
            sys.exit(2)
    return run


def scan(d: Path, pattern: str):
    if pattern == "*.mp4" and (d / "视频段").is_dir():
        pattern = "视频段/*.mp4"
    files = [p for p in d.glob(pattern) if p.is_file() and not p.is_symlink()
             and p.resolve().is_relative_to(d.resolve())
             and not {"历史版本", "废弃", "审核", "成片"}.intersection(p.relative_to(d).parts[:-1])]
    # 开场排最前（"LOOK  0" 字符串序本就在前，此处再兜底）
    files.sort(key=lambda p: (0 if "0" in p.stem[:8] and "开场" in p.stem else 1, p.name))
    return files


def current_rows(folder):
    """只认显式送审清单；旧项目交由调用方按旧清单逐项核对。"""
    if __package__:
        from . import versions
    else:
        import versions
    data = versions.read(folder.resolve())
    if data is None or data.get("mode") == "commerce":
        return None
    by_key = {}
    for name, entry in data["shots"].items():
        key = shot_key(name)
        if key in by_key:
            raise ValueError(f"当前清单镜号重复：{name}")
        by_key[key] = entry
    return by_key


def _clip_identity(p):
    match = SHOT_STEM.fullmatch(p.stem)
    if not match:
        return p.stem, None
    version = int(match[2]) if match[2] else None
    if version == 0:
        raise ValueError(f"片段版本号须大于零：{p.name}")
    return match[1], version


def _verify_clip(directory, folder, row, current):
    """定稿写入和独立核验共用同一份片段证据。"""
    file = Path(row["file"])
    if ".." in file.parts or file.anchor:
        raise ValueError(f"文件路径须相对清单目录：{row['shot']} → {file}")
    path = directory / file
    if not path.is_file():
        raise ValueError(f"文件缺失：{row['shot']} → {file}")
    if path.is_symlink() or path.resolve() != path:
        raise ValueError(f"片段路径不能是链接：{file}")
    key = shot_key(row["shot"])
    name, version = _clip_identity(path)
    if version is not None and shot_key(name) != key:
        raise ValueError(f"片段镜号不符：{row['shot']} → {file}")
    # 兼容旧清单把“段01_v003”整体作为镜号；版本不能靠去掉后缀混过核验。
    old = SHOT_STEM.fullmatch(row["shot"])
    if (old and old[2] and int(old[2]) != version) or (
            "version" in row and (type(row["version"]) is not int or row["version"] != version)):
        raise ValueError(f"片段版本号不符：{file}")
    digest = sha256_file(path) if "sha256" in row or current is not None else None
    if "sha256" in row and row["sha256"] != digest:
        raise ValueError(f"片段摘要不符：{file}")
    if current is not None and (
            key not in current or path != project_root(folder) / current[key]["path"]
            or current[key]["version"] != version or current[key]["sha256"] != digest):
        raise ValueError(f"与当前送审片段不符：{file}")


@_locked
def cmd_init(args):
    d = Path(args.dir).resolve()
    mf = d / MANIFEST_NAME
    if mf.exists() and not args.force:
        print(f"清单已存在：{mf}（要重建加 --force）")
        sys.exit(2)
    ph = prompt_hash(args.prompt) if args.prompt else ""
    shots, seen = [], set()
    folder = d.parent if d.name == "视频段" else d
    current = current_rows(folder)
    files = scan(d, args.pattern)
    if current is not None:
        expected = {project_root(folder) / s["path"] for s in current.values()}
        files = [p for p in files if p in expected]
        if set(files) != expected:
            raise ValueError("当前版本清单中存在缺失、位置或后缀不符的片段")
    for i, p in enumerate(files, 1):
        name, version = _clip_identity(p)
        key = shot_key(name)
        if key in seen:
            raise ValueError(f"镜号 {name} 有多个视频，请先明确当前送审版并隔离旧版")
        seen.add(key)
        digest = sha256_file(p)
        if current is not None and (key not in current or current[key]["sha256"] != digest
                                    or current[key]["version"] != version):
            raise ValueError(f"当前片段与送审清单不符：{p.name}")
        shots.append({
            "order": i,
            "shot": name,
            **({"version": version} if version is not None else {}),
            "sha256": digest,
            "file": p.relative_to(d).as_posix(),
            "mtime": datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
            "script_version": args.script_version or "",
            "scene_state": args.scene_state or "",
            "refs": [],
            "prompt_sha256": ph,
            "prompt_source": args.prompt_source or "",
            "status": "待核",
            "note": "",
        })
    data = {"batch": args.batch or "", "script_version": args.script_version or "",
            "scene_state": args.scene_state or "",
            "prompt_sha256": prompt_hash(args.prompt) if args.prompt else "",
            "updated": now(), "shots": shots}
    save(mf, data)
    print(f"已建清单：{mf}（{len(shots)} 段）")
    if args.prompt:
        print(f"提示词哈希：{data['prompt_sha256']}（来源 {args.prompt_source or '未标注'}）")


def find_shot(data, key: str):
    if not key.strip():
        return None
    exact = [s for s in data["shots"] if key in (s["shot"], s["file"], Path(s["file"]).stem)]
    match = SHOT_STEM.fullmatch(key)
    if match:
        matches = exact or [s for s in data["shots"] if not match[2] and shot_key(s["shot"]) == shot_key(key)]
    else:
        matches = exact or [s for s in data["shots"] if s["shot"].startswith(key)]
    if len(matches) > 1:
        print(f"镜号 {key} 匹配多项，请指定完整镜号或文件名", file=sys.stderr)
        sys.exit(2)
    return matches[0] if matches else None


@_locked
def cmd_set(args):
    mf, data = load_dir(Path(args.dir))
    s = find_shot(data, args.shot)
    if args.status is not None and args.status not in ("待核", "候选", "定稿"):
        print("状态须为待核、候选或定稿", file=sys.stderr)
        sys.exit(2)
    if not s:
        print(f"未找到：{args.shot}（可用 list 查看）")
        sys.exit(2)
    if args.status == "定稿":
        directory = Path(args.dir).resolve()
        folder = directory.parent if directory.name == "视频段" else directory
        _verify_clip(directory, folder, s, current_rows(folder))
    old = s.get("prompt_sha256")
    new = prompt_hash(args.prompt) if args.prompt is not None else old
    if data.get("prompt_mode") == "per_shot":
        if args.prompt_source is not None and args.prompt_source != s.get("prompt_source"):
            print("逐镜清单不能单独更换分镜来源", file=sys.stderr)
            sys.exit(3)
        if args.prompt is not None or args.status == "定稿":
            try:
                expected = _bound_hashes(Path(args.dir), data)[s["shot"]]
            except (OSError, ValueError, RecursionError) as exc:
                print(f"分镜绑定无法核对：{exc}", file=sys.stderr)
                sys.exit(3)
            if new != expected:
                print("提示词与绑定的分镜正文不符，请先核对当前镜号与生成版本", file=sys.stderr)
                sys.exit(3)
            if old != new:
                if args.status not in (None, "待核"):
                    print("提示词已变更，须先待核再定稿", file=sys.stderr)
                    sys.exit(3)
                s["status"] = "待核"
    for k, v in [("script_version", args.script_version), ("status", args.status),
                 ("note", args.note), ("scene_state", args.scene_state),
                 ("prompt_source", args.prompt_source)]:
        if v is not None:
            s[k] = v
    if args.prompt is not None:
        s["prompt_sha256"] = new
    if args.refs is not None:
        s["refs"] = [x for x in args.refs.split(";") if x]
    save(mf, data)
    print(f"已更新 {s['shot']}：version={s.get('script_version') or '-'} scene={s.get('scene_state','') or '-'} status={s['status']}")


def cmd_list(args):
    _, data = load_dir(Path(args.dir))
    print(f"批次 {data.get('batch','')}  脚本版本 {data.get('script_version','')}  更新 {data.get('updated','')}")
    for i, s in enumerate(data["shots"], 1):
        print(f"  {s.get('order', i):>2}  {s['shot']:<24} {s['status']:<4} "
              f"v={s.get('script_version') or '-':<6} scene={s.get('scene_state') or '-':<16} "
              f"{s.get('mtime', '')}  refs={len(s.get('refs') or [])}")


def verify(d, data, *, version="", scene="", prompt_sha="", strict_hash=False):
    """同源检查由 CLI 和接缝底账共用，保留非阻断警告。"""
    expect = version or data.get("script_version") or ""
    expect_scene = scene or data.get("scene_state") or ""
    mode = data.get("prompt_mode", "batch")
    issues, warns = [], []
    if not data["shots"]:
        issues.append("清单为空，没有可核对的视频段")
    d = d.resolve()
    folder = d.parent if d.name == "视频段" else d
    try:
        current = current_rows(folder)
    except (OSError, ValueError) as exc:
        current = None
        issues.append(f"当前版本清单无法核对：{exc}")
    seen, files = set(), set()
    versions, scenes, hashes = {}, {}, {}
    for s in data["shots"]:
        fp = d / s["file"]
        if fp in files:
            issues.append(f"视频重复登记：{s['file']}")
        files.add(fp)
        key = shot_key(s["shot"])
        if key in seen:
            issues.append(f"镜号重复：{s['shot']}")
        seen.add(key)
        try:
            _verify_clip(d, folder, s, current)
        except (ValueError, OSError) as exc:
            issues.append(str(exc))
        v = s.get("script_version") or "(未记)"
        versions.setdefault(v, []).append(s["shot"])
        if s["status"] != "定稿":
            issues.append(f"非定稿：{s['shot']}（{s['status']}）")
        if expect and v != expect:
            issues.append(f"版本不符：{s['shot']} 记 {v}，期望 {expect}")
        ss = s.get("scene_state") or "(未记)"
        scenes.setdefault(ss, []).append(s["shot"])
        if expect_scene and ss != expect_scene:
            issues.append(f"场景版本不符：{s['shot']} 记 {ss}，期望 {expect_scene}")
        # 提示词内容指纹：版号是人填标签，哈希才是内容；版号相同但哈希不同＝同名不同内容
        h = s.get("prompt_sha256") or ""
        if h:
            if not re.fullmatch(r"[0-9a-f]{12}", h):
                issues.append(f"提示词哈希格式无效：{s['shot']}（应为 SHA-256 前 12 位）")
            hashes.setdefault(h, []).append(s["shot"])
    if current is not None and set(current) - seen:
        issues.append("清单漏记当前送审片段：" + "、".join(sorted(set(current) - seen)))
    if len(versions) > 1:
        issues.append("脚本版本不一致：" + "、".join(versions))
    if len(scenes) > 1:
        issues.append("场景 state 不一致（混用两版场景即混源）：" +
                      "；".join(f"{v}×{len(vs)}" for v, vs in scenes.items()))

    # 哈希核对
    no_hash = [s["shot"] for s in data["shots"] if not (s.get("prompt_sha256") or "")]
    if mode == "per_shot":
        try:
            bound = _bound_hashes(d, data)
        except (OSError, ValueError, RecursionError) as exc:
            issues.append(f"分镜绑定无法核对：{exc}")
        else:
            for s in data["shots"]:
                if s.get("prompt_sha256") != bound[s["shot"]]:
                    issues.append(f"提示词与当前分镜正文不符：{s['shot']} → "
                                  f"{s['prompt_source']}#{s['prompt_shot']}")
    elif mode != "batch" or any("prompt_shot" in s for s in data["shots"]):
        issues.append("清单提示词模式无效，逐镜绑定须声明 prompt_mode=per_shot")
    elif len(hashes) > 1:
        detail = "；".join(f"{h}×{len(vs)}" for h, vs in hashes.items())
        issues.append(f"提示词内容不一致（同名不同内容，版号相同但正文已改）：{detail}")
    # 旧整批哈希在首次绑定时核对并保留。逐镜改稿后各镜可有不同正文。
    initial_hash = data.get("prompt_sha256") if mode == "batch" else None
    if initial_hash and prompt_sha and prompt_sha != initial_hash:
        issues.append("指定的提示词哈希与清单记录的整批哈希冲突")
    expected_hash = prompt_sha or initial_hash
    if expected_hash:
        for h, vs in hashes.items():
            if h != expected_hash:
                issues.append(f"提示词哈希不符：{h}（{len(vs)} 段）期望 {expected_hash}")
    if no_hash and mode == "batch":
        msg = f"未记提示词哈希（{len(no_hash)} 段），无法验证内容同源：" + "、".join(no_hash[:5])
        if strict_hash:
            issues.append(msg + "（--strict-hash）")
        else:
            warns.append(msg)

    findings = [{"level": level, "rule": "manifest", "msg": msg,
                 "file": MANIFEST_NAME, "line": 0, "fix": "核对镜号、定稿记录及实际生成来源"}
                for level, messages in (("FAIL", issues), ("WARN", warns)) for msg in messages]
    return {"ok": not issues, "findings": findings,
            "summary": {"total": len(findings), "fail": len(issues), "warn": len(warns)},
            "versions": versions, "scenes": scenes, "hashes": hashes, "prompt_mode": mode,
            "prompt_field": data.get("prompt_field", "prompt_text") if mode == "per_shot" else None}


def cmd_verify(args):
    d = Path(args.dir)
    mf, data = load_dir(d)
    result = verify(d, data, version=args.expect_version, scene=args.expect_scene,
                    prompt_sha=args.expect_prompt_sha, strict_hash=args.strict_hash)
    if getattr(args, "json", False):
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if not result["ok"]:
            sys.exit(1)
        return
    print(f"清单 {mf}  批次 {data.get('batch','')}  共 {len(data['shots'])} 段")
    for name, key in (("版本", "versions"), ("场景 state ", "scenes"), ("提示词哈希", "hashes")):
        if result[key]:
            print(name + "分布：" + "；".join(f"{v}×{len(vs)}" for v, vs in result[key].items()))
    issues = [f["msg"] for f in result["findings"] if f["level"] == "FAIL"]
    warns = [f["msg"] for f in result["findings"] if f["level"] == "WARN"]
    if warns:
        print("\n警告：" + str(len(warns)) + " 项——")
        for w in warns:
            print("  -", w)
    if issues:
        print(f"\n同源核对：{len(issues)} 项待处理——")
        for it in issues:
            print("  -", it)
        sys.exit(1)
    checked = ("、逐镜提示词与分镜正文一致" if result["prompt_mode"] == "per_shot"
               else "、提示词内容一致" if result["hashes"] and not warns else "")
    print(f"\n同源核对：通过（全部定稿、版本一致、场景 state 一致、文件在位{checked}）")


@_locked
def cmd_backfill(args):
    """全量确认镜号、来源和旧哈希后再原子写入，拒绝借回填改写历史。"""
    d = Path(args.dir)
    mf, data = load_dir(d)
    sb = Path(args.backfill_hash)
    try:
        if not data["shots"]:
            raise ValueError("清单为空")
        mode = data.get("prompt_mode", "batch")
        if mode not in ("batch", "per_shot"):
            raise ValueError("清单提示词模式无效")
        initial_hash = data.get("prompt_sha256") if mode == "batch" else None
        source = Path(os.path.relpath(sb, d)).as_posix()
        field = getattr(args, "prompt_field", None) or data.get("prompt_field", "prompt_text")
        if data.get("prompt_mode") == "per_shot" and data.get("prompt_field", "prompt_text") != field:
            raise ValueError("已有绑定不能通过回填切换提示词字段")
        hashes = _storyboard_hashes(d, source, field)
        keys = {shot_key(k): k for k in hashes}
        same_source = (Path(source), sb, sb.absolute())
        for s in data["shots"]:
            key = keys.get(shot_key(s["shot"]))
            if key is None and getattr(args, "by_order", False) and not SHOT_STEM.fullmatch(s["shot"]):
                key = keys.get(_order_key(s))
            if key not in hashes:
                raise ValueError(f"{s['shot']} 未匹配到分镜号，请核对 shot_number")
            if shot_key(s.get("prompt_shot", key)) != shot_key(key):
                raise ValueError(f"{s['shot']} 已绑定其他镜号")
            old_source = s.get("prompt_source")
            if old_source and (not isinstance(old_source, str) or Path(old_source) not in same_source):
                raise ValueError(f"{s['shot']} 已有不同的提示词来源")
            s.update(prompt_source=source, prompt_shot=key)
        bound = _match_hashes(data["shots"], source, hashes)
        for s in data["shots"]:
            h = bound[s["shot"]]
            if any(old and old != h for old in (initial_hash, s.get("prompt_sha256"))):
                raise ValueError(f"{s['shot']} 已有不同的提示词哈希，请先核对原始生成版本")
            s["prompt_sha256"] = h
    except (OSError, ValueError, RecursionError) as exc:
        print(f"回填失败，清单未修改：{exc}", file=sys.stderr)
        sys.exit(2)
    data["prompt_mode"] = "per_shot"
    data["prompt_field"] = field
    save(mf, data)
    print(f"已逐镜绑定 {len(bound)} 段提示词哈希（来源 {source} 的 {field}）")
    print("下一步：重跑 verify 复核")


def selftest():
    tmp = Path(tempfile.mkdtemp(prefix="mf_st_"))
    try:
        for n in ["LOOK  0 · 开场.mp4", "LOOK 01 · 甲.mp4", "LOOK 02 · 乙.mp4"]:
            (tmp / n).write_bytes(b"stub")
        ns = argparse.Namespace(dir=str(tmp), pattern="*.mp4", batch="test",
                                script_version="v21", scene_state="S-01@day-crowd",
                                prompt="", prompt_source="", force=False)
        cmd_init(ns)
        _, data = load_dir(tmp)
        assert len(data["shots"]) == 3 and data["shots"][0]["shot"].startswith("LOOK  0"), "初始化排序错误"
        assert data["scene_state"] == "S-01@day-crowd", "场景 state 未写入"
        ns2 = argparse.Namespace(dir=str(tmp), shot="LOOK 01", script_version=None,
                                 status="定稿", note="优选第 2 次", refs="a.jpg;b.jpg",
                                 scene_state=None, prompt=None, prompt_source=None)
        cmd_set(ns2)
        _, data = load_dir(tmp)
        s = find_shot(data, "LOOK 01")
        assert s["status"] == "定稿" and s["refs"] == ["a.jpg", "b.jpg"], "set 未生效"
        # verify 应因未全定稿而失败（exit 1）
        import contextlib, io
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                cmd_verify(argparse.Namespace(dir=str(tmp), expect_version="v21",
                                              expect_scene="", expect_prompt_sha="",
                                              strict_hash=False))
            raise AssertionError("verify 应报 2 项非定稿")
        except SystemExit as e:
            assert e.code == 1, f"verify 退出码应为 1，实际 {e.code}"
        # 全部定稿 + 同一场景 state → 应通过
        for name in ["LOOK  0 · 开场", "LOOK 02 · 乙"]:
            cmd_set(argparse.Namespace(dir=str(tmp), shot=name, script_version=None,
                                      status="定稿", note=None, refs=None,
                                      scene_state=None, prompt=None, prompt_source=None))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cmd_verify(argparse.Namespace(dir=str(tmp), expect_version="v21",
                                          expect_scene="S-01@day-crowd",
                                          expect_prompt_sha="", strict_hash=False))
        assert "通过" in buf.getvalue(), "同源清单应通过"
        # 混入另一版场景 → 应失败
        cmd_set(argparse.Namespace(dir=str(tmp), shot="LOOK 02", script_version=None,
                                   status=None, note=None, refs=None,
                                   scene_state="S-01@night-empty",
                                   prompt=None, prompt_source=None))
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                cmd_verify(argparse.Namespace(dir=str(tmp), expect_version="v21",
                                              expect_scene="", expect_prompt_sha="",
                                              strict_hash=False))
            raise AssertionError("verify 应报场景 state 不一致")
        except SystemExit as e:
            assert e.code == 1, f"场景不一致退出码应为 1，实际 {e.code}"
        assert "场景 state 不一致" in buf.getvalue(), "未输出场景不一致清单"

        # === 提示词哈希用例 ===
        # 规范化：同一提示词的不同空白形态必须算出同一哈希
        a = prompt_hash("  中景，@顾寒 站在门口。\n\n  冷调侧光。  ")
        b = prompt_hash("中景，@阿青 站在门口。\r\n冷调侧光。")
        c = prompt_hash("中景，@阿青 站在门口。\n冷调侧光。")
        assert b == c, f"空白形态不同应同哈希：{b} != {c}"
        assert a != c, "主体不同应不同哈希"
        assert len(c) == 12, f"哈希应 12 位，实际 {len(c)}"

        # 同名不同内容：版号相同但提示词已改 → verify 必须报错
        for name in ["LOOK  0 · 开场", "LOOK 01", "LOOK 02"]:
            cmd_set(argparse.Namespace(dir=str(tmp), shot=name, script_version=None,
                                      status=None, note=None, refs=None,
                                      scene_state=None, prompt="原始提示词",
                                      prompt_source="sb.json"))
        cmd_set(argparse.Namespace(dir=str(tmp), shot="LOOK 02", script_version=None,
                                   status=None, note=None, refs=None,
                                   scene_state=None, prompt="改过的提示词",
                                   prompt_source="sb.json"))
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                cmd_verify(argparse.Namespace(dir=str(tmp), expect_version="v21",
                                              expect_scene="", expect_prompt_sha="",
                                              strict_hash=False))
            raise AssertionError("版号相同但提示词不同，verify 应失败")
        except SystemExit as e:
            assert e.code == 1
        assert "同名不同内容" in buf.getvalue(), buf.getvalue()

        # 老清单无哈希 → 降级为警告，不阻断
        tmp2 = Path(tempfile.mkdtemp(prefix="mf_st2_"))
        try:
            for n in ["LOOK 01.mp4"]:
                (tmp2 / n).write_bytes(b"stub")
            cmd_init(argparse.Namespace(dir=str(tmp2), pattern="*.mp4", batch="old",
                                       script_version="v1", scene_state="",
                                       prompt="", prompt_source="", force=False))
            cmd_set(argparse.Namespace(dir=str(tmp2), shot="LOOK 01", script_version=None,
                                      status="定稿", note=None, refs=None,
                                      scene_state=None, prompt=None, prompt_source=None))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cmd_verify(argparse.Namespace(dir=str(tmp2), expect_version="v1",
                                              expect_scene="", expect_prompt_sha="",
                                              strict_hash=False))
            assert "通过" in buf.getvalue(), "无哈希的老清单应通过"
            assert "未记提示词哈希" in buf.getvalue(), "应给哈希缺失警告"
            # strict 升级为错误
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    cmd_verify(argparse.Namespace(dir=str(tmp2), expect_version="v1",
                                                  expect_scene="", expect_prompt_sha="",
                                                  strict_hash=True))
                raise AssertionError("--strict-hash 应让无哈希成为错误")
            except SystemExit as e:
                assert e.code == 1
            # 回填后应通过且带哈希
            sb = tmp2 / "sb.json"
            sb.write_text(json.dumps({"shots": [{"shot_number": "LOOK 01",
                                                 "prompt_text": "中景，人物入画。"}]},
                                     ensure_ascii=False), encoding="utf-8")
            cmd_backfill(argparse.Namespace(dir=str(tmp2), backfill_hash=str(sb)))
            _, d2 = load_dir(tmp2)
            assert d2["shots"][0]["prompt_sha256"], "回填未写入哈希"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cmd_verify(argparse.Namespace(dir=str(tmp2), expect_version="v1",
                                              expect_scene="", expect_prompt_sha="",
                                              strict_hash=True))
            assert "通过" in buf.getvalue(), "回填后 strict 应通过"
        finally:
            shutil.rmtree(tmp2, ignore_errors=True)
        print("selftest PASS（含提示词哈希：规范化/同名不同内容/老清单降级/strict/回填）")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    if "--selftest" in sys.argv[1:]:
        selftest()
        return
    ap = argparse.ArgumentParser(description="分镜生成清单（manifest）工具")
    sub = ap.add_subparsers(dest="cmd")
    p1 = sub.add_parser("init", help="扫描目录建清单")
    p1.add_argument("dir"); p1.add_argument("--pattern", default="*.mp4")
    p1.add_argument("--batch", default=""); p1.add_argument("--script-version", default="")
    p1.add_argument("--scene-state", default="", help="场景单 state（如 S-01@day-crowd）")
    p1.add_argument("--prompt", default="", help="提示词正文（算出 prompt_sha256 写入）")
    p1.add_argument("--prompt-source", default="", help="提示词来源路径，如 分镜/sb.json#组01")
    p1.add_argument("--force", action="store_true")
    p2 = sub.add_parser("set", help="更新条目")
    p2.add_argument("dir"); p2.add_argument("--shot", required=True)
    p2.add_argument("--script-version"); p2.add_argument("--status"); p2.add_argument("--note")
    p2.add_argument("--scene-state", help="该镜使用的场景 state")
    p2.add_argument("--refs", help="分号分隔的参考图清单")
    p2.add_argument("--prompt", help="提示词正文（算出 prompt_sha256 写入）")
    p2.add_argument("--prompt-source", help="提示词来源路径")
    p3 = sub.add_parser("list", help="列出清单"); p3.add_argument("dir")
    p4 = sub.add_parser("verify", help="同源核对")
    p4.add_argument("dir"); p4.add_argument("--expect-version", default="")
    p4.add_argument("--expect-scene", default="", help="期望的场景 state")
    p4.add_argument("--expect-prompt-sha", default="", help="期望的提示词哈希")
    p4.add_argument("--json", action="store_true")
    p4.add_argument("--strict-hash", action="store_true",
                    help="无哈希升级为错误（已全量回填的项目用）")
    p6 = sub.add_parser("backfill-hash", help="从分镜 JSON 回填提示词哈希")
    p6.add_argument("dir"); p6.add_argument("--backfill-hash", required=True,
                                            help="清单同目录的分镜 JSON 路径，视频段目录还可用上一级的 JSON")
    p6.add_argument("--by-order", action="store_true",
                    help="仅非数字镜号未匹配时允许按现有 order 找同号分镜，兼容前导零")
    p6.add_argument("--prompt-field", choices=("prompt_text", "video_prompt"),
                    help="指定实际生成所用正文，首次默认 prompt_text。video_prompt 缺失时不回退。")
    sub.add_parser("selftest", help="自检")
    args = ap.parse_args()
    if args.cmd == "init":
        cmd_init(args)
    elif args.cmd == "set":
        cmd_set(args)
    elif args.cmd == "list":
        cmd_list(args)
    elif args.cmd == "verify":
        cmd_verify(args)
    elif args.cmd == "backfill-hash":
        cmd_backfill(args)
    elif args.cmd == "selftest":
        selftest()
    else:
        ap.print_help()
        sys.exit(2)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
