# -*- coding: utf-8 -*-
"""契约检查：退出码语义 + --json 可解析性。把 references/cli-contract.md 的约定变成机检。

两条不变量：
  I1 无参调用必须 exit 2（不是 0）——否则 agent 会把「没检查」当「检查通过」
  I2 exit 0/1 时 --json 输出必须能被 json.loads 解析；exit 2 是用法错，不要求 JSON

用法：
  python scripts/check_contract.py                      # 对真实仓库跑
  python scripts/check_contract.py --json
  python scripts/check_contract.py --selftest

退出码：0 全部满足 / 1 有违例 / 2 用法或文件错误
"""
import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

if __package__:
    from .state_io import strict_json
else:
    from state_io import strict_json

# I1：这些脚本无参时必须 exit 2
NOARG_MUST_BE_2 = [
    "check_scene_plates", "gen_scene_sheet", "validate_storyboard", "check_refs",
    "check_script", "lint_prompt", "estimate_cost", "check_seams", "qa_batch",
    "short_plan", "studio", "task_ledger", "manifest", "review_ledger",
    "impact_graph", "measure_ref", "novel_index", "prompt_eval", "generation_trace", "blind_review",
    "continuity", "prompt_compiler", "media_qc", "commerce", "versions",
]

DEMO = "examples/demo-v3"

# 在独立的临时项目串行执行。每项依次指定操作、参数、回执序号和是否重放。
WRITE_CASES = {
    "ledger submit": ("submit", ["--request-id", "A1"], 1, False),
    "ledger replay": ("submit", ["--request-id", "A1"], 1, True),
    "ledger replace": ("submit", ["--request-id", "A2", "--force"], 2, False),
    "ledger settle": ("settle", ["--request-id", "S1", "--attempt", "1",
                                 "--status", "cancelled", "--actual-credits", "0.5"], 1, False),
    "ledger result": ("result", ["--request-id", "R2", "--attempt", "2",
                                 "--status", "failed", "--actual-credits", "2"], 2, False),
    "ledger retry": ("submit", ["--request-id", "A3"], 3, False),
    "ledger cancel": ("cancel", ["--request-id", "C3", "--attempt", "3"], 3, False),
}

