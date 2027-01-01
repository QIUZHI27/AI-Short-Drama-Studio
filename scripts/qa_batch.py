# -*- coding: utf-8 -*-
"""一键验收管道（2026-10-17 建）：分镜目录 → 接缝量化 + 同源核对 → 底账 Markdown。

复用同目录 check_seams.py 的多指标量化，并读取分镜目录的 _manifest.json（如存在）做同源
核对——把「混源批次」的判断从人工纪律变成数据核对（混源是接缝色差超标的结构性来源）。

用法：
  python qa_batch.py "<分镜目录>" [--pattern "*.mp4"] [--batch demo] [--out <底账.md>] [--json | --report-json]
  三种输出均核对同源与清单覆盖。核对失败退出 1，缺清单及接缝超阈仅提示复查。
  新版工程的默认底账归入对应分镜的 审核/，同日重跑保留前次记录。
自检：
  python qa_batch.py --selftest
"""
import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from itertools import count
from pathlib import Path

if __package__:
    from . import manifest
    from .state_io import shot_review_dir
else:
    import manifest
    from state_io import shot_review_dir

SEAMS_IMPORT_ERROR = ""
try:
    if __package__:
        from . import check_seams as cs
    else:
        import check_seams as cs
except ImportError as exc:
    cs = None
    SEAMS_IMPORT_ERROR = str(exc)


def collect(dirpath: Path, pattern: str):
    vids = sorted(p for p in dirpath.glob(pattern) if p.is_file())
    vids.sort(key=lambda p: (0 if "开场" in p.stem else 1, p.name))
    return vids


def manifest_check(d: Path, videos=None, *, findings=None):
    """核对参与量化的完整批次。返回 (文本块, 通过/失败/未建清单)。"""
    if findings is None:
        findings = []
    try:
        _, data = manifest.read_manifest(d)
    except (ValueError, OSError, RecursionError) as exc:
        if isinstance(exc, FileNotFoundError) and not (d / manifest.MANIFEST_NAME).is_symlink():
            msg = "缺少 _manifest.json，同源未核对。可用 python scripts/manifest.py init 建档。"
            findings.append({"level": "WARN", "rule": "manifest", "msg": msg})
            return msg, None
        msg = f"清单读取失败 {exc}"
        findings.append({"level": "FAIL", "rule": "manifest", "msg": msg})
        return f"- 同源判定：**未通过**，{msg}", False
    result = manifest.verify(d, data)
    findings.extend(result["findings"])
    if videos is None:
        videos = collect(d, "*.mp4")
    # 相对路径区分不同子目录的同名段，重复登记由 manifest.verify 统一处理。
    listed = {Path(s["file"]) for s in data["shots"]}
    selected = {v.relative_to(d) for v in videos}
    for label, paths in (
        ("参检视频未登记", selected - listed),
        ("清单视频未参检", listed - selected),
    ):
        if paths:
            findings.append({"level": "FAIL", "rule": "manifest",
                             "msg": label + "：" + "、".join(p.as_posix() for p in sorted(paths))})
    versions, scenes = result["versions"], result["scenes"]
    lines = ["- 版本分布：" + "；".join(f"{v}×{len(vs)}" for v, vs in versions.items())]
    lines.append("- 场景 state 分布：" + "；".join(f"{k}×{len(vs)}" for k, vs in scenes.items()))
    scene_known = any(k != "(未记)" for k in scenes)
    scene_mixed = len(scenes) > 1
    if not scene_known:
        lines.append("- 场景版本：未记录（建议 init/set 补 --scene-state，混场景版本才可机检）")
    elif scene_mixed:
        lines.append("- 场景版本：**不一致**——混用两版场景属混源，先统一 state 再复测")
    else:
        lines.append("- 场景版本：通过（全片同一 state）")
    lines.extend(f"- [{f['level']}] {f['msg']}" for f in findings)
    ready = result["ok"] and not any(f["level"] == "FAIL" for f in findings)
    lines.append(f"- 同源判定：{'通过（参检文件与清单一致、全部定稿）' if ready else '**未通过**，请按上方问题核对清单与参检文件。'}")
    return "\n".join(lines), ready


