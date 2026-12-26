"""用同一份临时账本交替测两个版本的视觉门禁。基线只接受自己核对过的本地脚本。"""
import argparse
import hashlib
import json
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CURRENT = Path(__file__).resolve().parents[1] / "scripts" / "review_ledger.py"


def sample(root, shots, attempts, all_reviewed):
    sys.path.insert(0, str(CURRENT.parent))
    try:
        import generation_trace
        import manifest
    finally:
        sys.path.pop(0)

    events, reviews = [], []
    for index in range(shots):
        shot = f"S{index:04}"
        spec = {"model": "demo", "model_version": "1", "seed": index, "width": 960, "height": 544,
                "frames": 96, "fps": 24, "prompt": f"{shot}。" + "门帘掀起，茶碗落在桌角。" * 12}
        path = root / f"{shot}.json"
        path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        trace = generation_trace.capture(root, path.name)
        for n in range(1, attempts + 1):
            key = {"unit": "第1集", "shot": shot, "attempt": n}
            events.append({**key, "event": "submit", "model": trace["model"], "trace": trace,
                           "prompt_sha256": manifest.prompt_hash(trace["prompt"])})
            event = {**key, "event": "result", "status": "failed", "actual_credits": 1,
                     "input_sha256": trace["sha256"]}
            if all_reviewed or n == attempts:
                output = root / (f"{shot}.bin" if n == attempts else f"{shot}-v{n}.bin")
                output.write_bytes((shot.encode("ascii") + n.to_bytes(3, "big")) * 80)
                digest = hashlib.sha256(output.read_bytes()).hexdigest()
                event.update(status="success", artifact=output.name, artifact_sha256=digest)
                reviews.append({"shot": "第1集/" + shot, "verdict": "pass", "attempt": n,
                                "input_sha256": trace["sha256"], "artifact_sha256": digest, "file": output.name,
                                "symptoms": [], "checked": [], "line": "general", "usable_seconds": 3})
            events.append(event)
    for name, rows in [("_tasks.jsonl", events), ("_review_ledger.jsonl", reviews)]:
        (root / name).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def measure(script, root, shots, *, altered=False, memory=False):
    # 内存单测另起进程。只追踪已导入模块后 cmd_gate 的 Python 分配，不干扰 CLI 墙钟时间。
    if memory:
        command = ["-c", """
import pathlib, sys, tracemalloc, types
file = pathlib.Path(sys.argv[1])
sys.path.insert(0, str(file.parent))
import review_ledger
assert pathlib.Path(review_ledger.__file__).resolve() == file
tracemalloc.start()
code = review_ledger.cmd_gate(types.SimpleNamespace(project=sys.argv[2], allow_empty=False))
print(tracemalloc.get_traced_memory()[1])
raise SystemExit(code)
""", script, root]
    else:
        command = [script, "gate", root]
    start = time.perf_counter()
    result = subprocess.run([sys.executable, "-B", "-X", "utf8", *command], cwd=root, check=False,
                            capture_output=True, encoding="utf-8", timeout=180)
    elapsed = (time.perf_counter() - start) * 1000
    expected = "G04" if altered else f"通过：{shots}/{shots}"
    if result.returncode != int(altered) or expected not in result.stdout:
        raise RuntimeError(f"{script} 门禁结果不符：{result.stdout[-500:]} {result.stderr[-500:]}")
    return int(result.stdout.splitlines()[-1]) if memory else round(elapsed, 3)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True, help="基线 scripts/review_ledger.py")
    parser.add_argument("--shots", type=int, default=64)
    parser.add_argument("--attempts", type=int, default=8)
    parser.add_argument("--runs", type=int, default=7)
    parser.add_argument("--all-reviewed", action="store_true", help="为每次尝试保留独立产物和审片记录")
    args = parser.parse_args()
    baseline = args.baseline.resolve(strict=True)
    if baseline == CURRENT or baseline.name != CURRENT.name or min(args.shots, args.attempts, args.runs) < 1:
        parser.error("须指定另一版本的 review_ledger.py，镜数、尝试数、轮数须为正整数")
    versions = [("baseline", baseline), ("current", CURRENT)]
    samples = {name: [] for name, _ in versions}
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        sample(root, args.shots, args.attempts, args.all_reviewed)
        for i in range(args.runs + 1):
            for name, script in versions if i % 2 else reversed(versions):
                elapsed = measure(script, root, args.shots)
                if i:
                    samples[name].append(elapsed)
        peaks = {name: measure(script, root, args.shots, memory=True) for name, script in versions}
        (root / "S0000.bin").write_bytes(b"changed")
        for _, script in versions:
            measure(script, root, args.shots, altered=True)
        print(json.dumps({"shots": args.shots, "attempts": args.attempts, "runs": args.runs,
                          "task_events": args.shots * args.attempts * 2, "altered_rejected": True,
                          "review_events": args.shots * (args.attempts if args.all_reviewed else 1),
                          "median_ms": {k: statistics.median(v) for k, v in samples.items()},
                          "peak_python_bytes": peaks, "samples_ms": samples}, indent=2))


if __name__ == "__main__":
    main()
