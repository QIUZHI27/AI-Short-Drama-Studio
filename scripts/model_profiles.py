"""对 generation_trace.capture 返回的输入做只读诊断。不连接模型，不改写提示词。

Seedance 经验取自本仓 SKILL.md 和 references/jimeng-seedance-2.5.md。
开源实现只在 provider 明确指定下列上游提交时启用其 CLI 硬约束。
"""
import re
from collections import Counter
from fractions import Fraction

PROFILES = ("seedance-2.0", "seedance-2.5", "wan2.1", "ltx-video-0.9.8")
WAN = "Wan-Video/Wan2.1@9737cba9c1c3c4d04b33fcad41c111989865d315"
LTX = "Lightricks/LTX-Video@50f0aef1297574a4b29acbdb874e3a363a6d5f2e"
PINS = {"wan2.1": WAN, "ltx-video-0.9.8": LTX}
WAN_TASKS = ("t2v-1.3B", "t2v-14B", "i2v-14B", "flf2v-14B")
LTX_CONFIGS = ("configs/ltxv-13b-0.9.8-dev.yaml", "configs/ltxv-13b-0.9.8-distilled.yaml",
               "configs/ltxv-2b-0.9.8-distilled.yaml")


def _match(trace):
    model = trace["model"].strip().casefold()
    version = trace["model_version"].strip().casefold().removeprefix("v")
    if version in ("2.0", "2.5") and model in ("seedance", f"seedance-{version}", f"seedance_{version}"):
        return f"seedance-{version}"
    if version == "2.1" and model in ("wan", "wan2.1", "wan-2.1"):
        return "wan2.1"
    if version == "0.9.8" and model in ("ltx-video", "ltxv"):
        return "ltx-video-0.9.8"
    return "unknown"


def _seedance(trace, profile, add, tips):
    old = profile == "seedance-2.0"
    maximum, chars = (15, 4000) if old else (30, 15000)
    duration = Fraction(trace["frames"]) / Fraction(trace["fps"])
    if not 4 <= duration <= maximum or (not old and duration.denominator != 1):
        add("S01", "时长超出项目留档的生成档位", f"核对当前入口的 4–{maximum} 秒档位和帧率")
    if len(trace["prompt"]) > chars:
        add("S02", f"超过项目留档的 {chars} 字符提示词长度", "先按事件拆镜，再核对当前平台的字符上限")
    elif old and len(trace["prompt"]) > 1500:
        add("S02", "超过 2.0 项目的 1500 字符经验线", "优先保留动作落点、引用分工和声音，删重复描述")
    refs = trace["references"]
    kinds = {"audio": "音频", "voice": "音频", "motion": "视频", "video": "视频"}
    counts = Counter(kinds.get(r["role"], "图片") for r in refs)
    limits = {"图片": 9, "视频": 3, "音频": 3} if old else {"图片": 30, "视频": 10, "音频": 10}
    for kind, limit in limits.items():
        if counts[kind] > limit:
            add("S03", f"按素材角色估算，{kind}数量超过留档的 {limit} 个", "核对实际媒体类型和入口，优先保留本镜用到的参考")
    visual = re.sub(r"\{[^{}\n]*\}", "", trace["prompt"])
    for kind, index in re.findall(r"@(图片|视频|音频)([0-9]+)", visual):
        if len(index) > 9 or not 1 <= int(index) <= counts[kind]:
            add("S04", f"{kind}编号超出同类参考范围", "按实际上传顺序从 1 编号，核对每条引用对应的素材")
            break
    if len(refs) > 1 and any(not r.get("purpose", "").strip() for r in refs):
        add("S05", "多素材参考未逐个说明用途", "在 references 的 purpose 标明身份、构图、动作或声音各由谁提供")
    mode = trace["parameters"].get("mode")
    tips.append("采用本仓历史记录作提示，提交前复核实际入口的档位和参考数量。")
    if mode == "m2v":
        if not refs:
            add("S06", "多素材模式没有登记参考", "检查实际上传清单，按顺序补齐 references")
        tips.append("先分配参考职责，再写动作。例：@图片1 只定身份，@图片2 只定桌面布局。她抬起右手，食指停在碗沿。")
    elif mode == "t2v":
        if refs:
            add("S06", "文生模式记录了参考素材", "确认入口是否接收素材，需要绑定时核对多素材模式")
        tips.append("首句确定人物与空间关系，后面只推进一条动作。例：门卫站在铁门左侧，右手拧动钥匙，门缝透出一线暖光。")
    elif mode == "first_last_frame":
        if old:
            add("S06", "项目未确认此 2.0 入口的首尾帧规则", "先核对当前入口是否支持及如何绑定首尾帧")
        elif not counts["图片"] or counts["图片"] > 2 or counts["图片"] != len(refs):
            add("S06", "首尾帧模式的参考清单待核对", "核对首帧和尾帧图的次序、数量与当前入口")
        tips.append("对照两端画面，描述中间动作路径、视线方向和最后停留位置，避免额外切镜。")
    else:
        mode = "unknown"
        add("S00", "未识别实际生成模式", "按真实入口填写 parameters.mode，再检查参考与动作的分工")
    tips.append("按动作阶段写可见末态，关键动作尽早发生，给下一镜留切点。" if old else
                "需要卡点时写清时间段。例：0–2秒指尖叩桌，2–4秒水纹散开，灯影重新合拢。")
    return mode


