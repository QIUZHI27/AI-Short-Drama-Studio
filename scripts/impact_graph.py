# -*- coding: utf-8 -*-
"""改稿影响面依赖图（ai-short-drama-studio 技能）。

用途：把「改了某个角色/场景，哪些镜头和视频段要重出」从文件时间粗判
升级为按引用算出的精确清单。这是工作室改稿回流表的代码化。

数据来源（三份已存在的产物，不新建事实源）：
  1. 分镜 JSON 的静帧 prompt_text 与可选动态 video_prompt → 抽 @引用名 与 S-* 场景引用
  2. <项目>/_manifest.json → 每段对应的镜号与产物文件名
  3. <项目>/素材/ 与 场景板/ → 判断引用是否断链

数据文件：短视频 02_项目/_impact.json，短剧 02_项目文档/_impact.json，旧索引兼容根目录。

用法：
  python scripts/impact_graph.py build <项目> [--json]
  python scripts/impact_graph.py query <项目> --asset @顾寒 [--json]
  python scripts/impact_graph.py query <项目> --scene S-01@day-crowd [--json]
  python scripts/impact_graph.py selftest

约定：
  - _impact.json 不是事实源：事实源是分镜 JSON 与 _manifest.json，本文件只是索引。
  - query 除了列镜号与段，还按改稿回流表推出「成片也要重剪」，不让人自己查表。
  - 与 check_refs 同源：断链判定用同一套正则与忽略规则，两脚本结论必须一致。
"""
import argparse
from collections import Counter
import json
import os
import sys
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

if __package__:
    from . import check_refs, versions
    from .state_io import project_path, short_master, write_json
    from .validate_storyboard import load, shot_key as logical_id
    from .check_scene_plates import SCENE_REF_RE
else:
    import check_refs
    import versions
    from state_io import project_path, short_master, write_json
    from validate_storyboard import load, shot_key as logical_id
    from check_scene_plates import SCENE_REF_RE

HERE = Path(__file__).resolve().parent
IMPACT_NAME = "_impact.json"
SKIP_JSON = {"studio.json"} | check_refs.NON_TEXT_NAMES


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def episode_units(root: Path):
    """集目录列表：短剧为 第1集/第2集…，短视频为根目录本身。

    兼容两种布局：v3 七目录在 05_shots/第N集/，v2 是根下 第N集/。
    unit 的 shots 字段=分镜文件所在目录，下游一律用它，不再拼「分镜/」。
    """
    out = []

    def scan(base: Path, is_v3):
        for d in sorted(base.iterdir() if base.is_dir() else []):
            if d.is_dir() and d.name.startswith("第") and d.name.endswith("集"):
                out.append({"label": d.name, "dir": d,
                            "shots": d if is_v3 else d / "分镜"})

    bases = [root / name for name in ("04_分镜", "07_分镜", "05_分镜", "分镜", "05_shots")]
    for base in bases:
        scan(base, True)
    scan(root, False)
    if not out:
        single = next((base for base in bases if base.is_dir()), None)
        if single:
            out.append({"label": "single", "dir": root, "shots": single})
    return out


def storyboard_files(shots_dir: Path):
    if not shots_dir.is_dir():
        return []
    return sorted(p for p in shots_dir.glob("*.json")
                  if p.is_file() and p.name not in SKIP_JSON)


def extract_prompts(path: Path):
    """从分镜 JSON 抽 {镜号: 提示词文本}，合并同镜静帧和动态引用，保留旧版字段。"""
    try:
        data = load(path)
    except (ValueError, OSError, RecursionError) as exc:
        raise ValueError(f"分镜读取失败 {path}：{exc}") from exc
    shots = data.get("shots") if isinstance(data, dict) else None
    if not isinstance(shots, list) or not shots:
        raise ValueError(f"分镜缺少有效 shots 数组：{path}")
    out, seen = {}, set()
    for i, sh in enumerate(shots, 1):
        if not isinstance(sh, dict):
            raise ValueError(f"{path} 第 {i} 镜须为对象")
        raw = sh.get("shot_number")
        if raw is None or raw == "":
            raw = sh.get("shot", i)
        if isinstance(raw, bool) or not isinstance(raw, (int, str)):
            raise ValueError(f"{path} 第 {i} 镜的镜号须为整数或字符串")
        key = str(raw).strip()
        if not key or logical_id(key) in seen:
            raise ValueError(f"{path} 第 {i} 镜的镜号为空或重复：{key}")
        seen.add(logical_id(key))
        parts = [sh.get(k) for k in ("prompt_text", "prompt", "text", "content")]
        text = "\n".join(str(p) for p in parts if p)
        if not text.strip():
            raise ValueError(f"{path} 第 {i} 镜缺少可索引的提示词")
        if "video_prompt" in sh:
            video = sh["video_prompt"]
            if not isinstance(video, str) or not video.strip():
                raise ValueError(f"{path} 镜号 {key} 的 video_prompt 须为非空文本")
            text += "\n" + video
        out[key] = text
    return out


