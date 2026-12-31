"""按模型、种子和任务配对。保留限流、没有用量的中断以及双方未通过的样本。"""

import argparse
import json
import statistics
from pathlib import Path


def totals(rows):
    requests = [r for row in rows for r in row["requests"]]
    seconds = [r["elapsed_s"] for r in rows if "elapsed_s" in r]
    measured = bool(requests) and all(row.get("metered") for row in rows)
    return dict(
        turns=len(rows),
        passed=sum(r["passed"] for r in rows),
        results_ok=sum(bool(r.get("files_ok") and r.get("reply_ok")) for r in rows),
        requests=len(requests),
        input=sum(t["input"] for t in requests) if measured else None,
        output=sum(t["output"] for t in requests) if measured else None,
        retries=sum(len(t.get("http_429_wait_s", [])) for t in requests),
        wait_s=sum(sum(t.get("http_429_wait_s", [])) for t in requests),
        total_s=round(sum(seconds), 4) if len(seconds) == len(rows) else None,
        median_s=round(statistics.median(seconds), 4) if seconds else None,
        denied=sum(r.get("calls", []).count("denied") for r in rows),
        tools=sum(len(r.get("calls", [])) for r in rows),
    )


def summarize(samples) -> dict:
    samples = list(samples)
    reference = "benchmark-reference" if any(r["runtime"] == "benchmark-reference" for r in samples) else "builtin"
    pairs = {}
    others = []
    for row in samples:
        key = (row["model"], row["seed"], row["case"])
        driver = row["runtime"]
        if driver not in (reference, "fox-runtime"):
            raise ValueError(f"unknown runtime {driver}")
        if row.get("failure") or not row["metered"] or row.get("error"):
            others.append(row)
            continue
        if not row["requests"] or not all(t.get("input") and t.get("output") for t in row["requests"]):
            raise ValueError(f"missing usage {key}")
        required = pairs.setdefault(key, {})
        if driver in required:
            raise ValueError(f"duplicate result {key} {driver}")
        required[driver] = row
        if not all(t.get("model") == row["model"] for t in row["requests"]):
            raise ValueError(f"model changed {key}")
    matched = []
    for key, pair in pairs.items():
        if set(pair) != {reference, "fox-runtime"}:
            others.extend(pair.values())
            continue
        if len({r["requests"][0]["task_digest"] for r in pair.values()}) != 1:
            raise ValueError(f"prompt changed {key}")
        matched.append(pair)

    def group(selected):
        result = {}
        for driver, other in ((reference, "fox-runtime"), ("fox-runtime", reference)):
            result[driver] = totals([pair[driver] for pair in selected])
            result[driver]["faster"] = sum(pair[driver]["elapsed_s"] < pair[other]["elapsed_s"] for pair in selected)
        return result

    successful = [pair for pair in matched if all(r["passed"] for r in pair.values())]
    steady = [p for p in successful if not any(t.get("http_429_wait_s") for row in p.values() for t in row["requests"])]
    return dict(
        paired=group(matched),
        both_passed=group(successful),
        both_passed_without_rate_limits=group(steady),
        unpaired=[
            (
                r["seed"],
                r["case"],
                r["runtime"],
                r.get("failure") or r.get("error") or ("unmatched" if r["metered"] else "missing_usage"),
            )
            for r in others
        ],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    args = parser.parse_args()
    print(json.dumps(summarize([json.loads(line) for line in args.data.read_text().splitlines()]), indent=2))