def _compare_paths(paths, refs, add):
    """参数只给出媒体路径，参与生成的文件仍须逐一登记、捕捉摘要。"""
    if (not all(isinstance(path, str) and path.strip() for path in paths)
            or [p.replace("\\", "/") for p in paths] != [r["path"] for r in refs]):
        add("M03", "生成媒体的路径、数量或顺序与已记录的参考不符",
            "将实际输入按调用顺序逐个列入 references，使用相同的项目相对路径并重新捕捉摘要", strict=True)


def _wan(trace, add, tips):
    # Wan-Video/Wan2.1: generate.py 84–120、384–445，wan/configs/__init__.py 45–53。
    params, refs = trace["parameters"], trace["references"]
    task = params.get("task")
    if task not in WAN_TASKS:
        add("W00", "未识别 Wan2.1 视频任务", "按实际调用填写 parameters.task，核对权重规模及是否使用首尾帧")
        tips.append("先确认是文生、单图还是首尾帧输入，再确定哪些信息应由文字补足。")
        return "unknown"
    size = params.get("size")
    sizes = ("832*480", "480*832")
    if task != "t2v-1.3B":
        sizes += ("1280*720", "720*1280")
    if size is None:
        add("W01", "没有记录实际 --size", "补记 parameters.size，图生视频的输出宽高不等于调用时的面积档位")
    elif size not in sizes:
        add("W01", "尺寸不在官方脚本该任务的可选列表内", "核对 --size，可选 " + "、".join(sizes), strict=True)
    if (trace["frames"] - 1) % 4:
        add("W02", "帧数不符合官方脚本建议的 4n+1", "按镜头时长复核采样帧数，例如 81 帧")
    if params.get("use_prompt_extend"):
        add("W03", "启用了扩写，输入文字可能与生成时的正文不同", "保留扩写后的实际正文，复测时同步核对扩写配置")
    if task.startswith("t2v"):
        if refs:
            add("W04", "文生任务有媒体参考", "核对实际入口，官方文生路径不读取首尾帧条件")
        tips.append("按主体、动作、环境反馈和镜头落点写。例：工人拧紧阀门，蒸汽逐渐变细，固定近景停在表针归零处。")
    elif task == "i2v-14B":
        if "image" in params:
            _compare_paths([params["image"]], refs, add)
        if len(refs) != 1 or refs[0]["role"] in ("voice", "audio", "video", "motion", "last_frame"):
            add("W04", "图生任务缺少唯一输入图的记录", "把实际 --image 登记为一张参考图，核对原图比例与画幅")
        tips.append("沿用输入图的构图，先写哪一处开始动，再写动作结束后的状态。例：右手松开伞柄，伞面向右倾斜后停住。")
    else:
        if not re.search(r"[\u4e00-\u9fff]", trace["prompt"]):
            add("W06", "官方首尾帧模型说明推荐中文提示", "可保留原稿作为对照，另写一版中文动作路径")
        if any(k in params for k in ("first_frame", "last_frame")):
            _compare_paths([params.get("first_frame"), params.get("last_frame")], refs, add)
        if [r["role"] for r in refs] != ["first_frame", "last_frame"]:
            add("W04", "缺少有序首尾帧记录", "依次登记 first_frame 和 last_frame，核对两图的主体位置与朝向")
        if size in ("832*480", "480*832"):
            add("W05", "配置表接受此尺寸，但官方首尾帧说明仅列出 720P 权重", "复核权重与面积档位，优先按 720P 示例试验")
        tips.append("优先用中文串起两帧。例：首帧右手悬在桌上，手腕沿桌边左移，尾帧指尖停在碗沿缺口。固定中近景。")
    tips.append("需要逐字对照时记录扩写开关，核对扩写是否增加人物、切镜或改变动作方向。")
    return task