def load_manifest(unit_dir: Path, shots_dir: Path = None):
    """读 _manifest.json，返回 {镜号: 段文件名}。无清单返回空。"""
    d = shots_dir if shots_dir is not None else unit_dir / "分镜"
    out = {}
    for mf in (d / "_manifest.json", d / "视频段" / "_manifest.json"):
        if not mf.is_file():
            continue
        try:
            data = json.loads(mf.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, RecursionError) as exc:
            raise ValueError(f"清单读取失败 {mf}：{exc}") from exc
        if not isinstance(data, dict) or not isinstance(data.get("shots"), list):
            raise ValueError(f"清单缺少 shots 数组：{mf}")
        for s in data["shots"]:
            if not isinstance(s, dict) or not isinstance(s.get("file"), str) or not s.get("shot"):
                raise ValueError(f"清单镜号或文件名无效：{mf}")
            file = Path(s["file"])
            if file.anchor or ".." in file.parts or not file.name:
                raise ValueError(f"清单文件路径无效：{mf}")
            relative = mf.parent.relative_to(d) / file
            if len(relative.parts) == 1 and not (d / relative).is_file():
                relative = Path("视频段") / file
            key = logical_id(s["shot"])
            if key in out and out[key] != relative.as_posix():
                raise ValueError(f"{mf} 镜号 {key} 对应多个文件，请核对清单")
            out[key] = relative.as_posix()
    return out


def collect_assets(root: Path):
    """引用检查与影响面索引共用素材目录、文件类型及同名优先级。"""
    folder = check_refs.asset_dir(root)
    if folder is None:
        return {}
    return {name: path.relative_to(root).as_posix()
            for name, path in check_refs.collect_assets(folder, project=root).items()}