# I2：这些调用在 exit 0/1 时必须输出可解析 JSON
JSON_CALLS = [
    ("commerce wrong profile", ["commerce.py", "check", DEMO, "--stage", "release", "--json"]),
    ("studio status", ["studio.py", "status", DEMO, "--json"]),
    ("studio files", ["studio.py", "files", DEMO, "--json"]),
    ("versions deliver without submission", ["versions.py", "deliver", "{sample}/04_分镜", "--json"]),
    ("studio prepare", ["studio.py", "prepare", "{sample}/intake", "--form", "short", "--json"]),
    ("studio intake", ["studio.py", "prepare", "{sample}/intake", "--form", "short",
                      "--materials", "none", "--target", "30", "--json"]),
    ("studio archive", ["studio.py", "archive", DEMO, "--project", "--json"]),
    ("studio check", ["studio.py", "check", DEMO, "--json"]),
    ("validate_storyboard",
     ["validate_storyboard.py", f"{DEMO}/07_分镜/第1集/sb.json", "--json", "--no-log"]),
    ("check_refs", ["check_refs.py", DEMO, "--json"]),
    ("check_script", ["check_script.py", DEMO, "--json"]),
    ("lint_prompt table", ["lint_prompt.py", "--table", "{sample}/脚本.md", "--json"]),
    ("short_plan script", ["short_plan.py", "--script", "{sample}/脚本.md", "--target", "3", "--json"]),
    ("short_plan budget", ["short_plan.py", "--target", "60", "--json"]),
    ("estimate_cost", ["estimate_cost.py", DEMO, "--json"]),
    ("task_ledger", ["task_ledger.py", "report", DEMO, "--json"]),
    ("task_ledger recover", ["task_ledger.py", "recover", DEMO, "--json"]),
    ("impact_graph", ["impact_graph.py", "query", "{sample}", "--asset", "@顾寒", "--json"]),
    ("manifest verify", ["manifest.py", "verify", "{sample}", "--json"]),
    ("prompt_eval run", ["prompt_eval.py", "run", "{sample}/eval.json", "--json"]),
    ("prompt_eval report", ["prompt_eval.py", "report", "{sample}", "--json"]),
    ("prompt_eval calibrate", ["prompt_eval.py", "calibrate", "{sample}", "--json"]),
    ("prompt_eval catalog", ["prompt_eval.py", "catalog", "--symptom", "F19", "--json"]),
    ("prompt_eval strategies", ["prompt_eval.py", "strategies", "{sample}", "--json"]),
    ("continuity check", ["continuity.py", "check", "{sample}", "--json"]),
    ("continuity history", ["continuity.py", "history", "{sample}", "--entity", "camera", "--json"]),
    ("continuity brief", ["continuity.py", "brief", "{sample}", "--unit", "本片", "--shot", "1", "--json"]),
    ("prompt_compiler compile", ["prompt_compiler.py", "compile", "{sample}", "--intent", "intent.json",
                                 "--target", "target.json", "--json"]),
    ("media_qc inspect", ["media_qc.py", "inspect", "{sample}", "--video", "absent.mp4", "--json"]),
    ("media_qc verify", ["media_qc.py", "verify", "{sample}", "--report-id", "0" * 64, "--json"]),
    ("blind_review report", ["blind_review.py", "report", "{sample}", "--json"]),
    ("studio incremental", ["studio.py", "check", "{sample}", "--incremental", "--json"]),
    ("generation_trace verify", ["generation_trace.py", "verify", "{sample}", "--json"]),
    ("generation_trace preview", ["generation_trace.py", "preview", "{sample}",
                                  "--input-spec", "spec.json", "--json"]),
    ("generation_trace profile", ["generation_trace.py", "preview", "{sample}",
                                  "--input-spec", "wan.json", "--symptom", "F19", "--use-feedback", "--json"]),
    *((name, ["task_ledger.py", cmd, "{sample}/ledger", "--unit", "本片", "--shot", "A", *flags, "--json"])
      for name, (cmd, flags, _, _) in WRITE_CASES.items()),
    ("ledger totals", ["task_ledger.py", "report", "{sample}/ledger", "--json"]),
    ("review empty", ["review_ledger.py", "gate", "{sample}/ledger", "--json"]),
    ("studio review", ["studio.py", "check", "{sample}/ledger", "--require-review", "--json"]),
]


def run(cmd, cwd):
    try:
        cp = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=180)
        return cp.returncode, cp.stdout or "", cp.stderr or ""
    except (OSError, subprocess.TimeoutExpired) as e:
        return -1, "", str(e)