def _ltx(trace, add, tips):
    # Lightricks/LTX-Video: ltx_video/inference.py 328–345、416–441、460–483、599。
    params = trace["parameters"]
    config = params.get("pipeline_config")
    if config not in LTX_CONFIGS:
        add("T00", "没有识别到已核对的 0.9.8 配置", "确认 pipeline_config，固定脚本的默认配置指向 0.9.7")
    elif len(trace["prompt"].split()) < 120:
        add("T01", "按空白分词少于 120 项，原版配置会启用提示词增强",
            "核对实际增强结果，中文连续文字的空白分词数不能当作字数")
    if (trace["width"] % 32 or trace["height"] % 32 or (trace["frames"] - 1) % 8):
        add("T02", "原版推理会补齐宽高或帧数，生成后再裁回",
            "如需减少填充，宽高取 32 的倍数、帧数取 8n+1，保留实际交付尺寸")
    if len(trace["prompt"].split()) > 200 or re.search(r"\n\s*\n", trace["prompt"]):
        add("T03", "当前文本分段或按空白分词较长", "把动作按时间顺序连成一段，英文稿优先控制在 200 词以内")
    tips.extend(["开头直接写主动作，接着写姿态、环境变化、机位和受光，按发生顺序连成一段。",
                 "例：邮差把信封塞进门缝，拇指松开纸边。纸角弹起，接着贴住木门。低位近景，门内暖光沿纸边亮起。"])
    paths = params.get("conditioning_media_paths")
    primary = params.get("input_media_path")
    if paths is None:
        paths = []
    if not isinstance(paths, list):
        add("T04", "条件媒体路径须按顺序列出", "核对 conditioning_media_paths 数组", strict=True)
        return "unknown"
    ordered = ([primary] if primary else []) + paths
    if ordered or trace["references"]:
        _compare_paths(ordered, trace["references"], add)
    starts = params.get("conditioning_start_frames")
    strengths = params.get("conditioning_strengths")
    if paths:
        if (not isinstance(starts, list) or len(starts) != len(paths)
                or any(type(f) is not int or not 0 <= f < trace["frames"] for f in starts)):
            add("T05", "条件媒体与起始帧不一一对应，或帧号超界",
                f"按媒体顺序填写 conditioning_start_frames，使用 0 至 {trace['frames'] - 1} 的整数", strict=True)
        if strengths is not None and strengths != [] and (
                not isinstance(strengths, list) or len(strengths) != len(paths)
                or any(type(s) not in (int, float) or not 0 <= s <= 1 for s in strengths)):
            add("T06", "条件强度与媒体不一一对应，或数值超界",
                "按媒体顺序填写 0 到 1 的 conditioning_strengths，省略时原版默认 1", strict=True)
        tips.append("先标明各条件画面出现在哪一帧，再写两点之间的动作，给出方向、连续姿态和停留位置。")
        return "conditioning" if not primary else "input+conditioning"
    if starts or strengths:
        add("T07", "没有条件媒体，帧号或强度不会生效", "核对条件路径和对应参考清单")
    if primary:
        tips.append("按输入画面写出要保留的动作节奏和要改变的局部，核对首帧与裁切范围。")
        return "input_media"
    return "unknown" if trace["references"] else "t2v"