def build(root: Path):
    ref_re, is_ignored = check_refs.REF_RE, check_refs.is_ignored
    scene_re = SCENE_REF_RE
    assets = collect_assets(root)
    units = episode_units(root)
    asset_index, scene_index, shot_index = {}, {}, {}
    orphans = set()
    warnings = []

    for u in units:
        unit = u["label"]
        sbd = u["shots"]
        current = u["current"] = versions.read(sbd)
        if current is None:
            segmap = {key: (sbd / file).relative_to(root).as_posix()
                      for key, file in load_manifest(u["dir"], sbd).items()}
        elif current["mode"] == "commerce":
            segmap = {}  # 实拍时间段共用主片，不能伪造逐镜视频路径。
        else:
            segmap = {logical_id(key): row["path"] for key, row in current["shots"].items()}
        entries = [(sb.name, shot, text) for sb in storyboard_files(sbd)
                   for shot, text in extract_prompts(sb).items()]
        if not entries:
            entries = [(p.name, p.stem, p.read_text(encoding="utf-8", errors="replace"))
                       for p in sorted(sbd.glob("*.md")) if p.is_file()]
        counts = Counter(logical_id(shot) for _, shot, _ in entries)
        for shot, count in counts.items():
            if count > 1:
                warnings.append(f"{unit}/{shot} 出现在 {count} 份分镜中，已按文件区分，请核对视频段归属")
        for source, shot, text in entries:
            local_id = shot if counts[logical_id(shot)] == 1 else f"{source}/{shot}"
            shot_key = f"{unit}/{local_id}"
            if shot_key in shot_index:
                raise ValueError(f"镜号冲突：{shot_key}，请核对目录及分镜文件")
            # 先剔除 S-01@day-crowd 这类场景 state，否则其中的 @day-crowd 会被
            # 素材正则当成引用名，误报断链（场景 state 的 @ 是 state 分隔符，不是引用）
            scenes = sorted(set(scene_re.findall(text)))
            text_wo_scenes = scene_re.sub(" ", text)
            refs = sorted({m for m in ref_re.findall(text_wo_scenes) if not is_ignored(m)})
            seg = segmap.get(logical_id(local_id), "")
            shot_index[shot_key] = {
                "refs": [f"@{r}" for r in refs],
                "scenes": scenes,
                "segment": seg,
            }
            for r in refs:
                if r not in assets:
                    orphans.add(f"@{r}")
                e = asset_index.setdefault(f"@{r}", {
                    "kind": "character",
                    "source": assets.get(r, ""),
                    "shots": [], "segments": [],
                })
                e["shots"].append(shot_key)
                if seg:
                    e["segments"].append(seg)
            for sc in scenes:
                e = scene_index.setdefault(sc, {
                    "kind": "scene", "shots": [], "segments": [],
                })
                e["shots"].append(shot_key)
                if seg:
                    e["segments"].append(seg)

    # 已出成片的集列表，query 时用来推「成片需重剪」
    finals = []
    for u in units:
        if u["current"] is not None:
            film = u["current"]["film"]
            if film.get("status") != "rejected":
                finals.append(film["path"])
            continue
        if u["label"] == "single" and (main := short_master(root)) is not None:
            finals.append(main.relative_to(root).as_posix())
            continue
        # 未交付时仍列出需要重剪的候选片；交付后不再混入试看及旧版。
        fd = u["shots"] / "成片"
        if not fd.is_dir():
            fd = u["dir"] / "成片"
        if fd.is_dir():
            for f in sorted(fd.glob("*.mp4")):
                finals.append(str(f.relative_to(root)).replace(os.sep, "/"))

    data = {
        "built": now(),
        "assets": asset_index,
        "scenes": scene_index,
        "shots": shot_index,
        "finals": finals,
        "orphans": sorted(orphans), "warnings": warnings,
    }
    write_json(project_path(root, IMPACT_NAME), data)
    return data


def load_impact(root: Path):
    p = project_path(root, IMPACT_NAME)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except (ValueError, OSError, RecursionError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("shots", {}), dict):
        return None
    if not all(isinstance(v, dict) for v in data.get("shots", {}).values()):
        return None
    for key in ("assets", "scenes"):
        if not isinstance(data.get(key), dict):
            return None
        for entry in data[key].values():
            if not isinstance(entry, dict):
                return None
            for field in ("shots", "segments"):
                values = entry.get(field)
                if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
                    return None
    for field in ("finals", "warnings"):
        values = data.get(field, [])
        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            return None
    return data


def query(data, name: str):
    """按素材名或场景 state 查影响面。返回 None 表示未找到。"""
    key = name if name.startswith("@") else f"@{name}"
    hit = data["assets"].get(key)
    kind = "asset"
    if hit is None:
        hit = data["scenes"].get(name)
        kind = "scene"
    if hit is None:
        return None
    units = sorted({s.split("/")[0] for s in hit["shots"]})
    finals = [f for f in data.get("finals", [])
              if "single" in units or any(u in Path(f).parts[:-1] for u in units)]
    segments = {s: data["shots"][s].get("segment", "") for s in hit["shots"]
                if s in data.get("shots", {})}
    return {
        "name": name, "kind": kind, "source": hit.get("source", ""),
        "shots": hit["shots"], "segments": hit["segments"],
        "final_needs_recut": finals, "segment_by_shot": segments,
        "warnings": data.get("warnings", []),
    }


def format_query(res):
    kind_label = {"asset": "素材", "scene": "场景"}[res["kind"]]
    lines = [f"{kind_label} {res['name']} 影响面（依赖图）："]
    if res.get("source"):
        lines.append(f"  资产：{res['source']}")
    lines.append(f"  {len(res['shots'])} 镜、{len(res['segments'])} 个视频段要重出")
    lines.extend(f"  注意：{w}" for w in res.get("warnings", []))
    for s in res["shots"]:
        seg = res["segment_by_shot"].get(s, "")
        lines.append(f"    {s}" + (f" → {seg}" if seg else " → （尚无视频段）"))
    if res["final_needs_recut"]:
        lines.append("  成片需重剪：" + "、".join(res["final_needs_recut"]))
    else:
        lines.append("  成片需重剪：（尚无成片）")
    return "\n".join(lines)


