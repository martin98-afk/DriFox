#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""下载 SWE-bench Verified 数据集（走 hf-mirror），落成本地 JSONL。

用法::

    uv run --with pyarrow python benchmarks/harness/fetch_swebench.py
    uv run --with pyarrow python benchmarks/harness/fetch_swebench.py --subset 20
"""

from __future__ import annotations

import argparse
import json
import urllib.request
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MIRROR = "https://hf-mirror.com/datasets/princeton-nlp/SWE-bench_Verified/resolve/main/data/test-00000-of-00001.parquet"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default="tmp/swebench")
    ap.add_argument("--subset", type=int, default=0, help="额外产出前 N 条子集")
    args = ap.parse_args()

    out = ROOT / args.out_dir
    out.mkdir(parents=True, exist_ok=True)
    parquet = out / "verified.parquet"
    if not parquet.exists():
        print(f"downloading {MIRROR}", flush=True)
        urllib.request.urlretrieve(MIRROR, parquet)
    print("parquet", parquet.stat().st_size, "bytes")

    import pyarrow.parquet as pq

    table = pq.read_table(parquet)
    rows = table.to_pylist()
    rows.sort(key=lambda r: r["instance_id"])
    with (out / "verified.jsonl").open("w", encoding="utf-8") as fp:
        for r in rows:
            fp.write(json.dumps(r, ensure_ascii=False) + "\n")
    print("rows", len(rows))
    print("columns", table.column_names)

    repos = Counter(r["repo"] for r in rows)
    print("repos", len(repos))
    for repo, n in repos.most_common(15):
        print(f"  {repo:40s} {n}")

    if args.subset:
        # 取每个 repo 至多 2 题，优先 repo 题量少的，覆盖更多仓库类型
        picked, per_repo = [], Counter()
        for r in rows:
            if per_repo[r["repo"]] >= 2:
                continue
            picked.append(r)
            per_repo[r["repo"]] += 1
            if len(picked) >= args.subset:
                break
        sub = out / f"subset_{args.subset}.jsonl"
        with sub.open("w", encoding="utf-8") as fp:
            for r in picked:
                fp.write(json.dumps(r, ensure_ascii=False) + "\n")
        print("subset", sub, len(picked), "repos", len(per_repo))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
