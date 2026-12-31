"""按实际剪辑顺序核对 _continuity.json。未记录的画面事实不作推断。

python scripts/continuity.py check 项目 --json
python scripts/continuity.py history 项目 --entity character.顾寒 [--track main] --json
python scripts/continuity.py brief 项目 --unit 第1集 --shot 3 [--json]
"""
import argparse
import json
import re
import stat
import sys
from pathlib import Path

if __package__:
    from . import continuity_source
    from .generation_trace import check_text, relative_path
else:
    import continuity_source
    from generation_trace import check_text, relative_path


NAME = "_continuity.json"
PERSISTENT = {
    "character": {"identity", "outfit", "hair", "makeup", "injury", "condition", "voice",
                  "goal", "left_hand", "right_hand"},
    "prop": {"holder", "hand", "state", "count"},
}
LOCAL = {
    "character": {"position", "screen", "facing", "gaze", "gaze_direction", "pose",
                  "action", "distance", "expression"},
    "prop": {"position"},
    "scene": {"time", "weather", "light", "door", "window", "lamp", "background", "layout"},
    "camera": {"axis", "side", "framing", "move", "focus"},
    "audio": {"source", "ambience", "dialogue", "music"},
}
ENUM = {"screen": ("left", "center", "right"),
        "gaze_direction": ("left", "center", "right", "front", "back"),
        "hand": ("left", "right", "both", "none")}
REQUIRED = {"unit", "shot", "scene", "entry", "exit"}
ALLOWED = REQUIRED | {"events", "jumps", "track", "source", "source_sha256"}
SECTIONS = ("entry", "events", "exit", "jumps")
PLACEHOLDERS = {"待填", "待补", "待定", "占位", "todo", "tbd", "...", "…", "?", "？", "-", "—", "*"}


class FormatError(ValueError):
    """可展示的格式错误。不要在消息中拼接未经校验的任意输入。"""


def _require(valid, message):
    if not valid:
        raise FormatError(message)


def _object(pairs):
    data = dict(pairs)
    _require(len(data) == len(pairs), "JSON 对象内有重复键，后键会遮住前值")
    return data


def _not_finite(_):
    raise FormatError("JSON 不允许非有限数字")


def _text(value, label, *, identifier=False, pending=False):
    try:
        check_text(value)
    except ValueError as exc:
        raise FormatError(f"{label} 需为文本，不得含无效字符或凭证") from exc
    _require(value.strip() and value == value.strip() and not re.search(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", value),
             f"{label} 需为非空单行文本，两端不留空格")
    _require((pending and value == "待填") or value.lower() not in PLACEHOLDERS, f"{label} 仍是占位")
    if identifier:
        _require(not re.search(r"[/\\*?\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]", value),
                 f"{label} 不允许路径、通配符或隐藏控制字符")
    return value


def _entity(name):
    parts = _text(name, "实体名", identifier=True).split(".")
    kind = parts[0]
    _require(kind in LOCAL and len(parts) == (2 if kind in PERSISTENT else 1),
             "实体应写为 character.人名、prop.物名、scene、camera 或 audio")
    if kind in PERSISTENT:
        _require(_text(parts[1], "实体标识", identifier=True) != "none", "实体标识不能是 none")
    return kind


def _values(values, section, label):
    _require(isinstance(values, dict), f"{label} {section} 必须是按字段名索引的对象")
    for key, value in values.items():
        _require(isinstance(key, str), f"{label} {section} 需要文本键")
        entity, _, field = key.rpartition(".")
        kind = _entity(entity)
        _require(field in LOCAL[kind] or field in PERSISTENT.get(kind, ()),
                 f"{label} {section} 有未定义字段，请核对 {kind} 的字段表")
        where = f"{label} {section}.{key}"
        _text(value, where)
        if section in ("events", "jumps"):
            _require(value.lower() not in ("无", "无变化", "同上", "故意", "跳过", "允许", "none", "n/a"),
                     f"{where} 需给出具体动作或剪辑理由")
        elif field in ENUM:
            _require(value in ENUM[field], f"{where} 可选 {'/'.join(ENUM[field])}")
        elif field == "count":
            _require(re.fullmatch(r"0|[1-9][0-9]*", value), f"{where} 需为非负整数字符串")
        elif field in ("holder", "left_hand", "right_hand") and value != "none":
            _entity(("character." if field == "holder" else "prop.") + value)


def _label(row):
    return f"{row['unit']}/{row['shot']}"


def validate(data):
    """初始化可保留空状态供人工补写。结构核验与内容核验分别执行。"""
    _require(isinstance(data, dict) and data.keys() == {"version", "shots"}
             and type(data["version"]) is int and data["version"] == 1,
             "顶层只能有 version=1 和 shots")
    _require(isinstance(data["shots"], list) and data["shots"], "shots 必须按剪辑顺序列出至少一镜")
    seen = set()
    for i, row in enumerate(data["shots"], 1):
        _require(isinstance(row, dict) and REQUIRED <= row.keys() <= ALLOWED,
                 f"第 {i} 条有未知项或缺少 unit、shot、scene、entry、exit")
        for k in ("unit", "shot", "scene", "track"):
            _text(row.get(k, "main"), f"第 {i} 条 {k}", identifier=True, pending=k == "scene")
        label = _label(row)
        _require(label not in seen, f"镜号重复：{label}")
        seen.add(label)
        if "source" in row or "source_sha256" in row:
            _require("source" in row and isinstance(row.get("source_sha256"), str)
                     and re.fullmatch("[a-f0-9]{64}", row["source_sha256"]),
                     f"{label} 缺少分镜来源或完整 SHA-256")
            _require(relative_path(row["source"]) == row["source"], f"{label} 来源请用 / 分隔相对路径")
        for section in SECTIONS:
            _values(row.get(section, {}), section, label)
    return data


def load(root):
    path = continuity_source.project_file(Path(root), NAME)
    info = path.lstat()
    _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
             and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
             "连续性账本须为项目内普通文件，不允许链接")
    text = path.read_bytes().decode("utf-8-sig")
    return validate(json.loads(text, object_pairs_hook=_object, parse_constant=_not_finite))