def cmd_build(args):
    root = Path(args.root)
    if not root.is_dir():
        print(f"项目目录不存在：{root}")
        return 2
    try:
        data = build(root)
    except (ValueError, OSError) as exc:
        msg = f"未更新影响面索引：{exc}"
        print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False) if args.json else msg)
        return 1
    n_shots = len(data["shots"])
    n_assets = len(data["assets"])
    n_scenes = len(data["scenes"])
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    print(f"已建影响面索引：{project_path(root, IMPACT_NAME)}")
    print(f"  {n_shots} 镜 · {n_assets} 个素材被引用 · {n_scenes} 个场景被引用")
    for warning in data["warnings"]:
        print(f"  注意：{warning}")
    if data["orphans"]:
        print(f"  断链引用 {len(data['orphans'])} 个：" + "、".join(data["orphans"]))
        print("  （与 check_refs 同源判定，先补素材再重跑 build）")
    if n_shots == 0:
        print("  注意：未从分镜 JSON 抽出任何提示词——确认分镜文件有 shots 数组与 prompt 字段")
    return 0


def cmd_query(args):
    root = Path(args.root)
    try:
        data = load_impact(root)
    except (ValueError, OSError) as exc:
        msg = f"无法读取影响面索引：{exc}"
        print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False) if args.json else msg)
        return 2
    if data is None:
        print(f"影响面索引缺失或损坏：{project_path(root, IMPACT_NAME)}（先跑 build）")
        return 2
    name = args.asset or args.scene or ""
    if not name:
        print("需指定 --asset 或 --scene")
        return 2
    res = query(data, name)
    if res is None:
        msg = f"未找到引用：{name}（若刚改过分镜，先重跑 build）"
        print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False) if args.json else msg)
        return 1
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(format_query(res))
    return 0


