#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把 harness 跑分画成 SVG：完成率随「时间预算」的曲线。

横轴：单题允许耗时预算（秒，线性 0~300）
纵轴：在该预算内解出的题目数（只统计实际耗时 ≤ 预算的题）
不依赖 matplotlib，直接产出 SVG 文件。

用法::

    uv run python benchmarks/harness/plot.py --glob "tmp/harness_runs/*exercism*" --out tmp/harness_runs/curve.svg
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COLORS = ["#2f6feb", "#e8590c", "#2f9e44", "#9c36b5", "#c2255c", "#0c8599"]


def load(run_dir: Path) -> tuple[dict, list[dict]]:
    meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8")) if (run_dir / "meta.json").exists() else {}
    rows = []
    rp = run_dir / "results.jsonl"
    if rp.exists():
        for line in rp.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
    return meta, rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--glob", default="tmp/harness_runs/*exercism*")
    ap.add_argument("--out", default="tmp/harness_runs/curve.svg")
    ap.add_argument("--max-budget", type=float, default=300.0)
    args = ap.parse_args()

    suites = []
    for p in sorted(ROOT.glob(f"{args.glob}/results.jsonl")):
        d = p.parent
        if "smoke" in d.name:
            continue
        meta, rows = load(d)
        if rows:
            suites.append((d.name, meta, rows))
    if not suites:
        print("no results")
        return 1

    W, H = 760, 420
    left, right, top, bottom = 70, 24, 28, 46
    pw, ph = W - left - right, H - top - bottom
    maxb = args.max_budget
    maxn = max(len(rows) for _, _, rows in suites)

    def sx(t: float) -> float:
        return left + pw * min(t, maxb) / maxb

    def sy(n: float) -> float:
        return top + ph - ph * (n / maxn)

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" font-family="Segoe UI, sans-serif">',
        f'<rect width="{W}" height="{H}" fill="#ffffff"/>',
        f'<text x="{left}" y="18" font-size="13" fill="#222">完成题数 vs 单题时间预算（Exercism 同题集）</text>',
    ]
    # 网格与坐标
    for i in range(6):
        t = maxb * i / 5
        x = sx(t)
        parts.append(f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{top+ph}" stroke="#eef1f5"/>')
        parts.append(f'<text x="{x:.1f}" y="{top+ph+18}" font-size="10" fill="#667" text-anchor="middle">{int(t)}s</text>')
    for i in range(5):
        n = maxn * i / 4
        y = sy(n)
        parts.append(f'<line x1="{left}" y1="{y:.1f}" x2="{left+pw}" y2="{y:.1f}" stroke="#eef1f5"/>')
        parts.append(f'<text x="{left-8}" y="{y+3:.1f}" font-size="10" fill="#667" text-anchor="end">{int(round(n))}</text>')
    parts.append(f'<line x1="{left}" y1="{top+ph}" x2="{left+pw}" y2="{top+ph}" stroke="#99a"/>')
    parts.append(f'<line x1="{left}" y1="{top}" x2="{left}" y2="{top+ph}" stroke="#99a"/>')
    parts.append(f'<text x="{left+pw/2}" y="{H-10}" font-size="10" fill="#667" text-anchor="middle">单题时间预算（秒）</text>')

    legend_y = top + 4
    for idx, (name, meta, rows) in enumerate(suites):
        color = COLORS[idx % len(COLORS)]
        rows = sorted(rows, key=lambda r: r["elapsed_s"])
        pts = [(0.0, 0)]
        solved = 0
        for r in rows:
            if r.get("passed"):
                solved += 1
            pts.append((min(r["elapsed_s"], maxb), solved))
        pts.append((maxb, solved))
        poly = " ".join(f"{sx(t):.1f},{sy(v):.1f}" for t, v in pts)
        label = f"{meta.get('harness', name)}  {solved}/{len(rows)}"
        parts.append(f'<polyline points="{poly}" fill="none" stroke="{color}" stroke-width="2.2"/>')
        parts.append(f'<rect x="{left+pw-190}" y="{legend_y}" width="9" height="9" fill="{color}"/>')
        parts.append(f'<text x="{left+pw-175}" y="{legend_y+8}" font-size="11" fill="#333">{label}</text>')
        legend_y += 16

    parts.append("</svg>")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(parts), encoding="utf-8")
    print(f"written: {out}")
    for name, meta, rows in suites:
        ok = sum(1 for r in rows if r.get("passed"))
        print(f"{name}: {ok}/{len(rows)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
