"""四种原生会话模式进阶评测。真实联网要显式给 --live，默认不读取私有配置。"""

import argparse
import json
import os
from importlib import import_module
from pathlib import Path

from benchmarks.harness import team_modes
from benchmarks.harness.challenge_suite import LABELS, PATHS, make, series

TIME_LIMIT = 420
REQUEST_LIMIT = 65


def trial(seed, case, mode, destination, headers):
    challenge = make(case, seed)
    result = team_modes.run(
        mode, case, destination, headers, challenge=challenge, timeout=TIME_LIMIT, cap=REQUEST_LIMIT
    )
    return {**result, "seed": seed}


def matrix(out, authenticate, rounds=2, suite="all"):
    out.mkdir(parents=True, exist_ok=False)
    rows = []
    for seed, case, mode in series(rounds, suite):
        tag = f"r{seed}-{case}-{mode}"
        record = trial(seed, case, mode, out / tag, authenticate())
        rows.append(
            {
                k: record[k]
                for k in (
                    "seed",
                    "case",
                    "mode",
                    "stop",
                    "elapsed",
                    "usage",
                    "requests",
                    "transport_ok",
                    "mode_ok",
                    "ui_ok",
                    "score",
                    "passed",
                )
            }
        )
        team_modes._store(out / "results.json", rows)
        # 限额结束会断开仍在推流的 HTTP 响应。保留失败行，但继续下一道独立任务。
        if record["stop"] not in ("timeout", "request_limit") and (
            not record["transport_ok"] or record["stop"] not in ("idle", "permission")
        ):
            break
    return rows


def _headers():
    token = os.environ.get("DRIFOX_CODEBUDDY_ACCESS_TOKEN")
    if not token:
        raise SystemExit("需在环境中提供 CodeBuddy 临时访问凭据")
    return {
        **import_module("plugins.system-providers.providers.codebuddy")._EXTRA_HEADERS,
        "Authorization": f"Bearer {token}",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--live", action="store_true", required=True)
    opt = parser.add_mutually_exclusive_group(required=True)
    opt.add_argument("--mode", choices=PATHS)
    opt.add_argument("--matrix", action="store_true")
    parser.add_argument("--case", choices=(*LABELS, "regression", "project"))
    parser.add_argument("--suite", choices=("all", "core", "regression", "project"))
    parser.add_argument("--round", type=int, choices=(1, 2), default=None)
    parser.add_argument("--rounds", type=int, choices=(1, 2), default=None)
    args = parser.parse_args()
    if args.matrix:
        if args.case or args.round:
            parser.error("整组运行使用 --rounds、--suite")
        count = args.rounds or 2
        suite = args.suite or "all"
        records = matrix(args.out, _headers, count, suite)
        if len(records) != len(list(series(count, suite))):
            raise SystemExit(2)
    else:
        if args.rounds or args.suite or not args.case:
            parser.error("单项运行使用 --mode、--case 和可选的 --round")
        records = [trial(args.round or 1, args.case, args.mode, args.out, _headers())]
    print(json.dumps({"attempts": len(records), "passed": sum(r["passed"] for r in records)}))
    if not all(r["passed"] for r in records):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