def _finding(rule, message, fix, *, line=0, **extra):
    return {"level": "FAIL", "rule": rule, "file": NAME, "line": line, "msg": message,
            "fix": fix, **extra}


def _persistent(key):
    kind, *_, field = key.split(".")
    return field in PERSISTENT.get(kind, ())


def _physical(global_state, space, changed, seen, label, section):
    """只对同时成立的明确约束判矛盾。隐去的道具会继续占用原来的手。"""
    findings = []

    def conflict(rule, first, second, reason, related=()):
        keys = [first, second, *related]
        for key in (first, second):
            if key.endswith(".holder"):
                keys.append(key.rsplit(".", 1)[0] + ".hand")
        if not any(key in changed for key in keys):
            return
        signature = tuple((k, (global_state if _persistent(k) else space)[k]) for k in dict.fromkeys(keys))
        if signature in seen:
            return
        seen.add(signature)
        details = "，".join(f"{origin} {k}={value}" for k, (value, origin) in signature)
        evidence = [{"shot": origin, "field": k, "value": value} for k, (value, origin) in signature]
        fix = ("复核道具交接，明确放下、换手及持有人" if rule == "CT6"
               else "核对屏幕左右与对手位置，修正视线落点或方向")
        findings.append(_finding(rule, f"{label} {section} {reason}。{details}", fix,
                                 shot=label, fields=[k for k, _ in signature], evidence=evidence))

    if any(k.endswith((".hand", ".holder", "_hand", ".count")) for k in changed):
        hands, locations = {}, {}

        def occupy(owner, hand, prop, key):
            slot = owner, hand
            if slot in hands and hands[slot][0] != prop:
                side = "左手" if hand == "left" else "右手"
                conflict("CT6", hands[slot][1], key, f"{owner}的{side}同时有两种占用记录")
            elif slot not in hands:
                hands[slot] = prop, key

        for key, (owner, _) in global_state.items():
            if not key.endswith(".holder"):
                continue
            prop = key.split(".")[1]
            other = f"prop.{prop}.hand"
            if other not in global_state:
                continue
            hand = global_state[other][0]
            slots = ("left", "right") if hand == "both" else () if hand == "none" else (hand,)
            locations[prop] = owner, slots, key
            if (owner == "none") != (hand == "none"):
                conflict("CT6", key, other, "持有人与持物手只有一项为 none")
            elif owner != "none":
                for side in slots:
                    occupy(owner, side, prop, key)

        claims = {}
        for key, (prop, _) in global_state.items():
            if not key.endswith("_hand"):
                continue
            _, owner, field = key.split(".")
            hand = field.removesuffix("_hand")
            if prop in locations:
                held, slots, other = locations[prop]
                if held != owner or hand not in slots:
                    conflict("CT6", other, key, "角色手部与道具的持有人或手别不符")
            if prop != "none":
                if prop in claims and claims[prop][0] != owner:
                    conflict("CT6", claims[prop][1], key, f"{prop} 同时出现在不同持有人手中")
                claims[prop] = owner, key
            occupy(owner, hand, prop, key)

        for prop, key in dict.fromkeys(hands.values()):
            count = f"prop.{prop}.count"
            if count in global_state and global_state[count][0] == "0":
                conflict("CT6", count, key, f"{prop}数量为零却仍在手中")

    if any(k.endswith((".screen", ".gaze", ".gaze_direction")) for k in changed):
        for key, (target, _) in space.items():
            if not key.endswith(".gaze"):
                continue
            entity = key.rsplit(".", 1)[0]
            source, dest = entity + ".screen", f"character.{target}.screen"
            gaze = entity + ".gaze_direction"
            if not all(k in space for k in (source, dest, gaze)):
                continue
            rank = ENUM["screen"]
            delta = rank.index(space[dest][0]) - rank.index(space[source][0])
            direction = space[gaze][0]
            if (delta > 0 and direction == "left") or (delta < 0 and direction == "right"):
                conflict("CT7", dest, gaze, f"{entity} 在 {space[source][0]}，看向 {target} 的方向相反",
                         (source, key))
    return findings


