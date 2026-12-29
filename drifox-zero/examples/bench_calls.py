"""运行 python examples/bench_calls.py 比较 Python 服务和相同函数的稳态耗时。"""

import json
import platform
from statistics import median
from timeit import Timer

from drifox_zero import Context


def identity(value):
    return value


def segments(rows):
    return [dict(row, start=i * 110, end=(i + 1) * 110) for i, row in enumerate(rows)]


def measure(ctx, name, fn, value, count=20_000):
    key = f"service.timeline:{name}"
    bound = ctx[key]
    assert bound(value) == ctx[key](value) == fn(value)
    setup = dict(ctx=ctx, key=key, bound=bound, direct=fn, value=value)
    expressions = {"direct": "direct(value)", "bound": "bound(value)", "lookup": "ctx[key](value)"}
    timers = {mode: Timer(stmt, globals=setup) for mode, stmt in expressions.items()}
    for timer in timers.values():
        timer.timeit(1000)
    samples = {mode: [] for mode in timers}
    for i in range(7):
        for mode in timers if i % 2 == 0 else reversed(timers):
            samples[mode].append(timers[mode].timeit(count) * 1_000_000 / count)
    return {mode: round(median(values), 5) for mode, values in samples.items()}


def main():
    ctx = Context(name="timeline")
    try:
        ctx.provide("identity", identity)
        ctx.provide("segments", segments)
        rows = [dict(key=i, region="A", duration=110, source="a") for i in range(90)]
        results = {"identity": measure(ctx, "identity", identity, 1)}
        for count in (3, 10, 90):
            results[str(count)] = measure(ctx, "segments", segments, rows[:count])
        print(json.dumps({"python": platform.python_version(), "median_us": results}, indent=2))
    finally:
        ctx.dispose()


if __name__ == "__main__":
    main()
