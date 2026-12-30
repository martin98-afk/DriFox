"""运行三个独立进程，轮换先后顺序，用逐笔结果和分组校验和核对三种实现。"""

import argparse
import importlib.metadata
import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[1]


def measure(mode, reference):
    command = (
        ["node", str(HERE / "cordis_run.mjs"), str(reference)]
        if mode == "cordis"
        else [sys.executable, "-B", str(HERE / "zero_run.py"), mode]
    )
    start = time.perf_counter_ns()
    with subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        text=True,
        cwd=HERE,
        env={**os.environ, "PYTHONPATH": str(PROJECT / "drifox-zero")},
    ) as child:
        assert child.stdout is not None
        first = child.stdout.readline()
        elapsed = (time.perf_counter_ns() - start) / 1e6
        if first.strip() != "ready":
            raise RuntimeError(f"{mode} 未能完成首笔交易")
        try:
            stdout, _ = child.communicate(timeout=45)
        except subprocess.TimeoutExpired:
            child.kill()
            raise
        if child.returncode:
            raise RuntimeError(f"{mode} 测试失败")
        record = json.loads(stdout)
        record["startup_ms"] = elapsed
        return record


def compare(runs, ref):
    modes = ["zero_py", "zero_js", "cordis"]
    records = {key: [] for key in modes}
    checks = {}
    for _ in range(runs):
        for mode in modes:
            record = measure(mode, ref)
            for column in ("checksum", "promo", "sums"):
                actual = record.pop(column)
                if checks.setdefault(column, actual) != actual:
                    raise ValueError(f"{mode} 在 {column} 的订单金额不同")
            records[mode].append(record)
        modes = modes[1:] + modes[:1]
    result = {}
    for mode, group in records.items():
        fields = ["direct", "bound", "lookup", "leaf_direct", "leaf_bound", "swap_us"]
        row = {key: round(median(median(run[key]) for run in group), 3) for key in fields}
        row["startup_ms"] = round(median(run["startup_ms"] for run in group), 3)
        row["bound_ratio"] = round(median(median(run["bound"]) / median(run["direct"]) for run in group), 3)
        row["leaf_ratio"] = round(median(median(run["leaf_bound"]) / median(run["leaf_direct"]) for run in group), 3)
        row["old_handle_callable"] = all(run["saved_callable"] for run in group)
        result[mode] = row
    return {
        "node": subprocess.check_output(["node", "-v"], text=True).strip(),
        "python": platform.python_version(),
        "quickjs_ng": importlib.metadata.version("quickjs-ng"),
        "cordis": records["cordis"][0]["version"],
        "machine": platform.machine(),
        "units": "ns/call except startup_ms and swap_us. Medians of independent run medians.",
        "runs": runs,
        "summary": result,
        "verified_outputs": checks,
        "records": records,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cordis-project", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--runs", type=int, default=5)
    options = parser.parse_args()
    if options.runs <= 0:
        parser.error("--runs 必须是正整数")
    data = compare(options.runs, options.cordis_project.resolve())
    if options.output:
        sys.path.insert(0, str(PROJECT))
        from tools.eol_guard import write_text_keep_eol

        write_text_keep_eol(options.output, json.dumps(data, indent=2) + "\n")
    print(json.dumps(data["summary"], indent=2))
