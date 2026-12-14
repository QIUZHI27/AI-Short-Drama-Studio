"""临时复制示例，比较同一作品的串行、并行或指定基线版本检查。"""
import argparse
import json
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def make_sample(root, episodes):
    shutil.copytree(ROOT / "examples/demo-v3", root)
    for number in range(2, episodes + 1):
        for base in ("04_剧本", "07_分镜"):
            folder = root / base / f"第{number}集"
            shutil.copytree(root / base / "第1集", folder)
        script = root / "04_剧本" / f"第{number}集" / "剧本.md"
        text = script.read_text(encoding="utf-8")
        text = text.replace("第1集", f"第{number}集").replace("第 1 集", f"第 {number} 集")
        script.write_text(text, encoding="utf-8")
    cfg = root / "studio.json"
    data = json.loads(cfg.read_text(encoding="utf-8"))
    data["episodes"] = episodes
    cfg.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def measure(script, root, jobs):
    start = time.perf_counter()
    cp = subprocess.run([sys.executable, str(script), "check", str(root), "--jobs", str(jobs), "--json"],
                        capture_output=True, encoding="utf-8", timeout=180)
    elapsed = time.perf_counter() - start
    if cp.returncode:
        raise RuntimeError(f"{script} 退出 {cp.returncode}，{cp.stderr[-500:]} {cp.stdout[-500:]}")
    return elapsed, json.loads(cp.stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--episodes", type=int, default=8)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--jobs", type=int, choices=range(1, 9), default=4)
    parser.add_argument("--baseline", type=Path, help="可信旧版 studio.py，默认与当前串行模式比较")
    args = parser.parse_args()
    if min(args.episodes, args.runs) < 1:
        parser.error("集数和轮数须为正数")
    current = ROOT / "scripts/studio.py"
    versions = [(args.baseline or current, args.jobs if args.baseline else 1), (current, args.jobs)]
    samples = [[], []]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "多集演示"
        make_sample(root, args.episodes)
        reference = None
        for i in range(args.runs + 1):
            for j in (0, 1) if i % 2 else (1, 0):
                script, jobs = versions[j]
                elapsed, report = measure(script, root, jobs)
                if reference is None:
                    reference = report
                if report != reference or not report["ok"] or report["summary"]["total"] != args.episodes * 2 + 1:
                    raise RuntimeError("两组检查结果不同或检查缺项，停止性能比较")
                if i:  # 第 0 轮只预热
                    samples[j].append(elapsed)
    base, new = map(statistics.median, samples)
    print(json.dumps({"episodes": args.episodes, "checks": reference["summary"]["total"],
                      "runs": args.runs, "baseline_jobs": versions[0][1], "jobs": args.jobs,
                      "baseline_seconds": round(base, 4), "current_seconds": round(new, 4),
                      "reduction_percent": round((1 - new / base) * 100, 1)}, indent=2))


if __name__ == "__main__":
    main()