def _write_report(folder, target, today, text):
    if not target:
        base = folder.absolute()
        shots = base.parent if base.name in ("视频段", "成片") else base
        review = shot_review_dir(shots)
        if review:
            review.mkdir(exist_ok=True)
            for n in count(1):
                suffix = f"-{n}" if n > 1 else ""
                path = review / f"_qa底账_{base.name}_{today}{suffix}.md"
                try:
                    with path.open("x", encoding="utf-8", newline="\n") as f:
                        f.write(text)
                    return path
                except FileExistsError:
                    continue
    path = Path(target) if target else folder / f"_qa底账_{today}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def run(args):
    d = Path(args.dir)
    report_json = getattr(args, "report_json", False)
    if not d.is_dir():
        print(f"目录不存在：{d}", file=sys.stderr)
        return 2
    vids = collect(d, args.pattern)
    if len(vids) < 2:
        print(f"目录中匹配到 {len(vids)} 个视频（至少 2 个）", file=sys.stderr)
        return 2
    if cs is None:
        print(f"接缝检测依赖未就绪，请检查 numpy 和 Pillow。{SEAMS_IMPORT_ERROR}", file=sys.stderr)
        return 2
    if not args.json and not report_json:
        print(f"对象：{d}（{len(vids)} 段，{len(vids) - 1} 缝）")

    pairs = [(vids[i - 1].stem, vids[i - 1], vids[i].stem, vids[i]) for i in range(1, len(vids))]
    try:
        with tempfile.TemporaryDirectory(prefix="qa_") as td:
            rows = cs.check_pairs(pairs, Path(td), 0.12, 0.12, True)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"接缝检测未完成，请检查视频与 ffmpeg、ffprobe。{exc}", file=sys.stderr)
        return 4

    findings = []
    mtext, mready = manifest_check(d, vids, findings=findings)
    code = 1 if mready is False else 0

    if args.json:
        # 保持历史 stdout 数组接口，同源诊断单独输出。
        for f in findings:
            print(f"[{f['level']}] {f['msg']}", file=sys.stderr)
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return code

    # 超阈统计
    over = []
    for r in rows:
        flags = []
        if r["dlum"] > cs.TH_DLUM:
            flags.append(f"Δ亮度 {r['dlum']:.3f}")
        if r["dhue"] > cs.TH_DHUE:
            flags.append(f"Δ色相 {r['dhue']:.3f}")
        if r["dsat"] > cs.TH_DSAT:
            flags.append(f"Δ饱和 {r['dsat']:.3f}")
        if r.get("flow") is not None and r["flow"] > cs.TH_FLOW:
            flags.append(f"运动 {r['flow']:.3f}")
        if flags:
            over.append((r, flags))
            findings.append({"level": "WARN", "rule": "seam", "seam": r["seam"],
                             "msg": f"缝 {r['seam']} 超阈，请目检。" + "、".join(flags)})
        transition = (r.get("transition") or {}).get("type")
        if transition in ("gradual", "suspect"):
            findings.append({"level": "WARN", "rule": "transition", "seam": r["seam"],
                             "msg": f"缝 {r['seam']} 转场判定为 {transition}，请核对设计。"})
    if report_json:
        fail = sum(f["level"] == "FAIL" for f in findings)
        for f in findings:
            is_manifest = f["rule"] == "manifest"
            f.setdefault("file", manifest.MANIFEST_NAME if is_manifest else "")
            f.setdefault("line", 0)
            f.setdefault("fix", "核对清单、参检范围和提示词来源。" if is_manifest else "目检缝两侧并核对转场设计。")
        report = {"ok": code == 0, "manifest_ok": mready, "seams": rows,
                  "findings": findings,
                  "summary": {"total": len(findings), "fail": fail, "warn": len(findings) - fail}}
        print(json.dumps(report, ensure_ascii=False, indent=1))
        return code

    table = cs.fmt_table(rows, True)
    worst = sorted(rows, key=lambda r: -r["score"])[:3]

    today = datetime.now().strftime("%Y%m%d")
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    batch = args.batch or "（未标批次）"

    md = []
    md.append(f"# 接缝量化验收底账 · {batch}（{ts}）")
    md.append("")
    md.append("> 工具：`scripts/qa_batch.py`（内置 check_seams 六指标：SSIM／Δ亮度／Δ色相／Δ饱和／运动持续性）")
    md.append(f"> 对象：`{d}`（{len(vids)} 段，{len(vids) - 1} 缝）")
    md.append(f"> 跑法：`python scripts/qa_batch.py \"{d}\" --batch {batch}`")
    md.append("")
    md.append("## 一、全批数据")
    md.append("")
    md.append("```")
    md.append(table)
    md.append("```")
    md.append("")
    md.append("## 二、同源核对（manifest）")
    md.append("")
    md.append(mtext)
    md.append("")
    md.append("## 三、关注项")
    md.append("")
    if over:
        md.append(f"超阈缝 {len(over)} 处：")
        for r, flags in over:
            md.append(f"- 缝 {r['seam']}（{r['from']} → {r['to']}）：{'；'.join(flags)}，综合偏差 {r['score']:.3f}")
    else:
        md.append("无超阈缝。")
    md.append("")
    md.append("综合偏差 Top3：" + "；".join(
        f"缝{r['seam']}（{r['from']}→{r['to']}，{r['score']:.3f}）" for r in worst))
    md.append("")
    md.append("## 四、阈值与判读")
    md.append("")
    md.append(f"- 阈值：Δ亮度 >{cs.TH_DLUM}、Δ色相 >{cs.TH_DHUE}、Δ饱和 >{cs.TH_DSAT}、运动 >{cs.TH_FLOW}；"
              "SSIM 对换人缝天然偏低、不作判据（2026-10-15 校准）。")
    md.append("- 超阈处置：先核同源（上节）→ 再目检两侧缝帧 → 重做较弱一侧后复测。")
    md.append("")

    try:
        out = _write_report(d, args.out, today, "\n".join(md))
    except (OSError, ValueError) as exc:
        print(f"底账未能保存，请检查 --out。{exc}", file=sys.stderr)
        return 2
    print(table)
    print(f"\n底账已写出：{out}")
    if mready is not True:
        print(mtext)
    return code


