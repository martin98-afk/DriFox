"""Zero 独立调用测试。用相同的原始函数做对照，计时不包括绑定、编译、加载。"""

import argparse
import asyncio
import ctypes
import json
import logging
import math
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from statistics import median
from time import perf_counter_ns
from timeit import Timer

from drifox_zero import Context


def empty():
    pass


def identity(value):
    return value


def total(price, count):
    return price * count


def stats(values):
    return {"median_ns": median(values), "p95_ns": sorted(values)[math.ceil(len(values) * 0.95) - 1]}


def measure(fn, call, args, block, rounds):
    # 直接展开实参，避免通用 *args 转发抬高基线。每个计时器有独立的解释器专门化状态。
    stmt = "f(" + ",".join(repr(x) for x in args) + ")"
    assert fn(*args) == call(*args)
    timers = [Timer(stmt, setup="f=action", globals={"action": item}) for item in (fn, call)]
    samples = [[], []]
    for timer in timers:
        timer.timeit(10000)
    for i in range(rounds):
        for j in (i % 2, 1 - i % 2):
            samples[j].append(timer_ns(timers[j], block))
    raw, bound = map(stats, samples)
    return {
        "direct": raw,
        "zero": bound,
        "median_ratio": bound["median_ns"] / raw["median_ns"],
        "p95_ratio": bound["p95_ns"] / raw["p95_ns"],
        "blocks_ns": samples,
    }


def timer_ns(timer, count):
    return timer.timeit(count) * 1e9 / count


async def measure_stdio(folder, count):
    from drifox_zero.dev import create_service
    from drifox_zero.testing import PluginTestRuntime

    path = folder / "worker"
    create_service(path, "node", action="total")
    (path / "services/actions.mjs").write_bytes(b"export function total(price,count) { return price * count }\n")
    node = shutil.which("node")
    if not node:
        raise RuntimeError("缺少 Node")
    # Python 到独立 Node 进程的完整往返。与同进程 FFI 分开报告。
    with PluginTestRuntime(path, runtimes={("worker", "node"): node}) as runtime:
        runtime.probe_process()
        call = runtime["service.worker:total"]
        values = []
        for i in range(50 + count):
            start = perf_counter_ns()
            result = await call(i, 7)
            elapsed = perf_counter_ns() - start
            assert result == i * 7
            if i >= 50:
                values.append(elapsed)
        return stats(values)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--javascript", action="store_true", help="通过宿主的 quickjs-ng 调用真正的 JavaScript")
    parser.add_argument("--native", action="store_true", help="用系统 C 编译器构建真实动态库")
    parser.add_argument("--stdio", action="store_true", help="附测单次独立 Node 进程往返")
    parser.add_argument("--check", action="store_true", help="中位数或 P95 的比值超出 2 倍时报错")
    parser.add_argument("--ordinary", action="store_true", help="全部按普通服务发布，可在旧引擎上运行同一脚本")
    parser.add_argument("--rounds", type=int, default=31)
    parser.add_argument("--block", type=int, default=100000)
    args = parser.parse_args()
    if args.rounds < 1 or args.block < 1:
        parser.error("样本数须为正数")
    logging.disable(logging.INFO)
    ctx = Context(name="engine")
    cases = {"python_empty": (empty, ()), "python_identity": (identity, (42,)), "python_total": (total, (123, 7))}
    report = {
        "mode": "ordinary" if args.ordinary else "direct",
        "python": platform.python_version(),
        "machine": platform.machine(),
        "rounds": args.rounds,
        "block": args.block,
    }
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp).resolve()
        if args.native:
            library = folder / ("ops.dylib" if sys.platform == "darwin" else "ops.so")
            subprocess.run(
                [
                    "cc",
                    "-O2",
                    "-dynamiclib" if sys.platform == "darwin" else "-shared",
                    "-fPIC",
                    "-x",
                    "c",
                    "-",
                    "-o",
                    str(library),
                ],
                input=b"void empty(void){} int total(int price,int count){return price*count;}",
                check=True,
            )
            api = ctypes.CDLL(str(library))
            api.empty.restype = None
            api.empty.argtypes = []
            api.total.argtypes = [ctypes.c_int, ctypes.c_int]
            api.total.restype = ctypes.c_int
            cases.update(c_empty=(api.empty, ()), c_total=(api.total, (123, 7)))
        if args.javascript:
            import importlib.metadata

            import quickjs

            report["quickjs_ng"] = importlib.metadata.version("quickjs-ng")
            js = quickjs.Context()
            cases.update(js_empty=(js.eval("()=>{}"), ()), js_total=(js.eval("(price,count)=>price*count"), (123, 7)))
        try:
            tests = report["tests"] = {}
            for name, (fn, inputs) in cases.items():
                if args.ordinary or fn is empty:
                    # 空函数始终走默认发布和依赖注入，无需任何性能选项。
                    ctx.provide(name, fn)
                else:
                    from drifox_zero import direct

                    ctx.provide(name, direct(fn, arity=len(inputs)))
                saved = []
                unsubscribe = ctx.inject(name, lambda sub: saved.append(sub[name]))
                tests[name] = measure(fn, saved[0], inputs, args.block, args.rounds)
                unsubscribe()
                try:
                    saved[0](*inputs)
                except PermissionError:
                    pass
                else:
                    raise AssertionError("已撤销的句柄仍可调用")
            ctx.provide("ordinary", identity)
            report["contextual_identity"] = measure(
                identity, ctx["ordinary"], (42,), min(args.block, 10000), args.rounds
            )
            if args.stdio:
                report["node_stdio"] = asyncio.run(measure_stdio(folder, 500))
        finally:
            ctx.dispose()
        print(json.dumps(report, indent=2))
        if args.check:
            failed = [name for name, r in tests.items() if max(r["median_ratio"], r["p95_ratio"]) > 2]
            if failed:
                raise SystemExit("超过两倍的项目 " + ", ".join(failed))


if __name__ == "__main__":
    main()
