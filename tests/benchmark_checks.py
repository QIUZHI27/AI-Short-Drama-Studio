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


def measure(script, root, jobs, *, incremental=False):
    options = ["--incremental"] if incremental else []
    start = time.perf_counter()
    cp = subprocess.run([sys.executable, str(script), "check", str(root), "--jobs", str(jobs), "--json", *options],
                        capture_output=True, encoding="utf-8", timeout=180, check=False)
    elapsed = time.perf_counter() - start
    if cp.returncode:
        raise RuntimeError(f"{script} 退出 {cp.returncode}，{cp.stderr[-500:]} {cp.stdout[-500:]}")
    return elapsed, json.loads(cp.stdout)


def measure_incremental(script, args):
    """每次使用新项目。计时含进程启动、文件读取和结果序列化，完整比较检查回执。"""
    timings = {k: [] for k in ("full", "cold", "warm", "edited", "edited_full")}
    stats = {}
    for i in range(args.runs + 1):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "多集演示"
            make_sample(root, args.episodes)
            results = {}

            def run(label, root=root, results=results, measured=bool(i)):
                cached = label in ("cold", "warm", "edited")
                elapsed, report = measure(script, root, args.jobs, incremental=cached)
                if not report["ok"] or report["summary"]["total"] != args.episodes * 2 + 1:
                    raise RuntimeError("样例没有完成全部检查")
                if cached:
                    stats[label] = report.pop("cache")
                results[label] = report
                if measured:
                    timings[label].append(elapsed)

            for label in (("cold", "full", "warm") if i % 2 else ("full", "cold", "warm")):
                run(label)
            # 轮换首、中、末集，避免只估计最先进入检查队列的那一镜。
            episode = 1 + max(i - 1, 0) * (args.episodes - 1) // max(args.runs - 1, 1)
            board = root / "07_分镜" / f"第{episode}集" / "sb.json"
            data = json.loads(board.read_text(encoding="utf-8-sig"))
            data["shots"][0]["prompt_text"] += "。一滴雨从碗沿落下。"
            board.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            for label in (("edited", "edited_full") if i % 2 else ("edited_full", "edited")):
                run(label)
            if results["full"] != results["cold"] or results["full"] != results["warm"] or (
                    results["edited"] != results["edited_full"]):
                raise RuntimeError("增量和全量检查回执不同")
            if stats["cold"]["hits"] or not stats["warm"]["hits"] or not stats["edited"]["misses"]:
                raise RuntimeError("冷热缓存或单镜改稿未产生预期切换")
    medians = {name: round(statistics.median(values) * 1000, 2) for name, values in timings.items()}
    print(json.dumps({"episodes": args.episodes, "jobs": args.jobs, "runs": args.runs,
                      "median_ms": medians, "cache": stats}, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--episodes", type=int, default=8)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--jobs", type=int, choices=range(1, 9), default=4)
    parser.add_argument("--baseline", type=Path, help="可信旧版 studio.py，默认与当前串行模式比较")
    parser.add_argument("--incremental", action="store_true", help="对比全量、冷缓存、热缓存和单镜改稿")
    args = parser.parse_args()
    if min(args.episodes, args.runs) < 1:
        parser.error("集数和轮数须为正数")
    current = ROOT / "scripts/studio.py"
    if args.incremental:
        if args.baseline:
            parser.error("--incremental 只与同一版本的全量结果比较")
        measure_incremental(current, args)
        return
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