def selftest():
    """合成三段短视频（纯色渐变）跑通全流程；无 ffmpeg 时跳过。"""
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        print("selftest SKIP（未检测到 ffmpeg/ffprobe，安装后重跑）")
        return
    tmp = Path(tempfile.mkdtemp(prefix="qa_st_"))
    try:
        d = tmp / "clips"
        d.mkdir()
        for i, (r, g, b) in enumerate([(200, 180, 170), (190, 175, 168), (60, 40, 35)], 1):
            name = "LOOK  0 · 开场.mp4" if i == 1 else f"LOOK 0{i} · 测{i}.mp4"
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
                            "-i", f"color=c=#{r:02x}{g:02x}{b:02x}:size=180x320:rate=60:duration=1.2",
                            "-c:v", "libx264", "-crf", "23", "-preset", "ultrafast", str(d / name)],
                           capture_output=True, check=True)
        out = tmp / "底账.md"
        # 建一份混场景版本清单，验证底账能抓出「场景 state 不一致」
        mf = d / "_manifest.json"
        mf.write_text(json.dumps({
            "batch": "selftest", "script_version": "v1", "scene_state": "",
            "shots": [{"order": i, "shot": p.stem, "file": p.name,
                       "script_version": "v1", "status": "定稿",
                       "scene_state": "S-01@day-crowd" if i == 1 else "S-01@night-empty"}
                      for i, p in enumerate(collect(d, "*.mp4"), 1)]
        }, ensure_ascii=False), encoding="utf-8")
        rc = run(argparse.Namespace(dir=str(d), pattern="*.mp4", batch="selftest",
                                    out=str(out), json=False))
        assert rc == 1 and out.exists(), "混源应退出 1 并保留底账"
        text = out.read_text(encoding="utf-8")
        assert "接缝量化验收底账" in text and "1 |" in text, "底账内容异常"
        # 缝 2（浅色→深色）应显著超阈
        assert "Δ亮度" in text, "缺指标列"
        assert "场景版本：**不一致**" in text, "底账未标出场景 state 不一致"
        # 重用同一批测试数据，验证 QA 与 manifest 对内容混源的判断一致。
        data = json.loads(mf.read_text(encoding="utf-8"))
        for i, shot in enumerate(data["shots"]):
            shot.update(scene_state="S-01@day", prompt_sha256=str(i) * 12)
        mf.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        report, ready = manifest_check(d)
        assert not ready and "提示词内容不一致" in report
        print("selftest PASS（2 缝底账生成，含场景 state 和提示词混源告警）")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description="一键验收：接缝量化 + 同源核对 + 底账")
    ap.add_argument("dir", nargs="?")
    ap.add_argument("--pattern", default="*.mp4")
    ap.add_argument("--batch", default="")
    ap.add_argument("--out", default=None, help="底账路径，标准工程默认写入分镜的 审核/，独立目录就地写入")
    formats = ap.add_mutually_exclusive_group()
    formats.add_argument("--json", action="store_true", help="输出接缝数组，同源诊断写入 stderr")
    formats.add_argument("--report-json", action="store_true", help="输出接缝、清单判定和复查项")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    if args.selftest:
        selftest()
        sys.exit(0)
    if not args.dir:
        ap.print_help()
        sys.exit(2)
    sys.exit(run(args))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    main()