def selftest():
    tmp = Path(tempfile.mkdtemp(prefix="ig_st_"))
    try:
        root = tmp / "项目"
        (root / "素材").mkdir(parents=True)
        (root / "素材" / "顾寒.png").write_bytes(b"stub")
        (root / "素材" / "奈奈.png").write_bytes(b"stub")
        ep = root / "第1集"
        (ep / "分镜" / "视频段").mkdir(parents=True)
        (ep / "成片").mkdir(parents=True)
        (ep / "成片" / "第1集.mp4").write_bytes(b"stub")

        shots = [
            {"shot_number": "组01", "prompt_text": "中景，@顾寒 与 @奈奈 对峙，S-01@day-crowd。"},
            {"shot_number": "组02", "prompt_text": "特写，@顾寒 抬眼。"},
            {"shot_number": "组03", "prompt_text": "空镜，S-01@day-crowd。"},
        ]
        (ep / "分镜" / "sb.json").write_text(
            json.dumps({"shots": shots}, ensure_ascii=False), encoding="utf-8")
        (ep / "分镜" / "视频段" / "段01.mp4").write_bytes(b"stub")
        (ep / "分镜" / "视频段" / "段02.mp4").write_bytes(b"stub")
        (ep / "分镜" / "_manifest.json").write_text(json.dumps({
            "shots": [{"shot": "组01", "file": "段01.mp4"},
                      {"shot": "组02", "file": "段02.mp4"}]
        }, ensure_ascii=False), encoding="utf-8")

        data = build(root)
        # 1 素材定位：精确 2 镜
        assert set(data["assets"]["@顾寒"]["shots"]) == {"第1集/组01", "第1集/组02"}, data["assets"]["@顾寒"]
        assert len(data["assets"]["@顾寒"]["segments"]) == 2
        res = query(data, "@顾寒")
        assert res["kind"] == "asset"
        assert set(res["shots"]) == {"第1集/组01", "第1集/组02"}
        assert res["final_needs_recut"] == ["第1集/成片/第1集.mp4"], res
        # 2 场景定位：走 scenes 分支，与素材分支同构
        res_sc = query(data, "S-01@day-crowd")
        assert res_sc["kind"] == "scene", res_sc
        assert set(res_sc["shots"]) == {"第1集/组01", "第1集/组03"}, res_sc
        assert "final_needs_recut" in res_sc
        # 3 断链入 orphans，不报错
        assert data["orphans"] == [], data["orphans"]
        # 同镜的动态提示词可单独引入新素材。默认 JSON 转义应与中文直写得到一致结果。
        (ep / "分镜" / "sb2.json").write_text(json.dumps({"shots": [
            {"shot_number": "组09", "prompt_text": "全景，空门框。", "video_prompt": "@刀疤 入画。"}]}),
            encoding="utf-8")
        data2 = build(root)
        assert data2["orphans"] == ["@刀疤"], data2["orphans"]
        # 4 派生文件过期检测：改分镜后 rebuilt 时间变化
        old_built = data2["built"]
        import time as _t
        _t.sleep(1.05)
        data3 = build(root)
        assert data3["built"] != old_built, "重建应刷新 built 时间戳"
        # 5 与 check_refs 同源：断链集合一致
        sys.path.insert(0, str(HERE))
        from check_refs import collect_refs, check as refs_check, collect_assets
        assets = collect_assets(root / "素材")
        refs, line_texts, _contents = collect_refs([root])
        ref_errors, _warns = refs_check(assets, refs, line_texts)
        # 两边都应看到 @刀疤 为断链
        assert any("刀疤" in e for e in ref_errors), ref_errors
        assert "@刀疤" in data3["orphans"]
        # 6 未找到时返回码 1
        assert query(data3, "@不存在") is None
        # 7 无分镜时 build 不崩
        empty = tmp / "空项目"
        (empty / "素材").mkdir(parents=True)
        d_empty = build(empty)
        assert d_empty["shots"] == {} and d_empty["assets"] == {}
        # 8 短视频按项目目录落索引，成片交付后不再把试看计为主片。
        short = tmp / "短片"
        for folder in ("02_项目", "03_脚本", "04_分镜/成片", "05_最终成片"):
            (short / folder).mkdir(parents=True)
        (short / "04_分镜/分镜.json").write_text(json.dumps({"shots": shots}), encoding="utf-8")
        (short / "04_分镜/成片/试看.mp4").touch()
        assert build(short)["finals"] == ["04_分镜/成片/试看.mp4"]
        assert (short / "02_项目" / IMPACT_NAME).is_file() and not (short / IMPACT_NAME).exists()
        (short / "05_最终成片/完整.mp4").write_bytes(b"stub")
        build(short)
        assert query(load_impact(short), "顾寒")["final_needs_recut"] == ["05_最终成片/完整.mp4"]
        (short / "05_最终成片").rename(short / "最终成片")
        assert build(short)["finals"] == ["最终成片/完整.mp4"]
        (short / "最终成片/副本.mp4").write_bytes(b"stub")
        try:
            build(short)
        except ValueError:
            assert load_impact(short)["finals"] == ["最终成片/完整.mp4"]
        else:
            raise AssertionError("多份成片不应覆盖上次索引")
        print("selftest PASS（8 项：素材定位/场景定位/断链入 orphans/重建刷新/"
              "与 check_refs 同源/未找到/空项目/短视频主片）")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    if "--selftest" in sys.argv[1:]:
        selftest()
        return
    ap = argparse.ArgumentParser(description="改稿影响面依赖图")
    sub = ap.add_subparsers(dest="cmd")
    p1 = sub.add_parser("build", help="重建影响面索引")
    p1.add_argument("root"); p1.add_argument("--json", action="store_true")
    p2 = sub.add_parser("query", help="查某素材或场景的影响面")
    p2.add_argument("root")
    p2.add_argument("--asset", default="", help="素材名，如 @顾寒 或 顾寒")
    p2.add_argument("--scene", default="", help="场景 state，如 S-01@day-crowd")
    p2.add_argument("--json", action="store_true")
    sub.add_parser("selftest", help="自检")
    args = ap.parse_args()
    if args.cmd == "selftest":
        sys.exit(selftest())
    if args.cmd == "build":
        sys.exit(cmd_build(args))
    elif args.cmd == "query":
        sys.exit(cmd_query(args))
    else:
        ap.print_help()
        sys.exit(2)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