def check_repo(root):
    out = []

    def add(level, rule, msg, fix=""):
        out.append({"level": level, "rule": rule, "msg": msg, "fix": fix})

    # I1 无参退出码
    for name in NOARG_MUST_BE_2:
        p = root / "scripts" / f"{name}.py"
        if not p.is_file():
            add("FAIL", "I1", f"{name}.py 不存在", "确认脚本清单与 check_contract.py 同步")
            continue
        rc, _, _ = run([sys.executable, str(p)], root)
        if rc != 2:
            add("FAIL", "I1", f"{name}.py 无参 exit={rc}（应为 2）",
                "无参路径改成 return 2，且入口用 sys.exit(main()) 取返回值")

    # 每次为索引查询与空清单建立隔离样本，避免因缺文件 exit 2 而跳过契约。
    with tempfile.TemporaryDirectory(prefix="cli_contract_") as tmp:
        sample = Path(tmp)
        (sample / "ledger").mkdir()
        (sample / "_impact.json").write_text('{"assets": {}, "scenes": {}}', encoding="utf-8")
        (sample / "_manifest.json").write_text('{"shots": []}', encoding="utf-8")
        (sample / "_continuity.json").write_text(json.dumps({
            "version": 1, "shots": [{"unit": "本片", "shot": "1", "scene": "茶棚",
                                    "entry": {"camera.axis": "北侧"}, "exit": {"camera.axis": "北侧"}}]}),
            encoding="utf-8")
        (sample / "spec.json").write_text(json.dumps({
            "model": "demo", "model_version": "1", "width": 960, "height": 544,
            "frames": 48, "fps": 24, "seed": 42, "prompt": "灯影擦过门闩。"}), encoding="utf-8")
        (sample / "intent.json").write_text(json.dumps({
            "version": 1, "language": "zh", "subject": "林舟右手抬起。", "scene": "门厅。",
            "camera": "固定近景。", "beats": [{"action": "指尖贴住门闩。"}]}), encoding="utf-8")
        (sample / "target.json").write_text(json.dumps({
            "model": "Seedance", "model_version": "2.5", "width": 1280, "height": 720, "seed": 5,
            "frames": 96, "fps": 24, "parameters": {"mode": "t2v"}}), encoding="utf-8")
        (sample / "wan.json").write_text(json.dumps({
            "model": "Wan2.1", "model_version": "2.1", "width": 832, "height": 480,
            "frames": 81, "fps": 16, "seed": 42, "prompt": "手掌贴住门闩。",
            "parameters": {"task": "t2v-1.3B", "size": "832*480"}}), encoding="utf-8")
        (sample / "eval.json").write_text(json.dumps({
            "schema": 1, "source": "synthetic", "groups": [{
                "shot": "茶棚/1", "line": "general", "split": "develop",
                "before": {"text": "电影感。", "expected": ["L01"]},
                "after": {"text": "灯影擦过门闩。", "expected": []}}]}), encoding="utf-8")
        (sample / "脚本.md").write_text(
            "## 钩子\n茶碗为什么在动？\n## 分镜表\n| 时间 | 画面 |\n|---|---|\n| 0-3s | 碗沿贴住桌面。 |\n",
            encoding="utf-8")
        for label, parts in JSON_CALLS:
            script = root / "scripts" / parts[0]
            if not script.is_file():
                add("FAIL", "I2", f"{label}: {parts[0]} 不存在", "同步脚本清单")
                continue
            args = [part.replace("{sample}", tmp) for part in parts[1:]]
            rc, stdout, _ = run([sys.executable, str(script)] + args, root)
            if rc == 2 and not (root / DEMO).is_dir() and any(DEMO in arg for arg in args):
                continue  # 安装包不携带仓库示例
            if rc not in (0, 1):
                add("FAIL", "I2", f"{label}: 样本未执行完成，exit={rc}", "核对命令参数和样本目录")
                continue
            try:
                payload = strict_json(stdout)
            except (ValueError, RecursionError):
                add("FAIL", "I2", f"{label}: exit={rc} 但输出不可解析为 JSON",
                    "给该脚本的 --json 分支补结构化输出，或把早期 return 包进 JSON")
                continue
            if label == "studio prepare" and (rc or not isinstance(payload, dict)
                    or payload.get("next_step") != "await_materials" or "init" in payload
                    or not payload.get("guide") or not (sample / "intake/01_资产/脚本资料").is_dir()
                    or any(p.is_file() for p in (sample / "intake").rglob("*"))):
                add("FAIL", "I2", "首次准备未建好投放区或提前写了文件", "核对 prepare 与 init 的职责")
            if label == "studio intake" and (rc or not isinstance(payload, dict)
                    or payload.get("next_step") != "verify_materials" or not payload.get("intake_id")
                    or payload["intake_id"] not in payload.get("init", []) or payload.get("issues") != []
                    or any(p.is_file() for p in (sample / "intake").rglob("*"))):
                add("FAIL", "I2", "核对收件时缺少建档版本或提前写了文件", "核对 prepare 的确认流程")
            if label == "studio archive" and (rc or not isinstance(payload, dict)
                    or payload.get("state") != "preview" or payload.get("moves") != []
                    or payload.get("in_place") is not True or payload.get("applied") is not False):
                add("FAIL", "I2", "整项目预览改变了文件位置或状态异常", "核对封存预览")
            if label == "studio files" and (rc or not isinstance(payload, dict)
                    or payload.get("ok") is not True or payload.get("applied") is not False
                    or not all(isinstance(payload.get(k), list) for k in ("moves", "review", "duplicates", "conflicts", "misplaced"))
                    or not any(isinstance(row, dict) and row.get("path") == "studio.json"
                               and row.get("target") == "02_项目文档/studio.json" for row in payload["review"])):
                add("FAIL", "I2", "示例盘点缺少根目录旧配置或预览状态异常", "核对文件管理的 JSON 契约")
            if label in WRITE_CASES:
                event, flags, attempt, replay = WRITE_CASES[label]
                if (rc or not isinstance(payload, dict) or payload.get("ok") is not True
                        or payload.get("event") != event or payload.get("request_id") != flags[1]
                        or type(payload.get("attempt")) is not int or payload["attempt"] != attempt
                        or payload.get("replayed") is not replay or payload.get("appended") is not (not replay)):
                    add("FAIL", "I2", f"{label} 回执错误", "核对请求号、写入标记和尝试序号")
            if label == "ledger totals" and (rc or not isinstance(payload, dict)
                    or payload.get("total_credits") != 2.5 or payload.get("unsettled_superseded") != 0
                    or payload.get("pending") != 0 or payload.get("bad_lines") != 0):
                add("FAIL", "I2", "旧任务核销或重放后账目不符", "核对终态及累计费用")
            if label in ("review empty", "studio review"):
                rows = payload.get("results") if label == "studio review" and isinstance(payload, dict) else [payload]
                if (rc != 1 or not isinstance(payload, dict) or payload.get("ok") is not False
                        or not isinstance(rows, list) or not any(
                            isinstance(row, dict) and row.get("ok") is False and isinstance(row.get("findings"), list)
                            and any(isinstance(f, dict) and f.get("rule") == "R01" for f in row["findings"])
                            for row in rows)):
                    add("FAIL", "I2", f"{label} 空项目未正确阻止放行", "核对视觉验收条件与退出码")
            if label == "prompt_eval calibrate" and (rc != 1 or not isinstance(payload, dict)
                                                     or payload.get("by_split") != {}):
                add("FAIL", "I2", "无实际审片时不能发布校准分组指标", "检查空样本分支")
            if label == "prompt_eval strategies" and (rc != 1 or not isinstance(payload, dict)
                                                      or payload.get("strategies") != []):
                add("FAIL", "I2", "无策略证据时不得给出候选", "核对空台账分支")
            if label == "prompt_eval catalog" and (rc or not isinstance(payload, dict)
                                                   or not payload.get("strategies")):
                add("FAIL", "I2", "F19 未列出修订策略", "核对策略目录")
            if label.startswith("media_qc ") and (rc != 1 or not isinstance(payload, dict)
                    or payload.get("ok") is not False or not payload.get("findings")):
                add("FAIL", "I2", "缺少原片或报告时应明确失败", "检查实片质检缺件路径")
            if label == "prompt_compiler compile" and (rc or not isinstance(payload, dict)
                    or payload.get("written") is not False or not payload.get("segments") or "spec" in payload):
                add("FAIL", "I2", "编译预览应返回来源且隐藏正文", "检查输出选项")
            if label.startswith("continuity ") and (rc or not isinstance(payload, dict)
                    or payload.get("ok") is not True or payload.get("summary", {}).get("shots") != 1
                    or (label == "continuity history" and len(payload.get("history", [])) != 1)
                    or (label == "continuity brief" and not payload.get("brief", {}).get("text"))):
                add("FAIL", "I2", "单镜连续性样例未通过", "核对手工台账、状态回放和实体查询")
            if label == "generation_trace profile" and (rc or not isinstance(payload, dict)
                    or payload.get("profile") != "wan2.1" or not payload.get("repairs")
                    or payload.get("feedback", {}).get("status") != "unavailable"):
                add("FAIL", "I2", "生成预检未提供模型档案或修复建议", "检查模型匹配与症状编码")
            if label in ("lint_prompt table", "short_plan script"):
                count = "prompts_checked" if label == "lint_prompt table" else "segments"
                if (rc != 0 or not isinstance(payload, dict) or payload.get("ok") is not True
                        or payload.get(count) != 1 or payload.get("findings") != []):
                    add("FAIL", "I2", f"{label}: 单镜样例未被正确检查", "核对表头、镜数和诊断输出")

    return out


