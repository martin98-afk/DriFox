#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""汇总 harness 跑分结果：题集对比表 + 按难度分桶曲线。

只读 tmp/harness_runs/**/results.jsonl，不重跑。

用法::

    uv run python benchmarks/harness/report.py --glob "tmp/harness_runs/*exercism*"
    uv run python benchmarks/harness/report.py --runs runA runB --out tmp/harness_runs/report.md
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def load(run_dir: Path) -> tuple[dict, list[dict]]:
    meta = {}
    mp = run_dir / "meta.json"
    if mp.exists():
        meta = json.loads(mp.read_text(encoding="utf-8"))
    rows = []
    rp = run_dir / "results.jsonl"
    if rp.exists():
        for line in rp.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
    return meta, rows


def difficulty_bucket(tests: int) -> str:
    if tests <= 8:
        return "1-8 tests"
    if tests <= 20:
        return "9-20 tests"
    if tests <= 40:
        return "21-40 tests"
    return "40+ tests"


def count_tests(run_dir: Path, slug: str) -> int:
    hits = sorted((run_dir / slug).glob("*_test.py"))
    if not hits:
        return 0
    return hits[0].read_text(encoding="utf-8", errors="ignore").count("def test_")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", nargs="*", default=[])
    ap.add_argument("--glob", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--include-smoke", action="store_true", help="包含名字带 smoke 的跑次")
    args = ap.parse_args()

    dirs = [Path(r) for r in args.runs]
    if args.glob:
        dirs += [p.parent for p in ROOT.glob(f"{args.glob}/results.jsonl")]
    if not args.include_smoke:
        dirs = [d for d in dirs if "smoke" not in d.name]

    suites = []
    for d in dirs:
        meta, rows = load(d)
        if not rows:
            continue
        suites.append((d.name, meta, rows))

    if not suites:
        print("no results found")
        return 1

    lines: list[str] = ["# Harness 跑分对比", ""]
    lines.append("## 总分")
    lines.append("")
    lines.append("| run | harness | model | passed/total | score | avg_s | invalid |")
    lines.append("|---|---|---|---:|---:|---:|---:|")
    for name, meta, rows in suites:
        ok = sum(1 for r in rows if r.get("passed"))
        inv = sum(1 for r in rows if r.get("tests_touched"))
        avg = statistics.mean(r["elapsed_s"] for r in rows)
        lines.append(f"| {name} | {meta.get('harness','?')} | {meta.get('model') or 'default'} | "
                     f"{ok}/{len(rows)} | {ok/len(rows):.1%} | {avg:.1f} | {inv} |")

    # 同题交集对比
    common = set.intersection(*[{r["slug"] for r in rows} for _, _, rows in suites])
    if len(suites) > 1 and common:
        lines += ["", "## 同题交集（可比）", "", f"交集题目数：{len(common)}", "",
                  "| run | passed | score |", "|---|---:|---:|"]
        for name, _, rows in suites:
            sub = [r for r in rows if r["slug"] in common]
            ok = sum(1 for r in sub if r.get("passed"))
            lines.append(f"| {name} | {ok}/{len(sub)} | {ok/len(sub):.1%} |")

        lines += ["", "## 逐题结果", "", "| slug | " + " | ".join(n for n, _, _ in suites) + " |",
                  "|---|" + "---|" * len(suites)]
        by_slug = {n: {r["slug"]: r for r in rows} for n, _, rows in suites}
        for slug in sorted(common):
            cells = []
            for n, _, _ in suites:
                r = by_slug[n][slug]
                cells.append("PASS" if r.get("passed") else ("INVALID" if r.get("tests_touched") else "FAIL"))
            lines.append(f"| {slug} | " + " | ".join(cells) + " |")

    # 难度分桶
    lines += ["", "## 按测试数分桶", ""]
    bucket_rows: dict[str, dict[str, list[bool]]] = defaultdict(lambda: defaultdict(list))
    for name, _, rows in suites:
        run_dir = next((d for d in dirs if d.name == name), None)
        for r in rows:
            n = count_tests(run_dir, r["slug"]) if run_dir else 0
            bucket_rows[difficulty_bucket(n)][name].append(bool(r.get("passed")))
    names = [n for n, _, _ in suites]
    lines.append("| bucket | " + " | ".join(names) + " |")
    lines.append("|---|" + "---|" * len(names))
    for bucket in ["1-8 tests", "9-20 tests", "21-40 tests", "40+ tests"]:
        cells = []
        for n in names:
            vals = bucket_rows.get(bucket, {}).get(n)
            cells.append(f"{sum(vals)}/{len(vals)}" if vals else "-")
        lines.append(f"| {bucket} | " + " | ".join(cells) + " |")

    # 文本曲线（通过率分桶）
    lines += ["", "## 通过率曲线", "", "```"]
    for bucket in ["1-8 tests", "9-20 tests", "21-40 tests", "40+ tests"]:
        for n in names:
            vals = bucket_rows.get(bucket, {}).get(n)
            if not vals:
                continue
            rate = sum(vals) / len(vals)
            bar = "#" * round(rate * 40)
            lines.append(f"{bucket:>11} | {n:<34} {rate:5.0%} |{bar}")
    lines.append("```")

    text = "\n".join(lines)
    print(text)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(f"\nwritten: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
