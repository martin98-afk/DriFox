"""对照异步挂载、任务取消、异步释放全过程。传入已安装 cordis 4 的本地目录。"""

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from time import perf_counter_ns


NODE = """
import {Context} from "cordis"
import {performance} from "node:perf_hooks"
import assert from "node:assert/strict"
const root = new Context(), events = [], samples = []
const plugin = async ctx => {
    await Promise.resolve()
    const signal = ctx.fiber.signal
    ctx.fiber.task(async () => {
        await new Promise(resolve => signal.addEventListener("abort", resolve, {once:true}))
        events.push("abort")
        await Promise.resolve()
        events.push("done")
    })
    await ctx.effect(async () => {
        await Promise.resolve()
        return async () => {await Promise.resolve(); events.push("release")}
    })
}
for (let i=0; i<120; ++i) {
    events.length=0
    const start=performance.now()
    const fork=root.use(plugin)
    await fork
    await fork.dispose()
    samples.push(performance.now()-start)
    assert.deepEqual(events, ["abort","done","release"])
}
await root.fiber.dispose()
console.log(JSON.stringify(samples.slice(20)))
"""


async def zero():
    from drifox_zero import Context

    root = Context()
    events = []
    samples = []

    async def plugin(ctx):
        await asyncio.sleep(0)

        async def work():
            await ctx.signal.wait()
            events.append("abort")
            await asyncio.sleep(0)
            events.append("done")

        async def setup():
            await asyncio.sleep(0)

            async def close():
                await asyncio.sleep(0)
                events.append("release")

            return close

        ctx.task(work)
        await ctx.effect_async(setup)

    for _ in range(120):
        events.clear()
        start = perf_counter_ns()
        fork = await root.plugin_async(plugin)
        await fork.dispose()
        samples.append((perf_counter_ns() - start) / 1e6)
        assert events == ["abort", "done", "release"], events
    await root.adispose()
    return samples[20:]


def measure(name, project):
    if name == "cordis":
        command = ["node", "--input-type=module", "-e", NODE]
    else:
        script = """import sys, json, asyncio
sys.path.insert(0,"drifox-zero")
sys.path.append(sys.argv[1])
from bench_zero_async import zero
print(json.dumps(asyncio.run(zero())))"""
        command = [sys.executable, "-I", "-S", "-B", "-c", script, str(Path(__file__).resolve().parent)]
    data = json.loads(subprocess.check_output(command, cwd=project, text=True, timeout=30))
    return [data]


if __name__ == "__main__":
    from benchmarks.bench_zero_context import compare, options

    parser = options(__doc__, "包含支持 plugin_async 的 drifox-zero 目录")
    compare(measure, ("async",), parser.parse_args())
