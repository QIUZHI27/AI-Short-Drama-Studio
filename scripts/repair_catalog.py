"""策略编号是提交时声明的改动意图。已登记编号语义固定，改变方法须分配新编号。"""
if __package__:
    from .model_profiles import REPAIRS
else:
    from model_profiles import REPAIRS


def _base(code, title):
    action, check = REPAIRS[code]
    return {"symptom": code, "title": title, "action": action, "check": check}


STRATEGIES = {
    "F01.anchor": _base("F01", "固定身份锚点"),
    "F02.seam": _base("F02", "以缝线定位纹样"),
    "F03.weight": _base("F03", "补上承重反馈"),
    "F05.stop": _base("F05", "切点前收住动作"),
    "F06.endpoint": _base("F06", "单向位移到落点"),
    "F07.gait": _base("F07", "拆分步态相位"),
    "F09.frame": _base("F09", "用静物固定画框"),
    "F10.move": _base("F10", "限定一次运镜"),
    "F11.match": _base("F11", "承接上镜出口状态"),
    "F12.owner": _base("F12", "锁定人数和物主"),
    "F17.margin": _base("F17", "预留动作空间"),
    "F19.contact": _base("F19", "定位接触点和落点"),
    "F19.occlusion": {
        "symptom": "F19", "title": "调整手与物的遮挡顺序",
        "action": "写清手指先经过物体哪一侧、何时被遮住、松开后从哪一侧露出。保留原持物手和动作终点。",
        "check": "暂停在遮挡前、遮挡中和重新露出时，核对指尖轮廓与物体边缘有无穿透。",
    },
    "F20.axis": _base("F20", "锁定机位轴线和视线"),
    "F20.target": {
        "symptom": "F20", "title": "明确视线落点",
        "action": "沿用原机位，给注视者指定一个可见落点，例如从门把移到对方眼睛，并写出停留时刻。",
        "check": "连播正反打，确认双方在同一拍注视同一目标，眼神移动方向与目标位置一致。",
    },
}


def advice(root, trace, mode, line, symptoms, holdout_units):
    """只返回与当前编辑条件匹配的开发组候选。留出结果仅供在原报告中独立核对。"""
    if __package__:
        from . import repair_evidence
    else:
        import repair_evidence

    data = repair_evidence.evaluate(root, holdout_units)
    response = {"status": "unavailable", "line": line, "candidates": [],
                "holdout_units": sorted(set(holdout_units)), "findings": data["findings"]}
    if not data["ok"]:
        return response
    scope = {k: repair_evidence.identifier(trace.get(k, "")) for k in ("provider", "model", "model_version")}
    scope.update(mode=mode, line=line)
    matching = [g for g in data["strategies"] if g["symptom"] in symptoms
                and all(g[k] == v for k, v in scope.items())]
    held = {g["strategy"]: g for g in matching if g["split"] == "holdout"}
    for group in matching:
        if not group["candidate"] or group["split"] != "develop":
            continue
        # 先由开发组确定候选，留出反例须在建议旁展示，不据此重排或调参。
        key = group["strategy"]
        response["candidates"].append({**group, **STRATEGIES[key], "holdout": held.get(key)})
    response["status"] = "candidate" if response["candidates"] else "no_match"
    return response