def _replay(shots, findings):
    tracks, scenes = {}, {}
    intentional = []
    for row in shots:
        label, track = _label(row), row.get("track", "main")
        persistent = tracks.setdefault(track, {})
        space = scenes.setdefault((track, row["scene"]), {})
        entry, end = row["entry"], row["exit"]
        if row["scene"] == "待填" or not entry or not end:
            findings.append(_finding("CT1", f"{label} 场景或状态未填完",
                                     "填写真实 scene，并按首尾可用帧记录至少一个状态字段", shot=label))
        if entry.keys() != end.keys():
            fields = sorted(entry.keys() ^ end.keys())
            findings.append(_finding("CT2", f"{label} 入口和出口字段不齐：{'、'.join(fields)}",
                                     "同一镜首尾记录相同字段，未变化也保留原值", shot=label, fields=fields))
        seen = set()

        for section, state, reason_key in (("entry", entry, "jumps"), ("exit", end, "events")):
            reasons = row.get(reason_key, {})
            consumed = set()
            for key, value in sorted(state.items()):
                if key.endswith((".holder", ".hand")):
                    other = key.rsplit(".", 1)[0] + (".hand" if key.endswith(".holder") else ".holder")
                    if other not in state:
                        findings.append(_finding("CT2", f"{label} {section} {key} 缺少 {other}",
                                                 "同时写持有人和手别。已放下时均写 none",
                                                 shot=label, fields=[key, other]))
                scope = persistent if _persistent(key) else space
                prior = scope.get(key)
                if prior and value != prior[0] and (section == "entry" or key in entry):
                    before, origin = prior
                    change = {"previous": origin, "shot": label, "field": key,
                              "before": before, "after": value}
                    if key in reasons:
                        consumed.add(key)
                        if section == "entry":
                            intentional.append({**change, "reason": reasons[key]})
                    else:
                        seam = section == "entry"
                        fix = ("对齐上一可用尾帧。确为故意跳变时在 jumps 单独说明此字段的剪辑意图"
                               if seam else "补足可见动作，在 events 说明此字段的变化原因，或修正出口状态")
                        findings.append(_finding("CT3" if seam else "CT4",
                                                 f"{origin} → {label} {section} {key}：{before} → {value}",
                                                 fix, **change))
                scope[key] = value, label
            for key in sorted(reasons.keys() - consumed):
                findings.append(_finding("CT5", f"{label} {reason_key}.{key} 无对应变化",
                                         "核对字段拼写和前后状态，移除无效理由", shot=label, field=key))
            findings.extend(_physical(persistent, space, state, seen, label, section))
    return intentional


FIELD_NAMES = {
    "identity": "身份", "outfit": "服饰", "hair": "发型", "makeup": "妆容", "injury": "伤势",
    "condition": "身体状态", "voice": "声音", "goal": "目标", "left_hand": "左手", "right_hand": "右手",
    "state": "状态", "count": "数量", "position": "位置", "screen": "画面位置", "facing": "朝向",
    "gaze": "视线落点", "gaze_direction": "视线方向", "pose": "姿态", "action": "动作",
    "distance": "距离", "expression": "表情", "time": "时间", "weather": "天气", "light": "光线",
    "door": "门", "window": "窗", "lamp": "灯", "background": "背景", "layout": "布局",
    "axis": "轴线", "side": "机位侧", "framing": "景别", "move": "运镜", "focus": "焦点",
    "source": "声源", "ambience": "环境音", "dialogue": "台词", "music": "音乐",
}


