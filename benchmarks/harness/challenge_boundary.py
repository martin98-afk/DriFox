"""对升级规划作额外边界复核。发现主测满分后追加，单独记录，不参与原成绩。"""

import argparse
import json
from pathlib import Path
from random import Random

from benchmarks.harness.challenge_release import _act, _module, _problem
from benchmarks.harness.challenge_suite import same
from benchmarks.harness.mode_box import execute


def boundary(n, *, counter):
    """全开目标。动作等价于翻转单个位，或二进制加减一，分别考察宽搜索与长路径。"""
    if not 1 <= n <= 12:
        raise ValueError(n)
    rng = Random(882971 + int(counter) * 100 + n)
    labels = iter(rng.sample(range(1001), n * 4))
    items: list[dict] = [_module(rng.randint(1, 20), f"m{n - i}") for i in range(n)]
    moves = []
    best = []
    for i in range(n):
        low = list(range(i)) if counter else []

        # 所有动作都复用全部卸载空间，因而瞬时峰值不会超过终态的内存下界。
        def action(drop, add, ms):
            act = _act(next(labels), drop, add, ms, reuse=sum(items[j]["mb"] for j in drop))
            moves.append(act)
            return act["ms"], act["id"]

        base = rng.randint(1, 8)
        best.append(min(action(low, [i], base), action(low, [i], base + (i % 2))))
        action([i], low, 1)
        action([i], low, 12)
    rng.shuffle(moves)
    data = _problem(items, [], list(range(n)), moves)
    # 计数器每步只可加一或减一。每个正向位置必须跨过，正耗时排除回退。
    # 独立翻转时每位只开一次，所有最优正向动作按数字 ID 排序即可打破平局。
    if counter:
        plan = [best[(s & -s).bit_length() - 1] for s in range(1, 1 << n)]
    else:
        plan = sorted(best, key=lambda pair: pair[1])
    expected = [sum(m["mb"] for m in items), sum(t for t, _ in plan), [a for _, a in plan]]
    return data, expected


def boundary_cases():
    return {
        f"{'深' if counter else '宽'}-{n}": boundary(n, counter=counter)
        for counter in (False, True)
        for n in range(9, 13)
    }


def _verdict(observed, expected):
    err = observed.get("error", "")
    if err.startswith("runner:"):
        raise RuntimeError("复核进程异常")
    if err:
        if "interrupted" in err.lower():
            return "超时"
        if "memory" in err.lower():
            return "内存"
        if "stack" in err.lower():
            return "栈"
        return "运行错误"
    return "通过" if same(observed.get("value"), expected) else "结果不符"


def replay(source, repeats=3):
    cases = boundary_cases()
    outcomes = {key: [] for key in cases}
    inputs = [t[0] for t in cases.values()]
    for _ in range(repeats):
        observations = execute("js", source, inputs)
        for (key, (_, expected)), observed in zip(cases.items(), observations, strict=True):
            outcomes[key].append(_verdict(observed, expected))
    return outcomes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path, help="已复核的进阶评测归档")
    args = parser.parse_args()
    for line in args.records.read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        if r["case"] == "release":
            tests = replay(r["versions"][-1]["code"]) if r["versions"] else {}
            print(json.dumps({"id": r["id"], "results": tests}, ensure_ascii=False))


if __name__ == "__main__":
    main()