def diagnose(trace, profile=None):
    """只按声明的模型及版本选规则，显式选择也不能覆盖冲突信息。"""
    if profile not in (None, "auto", *PROFILES):
        raise ValueError("未登记的模型检查配置")
    name = _match(trace)
    findings, guidance = [], []
    provider = trace.get("provider")
    pin = PINS.get(name, "")
    repository, _, revision = pin.partition("@")
    pinned = bool(pin and provider in (pin, f"{repository}@{revision[:7]}"))
    config = trace["parameters"].get("pipeline_config")
    if name == "ltx-video-0.9.8" and isinstance(config, str):
        version = re.search(r"ltxv-[^/\\]*?(\d+\.\d+\.\d+)", config)
        if version and version[1] != "0.9.8":
            name = "unknown"

    def add(rule, msg, fix, *, strict=False):
        findings.append({"level": "FAIL" if pinned and strict else "WARN",
                         "rule": rule, "msg": msg, "fix": fix})

    mode = "unknown"
    if name == "unknown" or profile not in (None, "auto", name):
        name, pinned = "unknown", False
        add("M00", "模型、版本或指定配置不匹配", "补齐实际模型与版本，再按相同版本选择配置")
        guidance.append("先核对模型、版本和入口。当前未应用任何模型专属规则。")
    else:
        if pin and not pinned:
            add("M01", "没有确认固定版本的官方推理入口", "按实际入口复核，以下上游参数检查均为参考")
        if name.startswith("seedance"):
            mode = _seedance(trace, name, add, guidance)
        elif name == "wan2.1":
            mode = _wan(trace, add, guidance)
        else:
            mode = _ltx(trace, add, guidance)
    fail = sum(item["level"] == "FAIL" for item in findings)
    return {"profile": name, "mode": mode, "pinned": pinned, "ok": fail == 0,
            "findings": findings, "guidance": guidance,
            "summary": {"total": len(findings), "fail": fail, "warn": len(findings) - fail}}


# 每条建议给一个可修改的变量和一个复核动作。具体人名、走向和物品以本镜为准。
REPAIRS = {
    "F01": ("选取一个可见身份锚点，将它写进转身前后的外观描述。", "逐帧看遮挡前后发际线和衣领是否一致。"),
    "F02": ("固定图案相对服装缝线的位置和大小，删去冲突的材质描述。", "在前、中、后三帧对齐同一条缝线比较。"),
    "F03": ("加入一个有接触反馈的动作，例如重心落到右脚时衣摆向左摆回。", "遮住背景，确认身体本身有位移。"),
    "F05": ("缩为一个能完成的动作，把停止姿态提前到切点前。", "检查尾帧是否还在动作中途。"),
    "F06": ("选一个方向和终点，删去重复的出发或回走描述。", "核对脚尖朝向和地面参照物的相对位移。"),
    "F07": ("写出脚跟落地、重心越过支撑脚、后脚离地的先后顺序。", "检查承重时鞋底相对地面纹理是否滑动。"),
    "F09": ("固定机位时选门框等静物做画面边界，删掉同拍的推进或跟随指令。", "比较第一帧与最后一帧的背景边界。"),
    "F10": ("只保留一个主运镜，把变化写成起点景别、终点景别与耗时。", "检查途中是否意外反向或改变焦距。"),
    "F11": ("把上一镜最后的持物手、站位和光向逐项延续到这一镜开头。", "连播两镜，复核切点两侧的动作相位。"),
    "F12": ("明确在场人数及每个道具的唯一归属，删去无关主体。", "检查反光面和出画后再次入画的人物。"),
    "F17": ("把必须完整入画的部位写进终点景别，注明头顶与脚底留白。", "检查动作幅度最大的那一帧。"),
    "F19": ("写清哪只手、接触点、物体随手移动的距离和松手后的落点。", "逐帧核对接触、遮挡和松手后三个时刻。"),
    "F20": ("写出两人所处的画面左右侧及视线方向，反打时沿用同一条轴线。", "连看正反打，确认双方视线相向。"),
}


def repair_tips(diagnosis, symptoms):
    mode = diagnosis["mode"]
    context = {
        "m2v": "先核对素材编号与各自职责。",
        "first_last_frame": "保留首尾两端构图，调整中间动作。",
        "flf2v-14B": "逐项对照首尾帧，用中文写清两帧之间的过渡。",
        "i2v-14B": "沿用输入图的静态信息，集中描述发生变化的部位。",
        "conditioning": "固定条件帧位置，只修改两帧之间的描述。",
        "input+conditioning": "核对输入片和条件帧的时序后再改文字。",
        "input_media": "先标明输入片中需要保留的动作。",
    }.get(mode, "")
    if not context and diagnosis["profile"] == "ltx-video-0.9.8":
        context = "把修订嵌入原动作的时间顺序，保持单段。"
    if not context and diagnosis["profile"] == "wan2.1":
        context = "保持扩写设置不变，核对模型实际接收的文字。"
    if not context and diagnosis["profile"] == "seedance-2.5":
        context = "定位出错时间段，只改这一拍。"
    tips = []
    for code in dict.fromkeys(symptoms):
        if code not in REPAIRS:
            raise ValueError("请填写已登记的 F 症状编码")
        action, check = REPAIRS[code]
        tips.append({"symptom": code, "action": context + action, "check": check})
    return tips
