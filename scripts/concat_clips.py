# -*- coding: utf-8 -*-
"""分镜段拼接成片（后期台机械活）。

trim_clips.py 把每段裁到整拍之后，段与段的顺序拼接此前只有文档里的手敲命令。
本脚本接管三件事：

  ① 参数一致性核对（视频编码/分辨率/帧率/像素格式，可选音轨）——混参数直接
     `-c copy` 拼接会失败或花屏，这是手工拼接最常见的翻车点；
  ② 顺序拼接：参数一致走流复制（零损失、秒出）；
  ③ 切点列表导出：输出累积切点秒数，供 `check_seams.py --video --cuts` 与
     `qa_batch.py` 模式 B 复核接缝。

默认干跑只列计划；`--apply` 才拼接。参数不一致时默认拒绝，需
`--reencode-mismatch` 显式同意把异参数段重编码到基准段参数（有损、较慢）。
音轨默认丢弃（成片声音走后期配音轨），需保留加 `--keep-audio`。

用法：
  python scripts/concat_clips.py 第1集/分镜/视频段
  python scripts/concat_clips.py 第1集/分镜/视频段 --apply
  python scripts/concat_clips.py 第1集/分镜/视频段 --apply --reencode-mismatch
  python scripts/concat_clips.py 第1集/分镜/视频段 --out 第1集/成片/第1集.mp4 --cuts-out 切点.txt
  python scripts/concat_clips.py --selftest
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

if __package__:
    from . import versions, state_io
else:
    import versions
    import state_io


def parse_rate(s):
    """'30000/1001' → 29.97；保留两位，避免 29.97 与 29.970001 误判。"""
    try:
        n, _, d = (s or "").partition("/")
        return round(float(n) / float(d or 1), 2)
    except (ValueError, ZeroDivisionError):
        return 0.0


def probe(p: Path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format",
                        "-of", "json", str(p)], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if r.returncode != 0:
        return None
    try:
        data = json.loads(r.stdout)
    except json.JSONDecodeError:
        return None
    streams = data.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    if not v:
        return None
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    try:
        dur = float(data.get("format", {}).get("duration") or v.get("duration") or 0.0)
    except (TypeError, ValueError):
        dur = 0.0
    return {"codec": v.get("codec_name", ""), "w": int(v.get("width") or 0),
            "h": int(v.get("height") or 0), "fps": parse_rate(v.get("r_frame_rate", "")),
            "pix": v.get("pix_fmt", ""), "acodec": (a or {}).get("codec_name", ""),
            "dur": dur}


def natural_key(p: Path):
    """段NN 自然排序（段2 在段10 前）；「开场」永远排第一（与 qa_batch 一致）。"""
    parts = re.split(r"(\d+)", p.name)
    return (0 if "开场" in p.stem else 1,
            [(0, int(t)) if t.isdigit() else (1, t.lower()) for t in parts])


def collect(d: Path, pattern: str):
    return sorted((p for p in d.glob(pattern) if p.is_file()), key=natural_key)


FIELDS = (("codec", "编码"), ("w", "宽"), ("h", "高"), ("fps", "帧率"), ("pix", "像素格式"))


def diffs(base, cur, keep_audio):
    out = [(label, base[k], cur[k]) for k, label in FIELDS if base[k] != cur[k]]
    if keep_audio and base["acodec"] != cur["acodec"]:
        out.append(("音轨", base["acodec"] or "无", cur["acodec"] or "无"))
    return out


def reencode(src: Path, out: Path, base, keep_audio: bool):
    vf = (f"scale={base['w']}:{base['h']}:force_original_aspect_ratio=decrease,"
          f"pad={base['w']}:{base['h']}:(ow-iw)/2:(oh-ih)/2,fps={base['fps']:g}")
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vf", vf,
           "-c:v", "libx264", "-crf", "18", "-preset", "fast", "-pix_fmt", "yuv420p"]
    if keep_audio and base["acodec"]:
        cmd += ["-c:a", "aac", "-ar", "44100", "-ac", "2"]
    else:
        cmd += ["-an"]
    cmd.append(str(out))
    r = subprocess.run(cmd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return (r.returncode == 0), r.stderr.strip()[-300:]


def concat(files, out: Path, keep_audio: bool):
    tmp = Path(tempfile.mkdtemp(prefix="concat_"))
    try:
        lst = tmp / "list.txt"
        lines = []
        for f in files:
            p = str(Path(f).resolve()).replace("\\", "/").replace("'", "'\\''")
            lines.append(f"file '{p}'")
        lst.write_text("\n".join(lines) + "\n", encoding="utf-8")
        cmd = ["ffmpeg", "-n", "-v", "error", "-f", "concat", "-safe", "0",
               "-i", str(lst), "-c", "copy"]
        if not keep_audio:
            cmd.append("-an")
        cmd.append(str(out))
        r = subprocess.run(cmd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
        return (r.returncode == 0), r.stderr.strip()[-400:]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def default_out(d: Path):
    """工位结构推断：…/集目录/{分镜/视频段|视频段} → …/集目录/成片/集名_成片_vNNN.mp4。

    两代布局的集目录不同名（v2 是 第X集/分镜/视频段，v3 是 05_shots/第X集/视频段），
    故按集目录名是否形如 第N集 判断，不写死父目录名。
    也认 trim_clips.py 的输出目录（视频段/裁切_5s），因为常见顺序是先裁整拍再
    对裁切目录拼接——不回溯的话成片会落在裁切子目录里，偏离工位结构。

    短视频形态（2026-12-06 补）：没有 第N集 子目录，视频段的父目录就是 07_分镜/。
    此时成片落同级的 成片/，命名用 本片_成片_vNNN.mp4——此前会退回 d/成片.mp4，
    落到 07_分镜/视频段/ 里面，与「成片只在 成片/」的约定冲突。

    成片不覆盖：已存在 _v001/_v002 时自动取下一号，与「段版本不覆盖」一致。
    """
    vs = d.parent if d.name == "裁切_5s" else d
    if vs.name == "视频段":
        ep = vs.parent
        if state_io.shot_project(ep):
            data = versions.read(ep)
            version = (data or {}).get("version", 0) + 1
            return ep / "成片" / f"当前送审版_v{version:03d}.mp4"
        if ep.name == "分镜":
            ep = ep.parent
        if re.match(r"^第\d+集$", ep.name):
            final_dir = ep / "成片"
            return final_dir / f"{ep.name}_成片_{next_ver(final_dir, ep.name)}.mp4"
        # 短视频形态：07_分镜/视频段 → 07_分镜/成片/本片_成片_vNNN.mp4
        if re.match(r"^\d{2}_分镜$", ep.name) or ep.name == "分镜":
            final_dir = ep / "成片"
            return final_dir / f"本片_成片_{next_ver(final_dir, '本片')}.mp4"
    return d / "成片.mp4"


def next_ver(final_dir: Path, stem: str):
    """成片目录里 集名_成片_vNNN.mp4 的最大号 +1；无历史则 v001。"""
    pat = re.compile(rf"^{re.escape(stem)}_成片_v(\d{{3}})\.mp4$")
    mx = 0
    if final_dir.is_dir():
        for p in final_dir.iterdir():
            m = pat.match(p.name)
            if m:
                mx = max(mx, int(m.group(1)))
    return f"v{mx + 1:03d}"


def ledger_counts(d: Path):
    """返回 (账本声明段数, 已 adopted 段数)；无账本返回 (0, 0)。"""
    vs = d.parent if d.name == "裁切_5s" else d
    ep = vs.parent
    for cand in (ep / "_ledger.json", ep.parent / "_ledger.json", d / "_ledger.json"):
        if not cand.is_file():
            continue
        try:
            data = json.loads(cand.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError, UnicodeDecodeError):
            return 0, 0
        if data.get("kind") != "episode_ledger":
            return 0, 0
        total = adopted = 0
        for ep_obj in data.get("episodes") or []:
            for sh in ep_obj.get("shots") or []:
                total += 1
                if sh.get("adopted"):
                    adopted += 1
        return total, adopted
    return 0, 0


def ledger_gate(d: Path):
    """读同集账本，返回 (可拼接文件名集合 or None, 错误说明 or None)。

    adopted 层（2026-12-06）：`current` 是「最新生成」，`adopted` 是「审核通过
    并选定采用」。拼接只认 adopted——否则打回的段也会被拼进去。
    无账本时返回 (None, None)，走原有按目录扫文件的旧路径（向后兼容）。
    """
    vs = d.parent if d.name == "裁切_5s" else d
    ep = vs.parent
    cands = [ep / "_ledger.json", ep.parent / "_ledger.json", d / "_ledger.json"]
    ledger = next((p for p in cands if p.is_file()), None)
    if ledger is None:
        return None, None
    try:
        data = json.loads(ledger.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError, UnicodeDecodeError) as e:
        return None, f"账本无法解析：{e}"
    if data.get("kind") != "episode_ledger":
        return None, None

    adopted, blocked = set(), []
    for ep_obj in data.get("episodes") or []:
        for sh in ep_obj.get("shots") or []:
            n = sh.get("shot_number")
            ad = sh.get("adopted")
            gate = sh.get("gate") if isinstance(sh.get("gate"), dict) else {}
            dec = gate.get("decision")
            if ad and isinstance(ad, dict) and ad.get("path"):
                adopted.add(Path(ad["path"]).name)
            elif dec == "approved":
                blocked.append(f"段{n} 标 approved 但无 adopted")
            else:
                blocked.append(f"段{n} gate={dec or '未填'}")
    return adopted, ("；".join(blocked) if blocked else None)


def selected_files(d, pattern, selected=()):
    """在探测媒体之前核对送审依据。换版时按明确指定的生成回执预拼。"""
    folder = d.parent
    managed = d.name == "视频段" and state_io.shot_project(folder)
    if d.name == "裁切_5s" and versions.exists(d.parent.parent):
        raise ValueError("裁切结果须单独登记为新片段，不能替代已审片段")
    if managed:
        root, folder = managed
        if state_io.commerce_project(root):
            raise ValueError("带货请使用实际时间段和专用剪辑单合成")
        if selected:
            return versions.assembly_inputs(folder, selected)
        if versions.exists(folder):
            info = versions.inspect(folder)
            if not info["segments"] or any(g for g in info["gaps"] if not g.startswith("整片 · ")):
                raise ValueError("当前片段不可用，换版请用 --select 明确指定本次各段")
            return info["segments"]
    if selected:
        raise ValueError("--select 只适用于已建档项目的 视频段 目录")
    files = collect(d, pattern)
    if not any((p / "_ledger.json").is_file() for p in (d, folder, folder.parent)):
        numbers = [int(m[1]) for p in files if (m := re.fullmatch(r"段(\d+)(?:_v\d+)?", p.stem))]
        if len(numbers) != len(set(numbers)):
            raise ValueError("同一镜头有多个版本，请明确选择后再拼接")
    return files


def run(args):
    d = Path(args.dir)
    if not d.is_dir():
        print(f"目录不存在：{d}")
        return 2
    try:
        files = selected_files(d, args.pattern, getattr(args, "select", ()))
    except (OSError, ValueError) as exc:
        print(f"拒绝拼接：{exc}")
        return 3
    if not files:
        print(f"目录内无匹配文件：{d} / {args.pattern}")
        return 2

    infos = []
    for f in files:
        info = probe(f)
        if info is None:
            print(f"!! 无法读取视频流：{f.name}（跳过前请先确认文件完好）")
            return 2
        infos.append(info)

    base = infos[0]
    out = Path(args.out) if args.out else default_out(d)

    # adopted 门禁（2026-12-06）：有账本时只拼已采用的段；不满足则拒绝
    if out.exists() or out.is_symlink():
        print("成片目标已存在，请指定未占用的新版本")
        return 3
    adopted_names, gate_err = ((None, None) if versions.exists(d.parent) or getattr(args, "select", ())
                               else ledger_gate(d))
    if gate_err and adopted_names is None:
        print(gate_err)
        return 3
    if adopted_names is not None:
        picked = [f for f in files if f.name in adopted_names]
        missing = [f.name for f in files if f.name not in adopted_names]
        # 缺口检测：账本声明了几段、实际采用几段
        total_declared, adopted_count = ledger_counts(d)
        print(f"账本门禁：已采用 {len(picked)} 段"
              + (f"，跳过 {len(missing)} 段（{('、'.join(missing[:5]))}"
                 + ("…" if len(missing) > 5 else "") + "）" if missing else ""))
        if gate_err:
            print(f"!! 未采用原因：{gate_err}")
        if not picked:
            print("\n拒绝拼接：账本里没有任何已采用（adopted）的段。")
            print("  先审核并登记 adopted，或用 --ignore-ledger 强制按目录拼接。")
            if not getattr(args, "ignore_ledger", False):
                return 3
        # 部分采用：默认拒绝产半成品（2026-12-06）。缺段成片会被误当完整交付。
        if (total_declared and len(picked) < total_declared
                and not getattr(args, "allow_partial", False)
                and not getattr(args, "ignore_ledger", False)):
            print(f"\n拒绝拼接：账本声明 {total_declared} 段，仅 {len(picked)} 段已采用。")
            print("  缺段成片会被当成完整交付，这是半成品风险。三种处置：")
            print("  ① 先把剩余段审核通过并登记 adopted（首选）；")
            print("  ② 确认就要这一段样片 → 加 --allow-partial（产物名带 _partial 后缀）；")
            print("  ③ 只想看参数是否一致 → 不加 --apply（干跑不发文件）。")
            return 3
        files = picked
        # 允许部分：产物名带 _partial，避免被误当完整交付
        if getattr(args, "allow_partial", False) and total_declared and len(picked) < total_declared:
            if not args.out:
                out = out.with_name(out.stem + "_partial" + out.suffix)
            print(f"⚠ 部分拼接：{len(picked)}/{total_declared} 段，产物标记 _partial")
        infos = [probe(f) for f in files]
        if any(i is None for i in infos):
            print("!! 采用的段里有无法读取的视频，先确认文件完好")
            return 2
        base = infos[0]

    print(f"目录: {d}（{len(files)} 段）")
    print(f"基准: {files[0].name}  {base['codec']} {base['w']}x{base['h']}@"
          f"{base['fps']:g} pix={base['pix']} 音轨={base['acodec'] or '无'}")
    print(f"{'文件':<26}{'时长':>8}{'累积切点':>10}  说明")

    acc = 0.0
    bad = []
    for f, info in zip(files, infos):
        note = ""
        diff = diffs(base, info, args.keep_audio)
        if diff:
            note = "参数不一致：" + "、".join(f"{lb}={cv}(基准{bv})" for lb, bv, cv in diff)
            bad.append((f, diff))
        print(f"{f.name:<26}{info['dur']:>8.3f}{acc if acc else 0:>10.3f}  {note}")
        acc += info["dur"]

    total = acc
    print(f"\n参数一致性: {'通过（全部同源）' if not bad else f'{len(bad)} 段不一致'}")
    durs = [i["dur"] for i in infos]
    if max(durs) - min(durs) > 0.05:
        print(f"时长提示：各段 {min(durs):.3f}–{max(durs):.3f}s 不等——若本应等长，"
              f"先跑 trim_clips.py 裁整拍，否则切点会逐段漂移")
    print(f"音频: {'保留' if args.keep_audio else '丢弃（成片声音走后期配音轨；保留加 --keep-audio）'}")
    print(f"计划: 拼接 {len(files)} 段 → {out}  总时长约 {total:.3f}s")

    if not args.apply:
        print("\n干跑：加 --apply 执行拼接（源文件不动）")
        return 0

    work = list(files)
    if bad:
        if not args.reencode_mismatch:
            print(f"\n拒绝拼接：{len(bad)} 段参数与基准不一致，-c copy 会失败或花屏。")
            print("处置：①先统一生成参数重出该段（首选）；②或加 --reencode-mismatch "
                  "把异参数段重编码到基准参数（有损、较慢）。")
            return 3
        tmpdir = Path(tempfile.mkdtemp(prefix="concat_fix_"))
        try:
            print(f"\n重编码 {len(bad)} 段到基准参数…")
            fixed = dict(zip(files, work))
            for f, _ in bad:
                dst = tmpdir / f.name
                ok, err = reencode(f, dst, base, args.keep_audio)
                if not ok:
                    print(f"!! {f.name} 重编码失败：{err}")
                    return 4
                fixed[f] = dst
                print(f"   ✓ {f.name} → {base['w']}x{base['h']}@{base['fps']:g}")
            work = [fixed[f] for f in files]
            out.parent.mkdir(parents=True, exist_ok=True)
            ok, err = concat(work, out, args.keep_audio)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
    else:
        out.parent.mkdir(parents=True, exist_ok=True)
        ok, err = concat(work, out, args.keep_audio)

    if not ok:
        print(f"!! 拼接失败：{err}")
        return 4

    real = probe(out)
    if real is None:
        print(f"!! 成片不可读：{out}")
        return 4
    drift = real["dur"] - total
    flag = "✓" if abs(drift) <= 0.1 * max(1, len(files)) else "!!"
    print(f"{flag} 成片：{out}  {real['w']}x{real['h']}@{real['fps']:g}  "
          f"{real['dur']:.3f}s（计划 {total:.3f}s，偏差 {drift:+.3f}s）")

    if args.cuts_out:
        cuts = []
        acc = 0.0
        for info in infos[:-1]:
            acc += info["dur"]
            cuts.append(acc)
        cp = Path(args.cuts_out)
        cp.parent.mkdir(parents=True, exist_ok=True)
        cp.write_text(",".join(f"{c:.3f}" for c in cuts), encoding="utf-8")
        print(f"切点列表：{cp}（{len(cuts)} 个）——复核接缝用 "
              f"check_seams.py --video \"{out}\" --cuts \"{','.join(f'{c:.3f}' for c in cuts)}\"")
    return 0


def selftest():
    """合成段验证自然排序、切点导出与异参数重编码；无 ffmpeg 时跳过。"""
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        print("selftest SKIP（未检测到 ffmpeg/ffprobe，安装后重跑）")
        return
    tmp = Path(tempfile.mkdtemp(prefix="concat_st_"))
    try:
        def make(path: Path, sec: float, size: str):
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
                            "-i", f"testsrc=duration={sec}:size={size}:rate=60",
                            "-c:v", "libx264", "-crf", "23", "-preset", "ultrafast",
                            str(path)], capture_output=True, check=True)

        # ① 自然排序 + 流复制拼接 + 切点导出
        d = tmp / "clips"
        d.mkdir()
        for name, sec in [("段01.mp4", 0.4), ("段02.mp4", 0.6), ("段10.mp4", 0.8)]:
            make(d / name, sec, "180x320")
        assert [f.name for f in collect(d, "*.mp4")] == ["段01.mp4", "段02.mp4", "段10.mp4"], \
            "自然排序错误（字典序会把段10 排到段02 前）"

        out = tmp / "out" / "成片.mp4"
        cuts_out = tmp / "cuts.txt"
        rc = run(argparse.Namespace(dir=str(d), pattern="*.mp4", out=str(out), apply=True,
                                    reencode_mismatch=False, keep_audio=False,
                                    cuts_out=str(cuts_out)))
        assert rc == 0 and out.exists(), f"拼接未产出 rc={rc}"
        info = probe(out)
        assert 1.7 <= info["dur"] <= 1.95, f"总时长异常 {info['dur']}"
        assert info["w"] == 180 and info["h"] == 320, "成片分辨率异常"
        cuts = [float(x) for x in cuts_out.read_text(encoding="utf-8").split(",")]
        assert len(cuts) == 2, f"切点数异常 {cuts}"
        assert abs(cuts[0] - 0.4) < 0.12 and abs(cuts[1] - 1.0) < 0.15, f"切点异常 {cuts}"

        # ② 异参数：默认拒绝，--reencode-mismatch 后统一到基准
        d2 = tmp / "mixed"
        d2.mkdir()
        make(d2 / "段01.mp4", 0.4, "180x320")
        make(d2 / "段02.mp4", 0.4, "320x180")
        rc = run(argparse.Namespace(dir=str(d2), pattern="*.mp4", out=str(tmp / "m1.mp4"),
                                    apply=True, reencode_mismatch=False, keep_audio=False,
                                    cuts_out=None))
        assert rc == 3, f"异参数未拒绝 rc={rc}"
        out2 = tmp / "m2.mp4"
        rc = run(argparse.Namespace(dir=str(d2), pattern="*.mp4", out=str(out2), apply=True,
                                    reencode_mismatch=True, keep_audio=False, cuts_out=None))
        assert rc == 0 and out2.exists(), f"重编码拼接失败 rc={rc}"
        info2 = probe(out2)
        assert info2["w"] == 180 and info2["h"] == 320, f"重编码未统一到基准 {info2['w']}x{info2['h']}"

        # ③ 输出路径推断：裁切子目录要回溯到工位结构（先裁整拍再拼的常见顺序）
        ep = tmp / "第1集"
        cut = ep / "分镜" / "视频段" / "裁切_5s"
        assert default_out(cut) == ep / "成片" / "第1集_成片_v001.mp4", f"裁切目录推断错 {default_out(cut)}"
        assert default_out(ep / "分镜" / "视频段") == ep / "成片" / "第1集_成片_v001.mp4", "视频段推断错"
        # 成片不覆盖：已有 v001 时应取 v002
        final_dir = ep / "成片"
        final_dir.mkdir(parents=True, exist_ok=True)
        (final_dir / "第1集_成片_v001.mp4").write_bytes(b"x")
        assert default_out(ep / "分镜" / "视频段").name == "第1集_成片_v002.mp4", \
            f"成片版本未递增：{default_out(ep / '分镜' / '视频段').name}"
        # adopted 门禁：无 adopted 时 ledger_gate 报出未采用
        led = ep / "_ledger.json"
        led.write_text(json.dumps({
            "schema": 1, "kind": "episode_ledger",
            "episodes": [{"episode": 1, "shots": [
                {"shot_number": "1", "adopted": None,
                 "gate": {"decision": "pending"}},
                {"shot_number": "2", "adopted": {"path": "视频段/段02_v001.mp4"},
                 "gate": {"decision": "approved"}},
            ]}]}, ensure_ascii=False), encoding="utf-8")
        names, err = ledger_gate(ep / "分镜" / "视频段")
        assert names == {"段02_v001.mp4"}, f"adopted 集合错：{names}"
        assert err and "段1" in err, f"应报段1未采用：{err}"

        # ④ 短视频形态（2026-12-06 实测补）：无 第N集 子目录时成片应落 07_分镜/成片/
        short = tmp / "短项目" / "07_分镜"
        (short / "视频段").mkdir(parents=True)
        (short / "成片").mkdir(parents=True)
        got = default_out(short / "视频段")
        assert got == short / "成片" / "本片_成片_v001.mp4", \
            f"短视频形态成片路径错，落到了 {got}"
        # 且不能落进 视频段/ 内部
        assert got.parent.name == "成片", f"成片不应落在 {got.parent.name}/ 下"

        # ⑤ ledger_counts：声明总数 vs 已采用数（部分拼接拒绝的依据）
        total, adopted_n = ledger_counts(ep / "分镜" / "视频段")
        assert (total, adopted_n) == (2, 1), f"计数错：{total}/{adopted_n}"
        # 无账本目录应返回 0/0
        assert ledger_counts(tmp / "随手目录") == (0, 0), "无账本应为 0/0"

        assert default_out(tmp / "随手目录") == tmp / "随手目录" / "成片.mp4", "非工位目录应落本地"

        print("selftest PASS（自然排序 + 切点导出 + 异参数拒绝与重编码统一 + "
              "输出路径推断 + 短视频形态 + 账本计数）")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description="分镜段拼接成片（默认干跑）")
    ap.add_argument("dir", nargs="?")
    ap.add_argument("--pattern", default="*.mp4")
    ap.add_argument("--select", action="append", help="按最新回执选择片段文件名，可重复，每镜一份")
    ap.add_argument("--out", default=None)
    ap.add_argument("--cuts-out", default=None, help="导出累积切点（逗号分隔秒）")
    ap.add_argument("--keep-audio", action="store_true", help="保留音轨（默认丢弃）")
    ap.add_argument("--reencode-mismatch", action="store_true",
                    help="允许把异参数段重编码到基准参数（有损、较慢）")
    ap.add_argument("--apply", action="store_true", help="执行拼接（默认只干跑）")
    ap.add_argument("--ignore-ledger", action="store_true",
                    help="忽略账本 adopted 门禁，按目录全部拼接（调试用，正式交付别开）")
    ap.add_argument("--allow-partial", action="store_true",
                    help="允许部分采用就出片（产物名带 _partial，防止误当完整版）")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    if args.selftest:
        selftest()
        return
    if not args.dir:
        ap.print_help()
        sys.exit(2)
    sys.exit(run(args))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
