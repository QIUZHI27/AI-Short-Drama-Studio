"""按模型把作者提供的镜头意图编排为 generation_trace 输入。只在指定 --output 时新建文件。"""
import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from collections import Counter
from fractions import Fraction
from pathlib import Path

if __package__:
    from . import continuity, continuity_source, generation_trace, model_profiles
else:
    import continuity
    import continuity_source
    import generation_trace
    import model_profiles


class CompileError(ValueError):
    """可直接展示的诊断，消息不包含稿件、输入路径或其他私有值。"""

    def __init__(self, msg, *, rule="PC01", findings=None):
        super().__init__(msg)
        self.findings = findings or [{"level": "FAIL", "rule": rule, "msg": msg}]


def _require(valid, message):
    if not valid:
        raise CompileError(message)


def _digest(obj):
    return hashlib.sha256(generation_trace._canonical(obj)).hexdigest()


def compiler_sha256():
    return hashlib.sha256(Path(__file__).read_text(encoding="utf-8").encode("utf-8")).hexdigest()


def _read(root, path):
    file = generation_trace._file(root, path)
    continuity_source._regular(file)
    return generation_trace._json(file)


def _prose(value, key, language=None):
    generation_trace.check_text(value)
    _require(value.strip() and value.strip() == value and not re.search(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", value),
             f"{key} 须为非空单行原文，首尾不留空格")
    _require(not re.search(r"@(?:图片|音频|视频|image|audio|video)\s*\d", value, re.IGNORECASE),
             f"{key} 不手写媒体编号，请在目标 references 依次列出 path、role 和 purpose")
    # 只防明显错稿，不推断作者的表达、专名或对白应该如何翻译。
    han = re.search(r"[\u3400-\u9fff]", value)
    if language == "zh":
        _require(han, f"{key} 缺少中文叙述，请填写对应的中文稿")
    elif language == "en":
        _require(not han and re.search("[A-Za-z]", value), f"{key} 需要作者提供英文叙述，原文对白单列 dialogue")
    return value


def _validate_intent(doc, trace):
    generation_trace._schema(doc, {"version", "language", "subject", "scene", "camera", "beats"},
                             {"light", "sound", "continuity"})
    _require(type(doc["version"]) is int and doc["version"] == 1, "镜头意图仅支持 version=1")
    lang = doc["language"]
    _require(lang in ("zh", "en"), "language 须明确填 zh 或 en，不进行自动翻译")
    for key in ("subject", "scene", "camera", "light", "sound"):
        if key in doc:
            _prose(doc[key], key, lang)
    beats = doc["beats"]
    _require(isinstance(beats, list) and beats, "beats 至少提供一个动作")
    cursor = 0
    timed = False
    for i, beat in enumerate(beats):
        generation_trace._schema(beat, {"action"}, {"start", "end", "dialogue", "end_state"})
        for key in ("action", "end_state", "dialogue"):
            if key in beat:
                _prose(beat[key], f"beats[{i}].{key}", None if key == "dialogue" else lang)
        if i == 0:
            timed = "start" in beat
        _require(("start" in beat) == ("end" in beat) == timed,
                 f"beats[{i}] 的 start 和 end 要成对出现，时间线须覆盖每段")
        if timed:
            start, end = beat["start"], beat["end"]
            _require(type(start) in (int, float) and type(end) in (int, float) and start == cursor < end,
                     f"beats[{i}] 秒数须从 0 开始，承接上一段并递增，不能留空或重叠")
            _require(Fraction(str(end)) * Fraction(str(trace["fps"])) <= trace["frames"],
                     f"beats[{i}] 结束时间超出目标帧数与帧率对应的时长")
            cursor = end


def _continuity(root, doc, unit, shot):
    if unit is None and shot is None:
        _require("continuity" not in doc, "意图含连续性译稿，请同时指定 --unit 和 --shot")
        return {}, {}
    _require(unit is not None and shot is not None, "--unit 和 --shot 须一起提供，镜号保留前导零")
    report = continuity.check(root, unit=unit, shot=shot)
    if not report["ok"]:
        rules = sorted({f["rule"] for f in report["findings"] if f["level"] == "FAIL"})
        raise CompileError("连续性或分镜来源未通过，请先运行 continuity.py brief 核对 " + "/".join(rules),
                           rule="PC02")
    brief = report["brief"]
    digest = _digest({k: brief[k] for k in ("unit", "shot", "scene", "track", *continuity.SECTIONS)})
    sections = [s for s in ("entry", "events", "exit") if brief[s]]
    if doc["language"] == "zh":
        _require("continuity" not in doc, "中文编译直接采用已核对的连续性账，不能用意图覆盖")
        # 取可见状态和动作，不把跳切理由、检查清单等内部记录送入提示词。
        text = {}
        for section in sections:
            # 台账各段是字段映射，键的书写顺序不能改变正文，动作先后由 beats 表达。
            values = dict(sorted(brief[section].items()))
            text[section] = ("，".join(dict.fromkeys(values.values())) if section == "events"
                             else continuity._describe(values))
    else:
        author = doc.get("continuity")
        needed = {"sha256", *sections}
        if not isinstance(author, dict) or author.keys() != needed or author["sha256"] != digest:
            raise CompileError("请核对 continuity.py brief，并在意图 continuity 中提供人工英文稿 "
                               + "、".join(sections) + " 及原账 sha256 " + digest, rule="PC03")
        text = {s: author[s] for s in sections}
    for section, value in text.items():
        _prose(value, "continuity." + section, doc["language"])
    return text, {"unit": unit, "shot": shot, "continuity_sha256": digest}


def _route(doc, trace):
    routing = model_profiles.diagnose(trace)
    profile, mode = routing["profile"], routing["mode"]
    _require(profile in model_profiles.PROFILES and mode != "unknown",
             "模型、版本或模式不明，请核对 model、model_version 及 parameters.mode、task 或 pipeline_config")
    lang = doc["language"]
    refs, params = trace["references"], trace["parameters"]
    roles = [r["role"] for r in refs]
    for i, ref in enumerate(refs):
        _prose(ref["purpose"], f"references[{i}].purpose", lang)
    if profile.startswith("seedance-"):
        if mode == "first_last_frame":
            _require(roles in (["first_frame"], ["first_frame", "last_frame"]),
                     "首尾帧模式请按顺序登记 first_frame 和可选的 last_frame")
        elif mode == "m2v":
            _require(refs, "多素材模式至少登记一条参考")
    elif profile == "wan2.1":
        supplied = set(params).intersection(("image", "first_frame", "last_frame"))
        expected = {"i2v-14B": {"image"}, "flf2v-14B": {"first_frame", "last_frame"}}.get(mode, set())
        _require(not supplied or supplied == expected, "Wan 的媒体路径字段须与 task 和参考清单一致")
    else:
        _require(lang == "en", "本编译器的 LTX 模板需要作者提供 language=en 英文稿，原句对白可保留")
        _require(params.get("pipeline_config") in model_profiles.LTX_CONFIGS,
                 "请提供已核对的 LTX 0.9.8 pipeline_config，不能猜测默认版本")
    if mode == "t2v" or mode.startswith("t2v-"):
        _require(not refs, "文生任务不能把未使用的参考登记成模型条件")
    # 媒体缺漏、路径顺序和条件帧不明时不能可靠地把职责写到对应的输入上。
    for finding in routing["findings"]:
        if finding["rule"] in {"M03", "W04", "T04", "T05", "T06"}:
            raise CompileError(finding["msg"] + "。" + finding["fix"], rule=finding["rule"])
    return profile, mode


def _references(trace, mode, zh):
    counts = Counter()
    params = trace["parameters"]
    for i, ref in enumerate(trace["references"]):
        if mode == "m2v":
            kind = {"audio": "音频", "voice": "音频", "video": "视频", "motion": "视频"}.get(ref["role"], "图片")
            counts[kind] += 1
            prefix = f"@{kind}{counts[kind]} "
        elif mode in ("first_last_frame", "flf2v-14B"):
            prefix = (("首帧，", "尾帧，") if zh else ("First frame, ", "Last frame, "))[i]
        elif mode == "i2v-14B":
            prefix = "沿用输入图，" if zh else "From the input image, "
        elif i == 0 and params.get("input_media_path"):
            prefix = "Input media, "
        else:
            j = i - int(bool(params.get("input_media_path")))
            prefix = f"At frame {params['conditioning_start_frames'][j]}, "
        yield f"target.references[{i}].purpose", prefix + ref["purpose"]


def _compose(doc, trace, profile, mode, states):
    zh, seedance = doc["language"] == "zh", profile.startswith("seedance-")
    parts, segments = [], []
    length = 0

    def emit(source, phrase, *, same_beat=False):
        nonlocal length
        prefix = ("\n" if seedance and not same_beat else " ") if parts else ""
        text = prefix + phrase
        if not source.endswith(".dialogue") and text[-1] not in ".?!。？！…」』”’\"":
            text += "。" if zh else "."
        parts.append(text)
        segments.append({"source": source, "start": length, "end": length + len(text)})
        length += len(text)

    def fields(*keys):
        for key in keys:
            if key in doc:
                emit(f"intent.{key}", doc[key])

    def state(section, title):
        if section in states:
            emit(("continuity." if zh else "intent.continuity.") + section,
                 (title + "，" if zh else "") + states[section])

    # 各入口只重排作者提供的事实。首尾帧分别包住动作，其他素材按原顺序分配职责。
    refs = list(_references(trace, mode, zh))
    endpoints = mode in ("first_last_frame", "flf2v-14B")
    last = refs.pop() if endpoints and len(refs) == 2 else None
    ltx = profile == "ltx-video-0.9.8"
    wan_text = profile == "wan2.1" and mode.startswith("t2v-")
    action_first = mode == "i2v-14B" or ltx
    if wan_text:
        fields("camera", "scene", "light", "subject")
    elif not action_first:
        for source, purpose in refs:
            emit(source, purpose)
        fields("subject", "scene")
    state("entry", "起始")
    state("events", "动作衔接")
    for i, beat in enumerate(doc["beats"]):
        path = f"intent.beats[{i}]"
        when = ""
        if "start" in beat:
            a, b = beat["start"], beat["end"]
            when = f"{a}–{b}秒，" if zh else f"From {a} to {b} seconds, "
        emit(path + ".action", when + beat["action"])
        # Seedance 一拍一行。原句和动作落点跟在对应动作后，全镜声音只写一次。
        for key in ("dialogue", "end_state"):
            if key in beat:
                emit(path + "." + key, beat[key], same_beat=True)
        if action_first and i == 0:
            fields("subject", "scene")
            if ltx:
                fields("camera", "light")
            for source, purpose in refs:
                emit(source, purpose)
    if last:
        emit(*last)
    state("exit", "结束")
    if not wan_text and not ltx:
        fields("camera", "light")
    fields("sound")
    return "".join(parts), segments


def _compile(root, intent, target, unit, shot, cache):
    root = Path(root)
    intent, target = generation_trace.relative_path(intent), generation_trace.relative_path(target)
    doc, params = _read(root, intent), _read(root, target)
    generation_trace._container(params, dict, "目标")
    _require(not params.keys() & {"compiled", "prompt", "prompt_file", "storyboard"},
             "目标须去掉 prompt、prompt_file、storyboard 和 compiled，每次只从镜头意图编译")
    generation_trace._container(doc, dict, "意图")
    # 使用现有输入校验、路径约束和媒体哈希。选路阶段只看模型和模式，不采用临时正文的诊断。
    trace = generation_trace._normalize({**params, "prompt": doc.get("subject")}, root, cache)
    _validate_intent(doc, trace)
    profile, mode = _route(doc, trace)
    states, bound = _continuity(root, doc, unit, shot)
    prompt, segments = _compose(doc, trace, profile, mode, states)
    generation_trace.check_text(prompt)
    diagnosis = model_profiles.diagnose({**trace, "prompt": prompt})
    if not diagnosis["ok"]:
        raise CompileError("模型诊断未通过", findings=diagnosis["findings"])
    meta = {"version": 1, "intent": intent, "target": target, "intent_sha256": _digest(doc),
            "target_sha256": _digest(params), "compiler_sha256": compiler_sha256(), "profile": profile,
            "mode": mode, "language": doc["language"], "segments": segments, **bound}
    spec = {**params, "prompt": prompt, "compiled": meta}
    findings = list(diagnosis["findings"])
    if not profile.startswith("seedance-") and ("sound" in doc or any("dialogue" in b for b in doc["beats"])):
        findings.append({"level": "WARN", "rule": "PC04", "msg": "已保留原句，请另行核对配音、口型和音轨。"})
    if mode == "flf2v-14B" and doc["language"] == "en" and not any(f["rule"] == "W06" for f in findings):
        findings.append({"level": "WARN", "rule": "W06", "msg": "Wan 首尾帧上游推荐中文，可另写一版比较。"})
    return spec, findings


def compile_spec(root, intent, target, *, unit=None, shot=None, _cache=None):
    """只读返回完整 --input-spec。重建时仍核对模型、参考文件、连续性和各份来源。"""
    return _compile(root, intent, target, unit, shot, _cache)[0]


def _publish(root, relative, spec):
    """先写同目录的临时文件，再用排他链接发布，不替换并发创建的同名文件。"""
    name = generation_trace.relative_path(relative)
    if not name.lower().endswith(".json"):
        raise ValueError("输出请输入项目内相对 JSON 路径")
    base = Path(root).resolve(strict=True)
    path = base / name
    folder = base
    for part in path.parent.relative_to(base).parts:
        folder /= part
        if not continuity_source._regular(folder, directory=True):
            folder.mkdir()
        if not folder.resolve(strict=True).is_relative_to(base):
            raise ValueError("输出目录超出项目")
    if continuity_source._regular(path):
        raise FileExistsError
    payload = json.dumps(spec, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    with tempfile.TemporaryDirectory(dir=folder) as staging:
        file = Path(staging) / "spec.json"
        file.write_text(payload, encoding="utf-8")
        os.link(file, path)


def _run(args):
    root = args.root
    cache = {}
    spec, findings = _compile(root, args.intent, args.target, args.unit, args.shot, cache)
    meta = spec["compiled"]
    result = {"ok": True, "written": False, "spec_sha256": _digest(spec),
              "prompt_sha256": hashlib.sha256(spec["prompt"].encode("utf-8")).hexdigest(),
              "findings": findings, "summary": {"fail": 0, "warn": len(findings), "chars": len(spec["prompt"]),
                                                "references": len(spec.get("references", []))},
              **{k: v for k, v in meta.items() if k not in ("intent", "target", "unit", "shot", "version")}}
    if args.output is not None:
        # 写前先做来源重建校验。落盘后返回与 task_ledger 提交预检完全相同的输入指纹。
        generation_trace._normalize(spec, root, cache)
        _publish(root, args.output, spec)
        result["written"] = True
        try:
            result["input_sha256"] = generation_trace.capture(root, args.output, _cache=cache)["sha256"]
        except (OSError, ValueError, RecursionError, OverflowError):
            result.update(ok=False, findings=[{"level": "FAIL", "rule": "PC05",
                                               "msg": "已写入但来源复核失败，请检查文件和输入变化，暂勿提交。"}])
            result["summary"].update(fail=1, warn=0)
    if args.include_content:
        result["spec"] = spec
    return result


def _failure(findings):
    fail = sum(f["level"] == "FAIL" for f in findings)
    return {"ok": False, "written": False, "findings": findings,
            "summary": {"fail": fail, "warn": len(findings) - fail}}


def selftest():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        intent = {"version": 1, "language": "zh", "subject": "木匠", "scene": "窗边", "camera": "固定近景",
                  "beats": [{"action": "他合上木匣。", "dialogue": "他说“好了。”"}]}
        target = {"model": "Seedance", "model_version": "2.5", "frames": 96, "fps": 24, "width": 1280,
                  "height": 720, "seed": 0, "parameters": {"mode": "t2v"}}
        for name, data in (("i.json", intent), ("t.json", target)):
            (root / name).write_text(json.dumps(data), encoding="utf-8")
        spec = compile_spec(root, "i.json", "t.json")
        assert intent["beats"][0]["dialogue"] in spec["prompt"]
        assert spec["compiled"]["segments"][-1]["end"] == len(spec["prompt"])
        _publish(root, "_inputs/a.json", spec)
        generation_trace.validate(generation_trace.capture(root, "_inputs/a.json"))
    print("prompt_compiler selftest PASS")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selftest", action="store_true")
    sub = parser.add_subparsers(dest="command")
    cmd = sub.add_parser("compile", help="编译单镜，不联网、不生成媒体")
    cmd.add_argument("root", type=Path, help="项目根目录，输入输出路径均相对此目录")
    cmd.add_argument("--intent", required=True, help="作者提供的镜头意图 JSON")
    cmd.add_argument("--target", required=True, help="不含正文的生成目标 JSON")
    cmd.add_argument("--unit", help="与 --shot 一起指定连续性账中的镜头")
    cmd.add_argument("--shot", help="镜号，保留前导零")
    cmd.add_argument("--output", help="新建 --input-spec 的相对 JSON 路径，省略只预览")
    cmd.add_argument("--include-content", action="store_true", help="显示完整生成规格，可能含私有稿件和路径")
    cmd.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.selftest and not args.command:
        return selftest()
    if args.selftest or not args.command:
        parser.error("请选择 compile 或 --selftest")
    if (args.unit is None) != (args.shot is None):
        parser.error("--unit 和 --shot 必须同时提供")
    try:
        data = _run(args)
        status = 0 if data["ok"] else 1
    except CompileError as exc:
        data, status = _failure(exc.findings), 1
    except FileExistsError:
        data, status = _failure([{"level": "FAIL", "rule": "PC06", "msg": "输出已存在，请指定新文件名。"}]), 2
    except (ValueError, OSError, OverflowError, RecursionError):
        data = _failure([{"level": "FAIL", "rule": "PC07",
                          "msg": "请核对项目内路径、读写权限、JSON 必填字段、重复键及敏感信息。"}])
        status = 2
    if args.json:
        print(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2))
    else:
        if data["ok"]:
            action = "已新建生成规格" if data["written"] else "仅预览"
            print(f"{action}  {data['profile']}  {data['mode']}  {data['language']}  {data['summary']['chars']} 字符")
            print(f"规格 SHA-256  {data['spec_sha256']}")
            if data["written"]:
                print(f"输入 SHA-256  {data['input_sha256']}")
        for item in data["findings"]:
            print(f"[{item['level']} {item['rule']}] {item['msg']} {item.get('fix', '')}".rstrip())
        if "spec" in data:
            print(json.dumps(data["spec"], ensure_ascii=False, allow_nan=False, indent=2))
    return status


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