def summarize(findings):
    fails = [x for x in findings if x["level"] == "FAIL"]
    return {"total": len(findings), "fail": len(fails),
            "warn": len(findings) - len(fails)}


def main():
    ap = argparse.ArgumentParser(description="契约检查：退出码 + JSON 可解析性")
    ap.add_argument("root", nargs="?", help="技能目录（默认脚本上级）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()

    if args.selftest:
        return selftest()
    root = Path(args.root).resolve() if args.root else Path(__file__).resolve().parent.parent
    if not (root / "scripts").is_dir():
        print(f"不是技能目录（缺 scripts/）：{root}")
        return 2

    findings = check_repo(root)
    res = {"root": str(root), "ok": not findings, "findings": findings,
           "summary": summarize(findings)}
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"契约检查：{root}")
        print(f"  I1 无参必须 exit 2：{len(NOARG_MUST_BE_2)} 个脚本")
        print(f"  I2 JSON 可解析（exit 0/1）：{len(JSON_CALLS)} 处调用")
        print()
        for f in findings:
            print(f"[{f['level']}] {f['rule']} {f['msg']}")
            if f["fix"]:
                print(f"        修法：{f['fix']}")
        s = res["summary"]
        print(f"\n结果：{'PASS' if res['ok'] else 'FAIL'}（{s['fail']} FAIL）")
    return 0 if res["ok"] else 1