def _describe(state):
    clauses = []
    for key, value in state.items():
        *parts, field = key.split(".")
        subject = parts[1] if len(parts) == 2 else ""
        if field == "hand":
            continue  # 已核对 holder/hand 配对，在 holder 处合为一个动作。
        if field == "holder":
            hand = state[f"prop.{subject}.hand"]
            if hand == "none":
                clauses.append(f"{subject}无人持握")
            else:
                side = {"left": "左手", "right": "右手", "both": "双手"}[hand]
                clauses.append(f"{value}{side}持{subject}")
            continue
        if field in ("screen", "gaze_direction"):
            value = {"left": "左侧", "center": "中间", "right": "右侧",
                     "front": "前方", "back": "后方"}[value]
        elif field in ("left_hand", "right_hand"):
            if f"prop.{value}.holder" in state:
                continue  # 已从同一道具的持有人和手别合并，避免重复叙述。
            value = "空着" if value == "none" else "持" + value
        clauses.append(f"{subject}{FIELD_NAMES[field]}{value}")
    return "，".join(clauses)


def _brief(shots, row):
    """只整理本镜明示的状态。建议独立于 findings，不登记任何审片结果。"""
    if __package__:
        from .model_profiles import REPAIRS
    else:
        from model_profiles import REPAIRS
    track = row.get("track", "main")
    selected = {"unit": row["unit"], "shot": row["shot"], "scene": row["scene"], "track": track,
                **{k: row.get(k, {}) for k in SECTIONS}}
    matched = set()
    for prior in shots:
        if prior is row:
            break
        if track == prior.get("track", "main"):
            matched.update(k for k in row["entry"].keys() & prior["exit"].keys()
                           if _persistent(k) or row["scene"] == prior["scene"])
    by_field = {"F01": {"identity", "hair", "makeup"}, "F02": {"outfit"}, "F05": {"action", "pose"},
                "F10": {"move"}, "F12": {"holder", "count"}, "F19": {"hand", "left_hand", "right_hand"},
                "F20": {"screen", "gaze", "gaze_direction", "axis", "side", "facing"}}
    checks = {code: {k for k in row["entry"] if k.rsplit(".", 1)[1] in fields}
              for code, fields in by_field.items()}
    checks["F11"] = matched
    selected["suggested_checks"] = [{"symptom": code, "fields": sorted(keys), "check": REPAIRS[code][1]}
                                     for code, keys in sorted(checks.items()) if keys]
    lines = []
    for section, title in (("jumps", "允许跳变"), ("entry", "首帧"), ("events", "动作"), ("exit", "尾帧")):
        values = selected[section]
        if values:
            words = _describe(values) if section in ("entry", "exit") else "，".join(dict.fromkeys(values.values()))
            lines.append(f"{title}　{words}")
    selected["text"] = "\n".join(lines)
    return selected


def check(root, *, entity=None, track=None, unit=None, shot=None):
    findings, history, jumps = [], [], []
    count = 0
    selected = None
    ledger = NAME
    try:
        ledger = continuity_source.project_file(Path(root), NAME).relative_to(root).as_posix()
        data = load(root)
        count = len(data["shots"])
        findings.extend(continuity_source.check_sources(Path(root), data))
        jumps = _replay(data["shots"], findings)
        if unit is not None or shot is not None:
            selected = next((r for r in data["shots"] if (r["unit"], r["shot"]) == (unit, shot)), None)
            if not selected:
                findings.append(_finding("CT9", "未找到指定集与镜号", "核对 unit、shot 和镜号前导零"))
        if entity is not None:
            _entity(entity)
            if track is not None:
                _text(track, "track", identifier=True)
            for row in data["shots"]:
                branch = row.get("track", "main")
                if track is not None and track != branch:
                    continue
                record = {s: {k: v for k, v in row.get(s, {}).items() if k.startswith(entity + ".")}
                          for s in SECTIONS}
                if record["entry"] or record["exit"]:
                    history.append({"unit": row["unit"], "shot": row["shot"], "track": branch,
                                    "scene": row["scene"], **record})
            if not history:
                findings.append(_finding("CT8", "未找到该实体的出镜状态", "核对实体标识与 track"))
    except (ValueError, OSError, RuntimeError) as exc:
        msg = str(exc) if isinstance(exc, FormatError) else "无法读取连续性账，或字段格式不安全"
        findings.append(_finding("CT0", msg, "检查 _continuity.json 是否存在，并核对 UTF-8、版本与字段",
                                 line=getattr(exc, "lineno", 0)))
    for finding in findings:
        if finding["file"] == NAME:
            finding["file"] = ledger
    fail = sum(f["level"] == "FAIL" for f in findings)
    result = {"ok": not fail, "findings": findings, "intentional": jumps,
              "summary": {"total": len(findings), "fail": fail, "warn": len(findings) - fail,
                          "shots": count, "jumps": len(jumps)}}
    if entity is not None:
        result["history"] = history
    if selected and not fail:
        result["brief"] = _brief(data["shots"], selected)
    return result


