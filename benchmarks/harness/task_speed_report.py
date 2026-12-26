"""离线统计 task_speed 同模型、同任务、同随机种子的配对记录。"""

import argparse
import json
from collections import defaultdict
from pathlib import Path
from statistics import median

VERSIONS = ("baseline", "candidate")


def summarize(rows):
    by_key = defaultdict(dict)
    for row in rows:
        key = (row["model"], row["case"], row["seed"])
        version = row["version"]
        if version not in VERSIONS or version in by_key[key]:
            raise ValueError(f"版本无效或配对重复 {key} {version}")
        by_key[key][version] = row
    if not by_key:
        raise ValueError("缺少配对记录")
    results = {}
    for model in sorted({key[0] for key in by_key}):
        pairs = [pair for key, pair in by_key.items() if key[0] == model]
        timed = [pair for pair in pairs if all(pair.get(v, {}).get("seconds", 0) > 0 for v in VERSIONS)]
        measured = [
            pair
            for pair in pairs
            if all(
                pair.get(v, {}).get("metered") and pair[v]["tokens"] > 0 and pair[v]["seconds"] > 0 for v in VERSIONS
            )
        ]
        strict = [pair for pair in measured if all(pair[v]["passed"] for v in VERSIONS)]
        plain = [pair for pair in measured if all(pair[v]["without_plan_ok"] for v in VERSIONS)]
        # 独立检查工作区效果。只用于必须改动文件的任务，不计入严格成功。
        changes = [
            pair
            for pair in measured
            if pair["candidate"]["case"] in {"edit", "report", "patch", "shipping", "fix_method", "align"}
            and all(pair[v].get("files_ok") and pair[v].get("terminal") == "turn.completed" for v in VERSIONS)
        ]
        results[model] = {
            "scheduled_pairs": len(pairs),
            "strict_success": [sum(bool(pair.get(v, {}).get("passed")) for pair in pairs) for v in VERSIONS],
            "without_plan_success": [
                sum(bool(pair.get(v, {}).get("without_plan_ok")) for pair in pairs) for v in VERSIONS
            ],
            "timed_attempts": durations(timed),
            "timed_both_passed": durations([pair for pair in timed if all(pair[v]["passed"] for v in VERSIONS)]),
            "measured_attempts": metrics(measured),
            "both_passed": metrics(strict),
            "verified_file_changes": metrics(changes),
            "both_without_plan": metrics(plain),
            "all_cases_met_targets": len(strict) == len(pairs)
            and all(
                pair["candidate"]["tokens"] <= pair["baseline"]["tokens"] * 0.5
                and pair["candidate"]["seconds"] <= pair["baseline"]["seconds"] * 0.4
                for pair in pairs
            ),
        }
    return results


def durations(pairs):
    """供应商少返回一次用量时，耗时依然有效。绝不以 0 填充缺失的 token。"""
    if not pairs:
        return {"pairs": 0}
    base, candidate = [sum(pair[v]["seconds"] for pair in pairs) for v in VERSIONS]
    return {
        "pairs": len(pairs),
        "seconds": [round(base, 3), round(candidate, 3)],
        "reduction_pct": round(100 * (1 - candidate / base), 2),
    }


def metrics(pairs):
    if not pairs:
        return {"pairs": 0}
    out = {"pairs": len(pairs)}
    for v in VERSIONS:
        rows = [pair[v] for pair in pairs]
        times = [r["seconds"] for r in rows]
        out[v] = {
            "seconds": round(sum(times), 3),
            "median_seconds": round(median(times), 3),
            "tokens": sum(r["tokens"] for r in rows),
            "output_tokens": sum(r["output_tokens"] for r in rows),
            "requests": sum(len(r["requests"]) for r in rows),
            "blocked_calls": sum(name.startswith("blocked:") for r in rows for name in r["calls"]),
        }
    out["reduction_pct"] = {
        k: round(100 * (1 - out["candidate"][k] / out["baseline"][k]), 2)
        for k in ("seconds", "median_seconds", "tokens", "requests")
    }
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    args = parser.parse_args()
    records = (
        json.loads(line) for path in args.files for line in path.read_text(encoding="utf-8").splitlines() if line
    )
    print(json.dumps(summarize(records), indent=2, ensure_ascii=False))