def selftest():
    import shutil
    tmp = Path(tempfile.mkdtemp(prefix="contract_"))
    try:
        scripts = tmp / "scripts"
        scripts.mkdir()
        # 合规脚本：无参 exit 2，带 --json 输出可解析
        (scripts / "good.py").write_text(
            'import argparse, json, sys\n'
            'ap = argparse.ArgumentParser()\n'
            'ap.add_argument("x", nargs="?")\n'
            'ap.add_argument("--json", action="store_true")\n'
            'a = ap.parse_args()\n'
            'if not a.x:\n'
            '    ap.print_help(); sys.exit(2)\n'
            'print(json.dumps({"ok": True}))\n', encoding="utf-8")
        # 假绿脚本：无参 exit 0
        (scripts / "fakegreen.py").write_text(
            'import sys\nsys.exit(0)\n', encoding="utf-8")
        (scripts / "duplicate.py").write_text(
            """print('{"ok":false,"ok":true}')\n""", encoding="utf-8")

        # 直接调 check_repo 的 I1 部分（用临时清单）
        old1, old2 = NOARG_MUST_BE_2[:], JSON_CALLS[:]
        try:
            NOARG_MUST_BE_2[:] = ["good", "fakegreen"]
            JSON_CALLS[:] = [("valid", ["good.py", "case", "--json"]),
                             ("ambiguous", ["duplicate.py", "--json"]),
                             ("ledger submit", ["good.py", "case", "--json"])]
            fs = check_repo(tmp)
            assert any(x["rule"] == "I1" and "fakegreen" in x["msg"] for x in fs), fs
            assert any(x["rule"] == "I2" and "ambiguous" in x["msg"] for x in fs), fs
            assert any(x["rule"] == "I2" and "ledger submit" in x["msg"] for x in fs), fs
            assert len(fs) == 3, fs
        finally:
            NOARG_MUST_BE_2[:] = old1
            JSON_CALLS[:] = old2

        print("selftest PASS（I1 假绿、I2 重复键和缺项回执均被检出，合规脚本通过）")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