def selftest():
    key = "character.林.outfit"
    first = {"unit": "第1集", "shot": "1", "scene": "A", "entry": {key: "白衣"},
             "events": {key: "换上外套"}, "exit": {key: "黑衣"}}
    cut = {**first, "shot": "2", "entry": {"scene.light": "暗"}, "events": {},
           "exit": {"scene.light": "暗"}}
    last = {**first, "unit": "第2集", "scene": "B", "exit": {key: "白衣"}, "events": {}}
    shots = validate({"version": 1, "shots": [first, cut, last]})["shots"]
    findings = []
    _replay(shots, findings)
    assert [f["rule"] for f in findings] == ["CT3"] and findings[0]["before"] == "黑衣"
    last["jumps"] = {key: "次日已换回白衣"}
    findings.clear()
    assert len(_replay(shots, findings)) == 1 and not findings
    print("continuity selftest PASS")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selftest", action="store_true")
    commands = parser.add_subparsers(dest="command")
    continuity_source.register_init(commands)
    for name, help_text in (("check", "核对全账连续性和分镜来源"), ("history", "核对全账并查看一个实体的沿革"),
                            ("brief", "全账通过后提取指定镜的写作要点")):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("root", type=Path)
        command.add_argument("--json", action="store_true")
        if name == "history":
            command.add_argument("--entity", required=True, help="如 character.顾寒、prop.短刃、camera")
            command.add_argument("--track", help="只显示指定叙事线的记录")
        if name == "brief":
            command.add_argument("--unit", required=True, help="如 第1集 或 本片")
            command.add_argument("--shot", required=True, help="镜号，保留前导零")
    args = parser.parse_args(argv)
    if args.selftest:
        return selftest()
    if not args.command:
        parser.print_help()
        return 2
    if args.command in ("init", "refresh"):
        try:
            result = (continuity_source.init if args.command == "init" else continuity_source.refresh)(args)
        except (ValueError, OSError, RuntimeError) as exc:
            message = str(exc) if type(exc) is ValueError else "无法读写连续性账本，核对格式、目录和权限"
            result = {"ok": False, "findings": [_finding("CS1", message, "复核分镜和台账，再执行本命令")]}
        result["summary"] = {"total": len(result["findings"]), "fail": int(not result["ok"]),
                             "warn": sum(f["level"] == "WARN" for f in result["findings"])}
    elif args.command == "brief":
        result = check(args.root, unit=args.unit, shot=args.shot)
    else:
        result = check(args.root, entity=getattr(args, "entity", None), track=getattr(args, "track", None))
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        if "brief" in result:
            item = result["brief"]
            print(f"{_label(item)} [{item['track']} / {item['scene']}]")
            print(item["text"])
            for suggestion in item["suggested_checks"]:
                print(f"建议复核 {suggestion['symptom']}　{suggestion['check']}")
        for row in result.get("history", []):
            print(f"{_label(row)} [{row['track']} / {row['scene']}]")
            for key in ("jumps", "entry", "events", "exit"):
                for field, value in row[key].items():
                    print(f"  {key} {field} = {value}")
        for f in result["findings"]:
            print(f"[{f['level']} {f['rule']}] {f['msg']}。{f['fix']}")
        if "updated" in result:
            print(f"{_label(result)} 更新来源指纹 {result['updated']} 镜")
        if "shots" in result["summary"]:
            s = result["summary"]
            print(f"核对 {s['shots']} 镜，明确跳变 {s['jumps']} 项，失败 {s['fail']} 项，警告 {s['warn']} 项")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
