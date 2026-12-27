"""对照异步挂载、任务取消、异步释放全过程。传入已安装 cordis 4 的本地目录。"""

import asyncio
import json
import subprocess
import sys
from functools import partial
from pathlib import Path
from time import perf_counter_ns, process_time_ns


NODE = """
import {Context} from "cordis"
import {performance} from "node:perf_hooks"
import assert from "node:assert/strict"
import {createServer,createConnection} from "node:net"
import {once} from "node:events"
const root = new Context(), events = [], samples = []
let server, socket
const byte=Buffer.from([1])
if(process.argv[1] === "tcp"){
    server=createServer(connection=>{
        connection.setNoDelay(true)
        connection.on("data", data=>connection.write(data))
    })
    server.listen(0,"127.0.0.1")
    await once(server,"listening")
    socket=createConnection(server.address().port,"127.0.0.1")
    await once(socket,"connect")
    socket.setNoDelay(true)
}
const plugin = async (ctx,log=events) => {
    await Promise.resolve()
    if(socket){
        const reply=once(socket,"data")
        socket.write(byte)
        const [data]=await reply
        assert.deepEqual(data,byte)
    }
    const signal = ctx.fiber.signal
    ctx.fiber.task(async () => {
        await new Promise(resolve => signal.addEventListener("abort", resolve, {once:true}))
        log.push("abort")
        await Promise.resolve()
        log.push("done")
    })
    await ctx.effect(async () => {
        await Promise.resolve()
        return async () => {await Promise.resolve(); log.push("release")}
    })
}
const count=Number(process.argv[2]), interval=Number(process.argv[3])
const clock=process.argv[4]==="cpu" ? ()=>{
    const {user,system}=process.cpuUsage()
    return (user+system)/1000
} : ()=>performance.now()
async function batch(){
    const rows = Array.from({length:count},()=>[])
    const forks = rows.map(log=>root.use(ctx=>plugin(ctx,log)))
    await Promise.all(forks)
    await Promise.all(forks.map(fork=>fork.dispose()))
    return rows
}
for (let i=0; i<120; ++i) {
    events.length=0
    if(interval)await new Promise(resolve=>setTimeout(resolve, interval))
    const start=clock()
    let rows
    if(count===1){
        const fork=root.use(ctx=>plugin(ctx))
        await fork
        await fork.dispose()
        rows=[events]
    }else{
        rows=await batch()
    }
    samples.push(clock()-start)
    for(const row of rows)assert.deepEqual(row, ["abort","done","release"])
}
await root.fiber.dispose()
if(socket){
    socket.end()
    await once(socket,"close")
    server.close()
}
console.log(JSON.stringify(samples.slice(20)))
"""


async def tcp(*, interval=0, cpu=False):
    async def echo(reader, writer):
        try:
            while data := await reader.read(1024):
                writer.write(data)
                await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    async with await asyncio.start_server(echo, "127.0.0.1", 0) as server:
        reader, writer = await asyncio.open_connection(*server.sockets[0].getsockname())

        async def exchange():
            writer.write(b"\x01")
            await writer.drain()
            data = await reader.readexactly(1)
            assert data == b"\x01"

        try:
            return await zero(exchange, interval=interval, cpu=cpu)
        finally:
            writer.close()
            await writer.wait_closed()


async def zero(exchange=None, count=1, *, interval=0, cpu=False):
    from drifox_zero import Context

    root = Context()
    events = []
    samples = []

    async def plugin(ctx, log=events):
        await asyncio.sleep(0)
        if exchange is not None:
            await exchange()

        async def work():
            await ctx.signal.wait()
            log.append("abort")
            await asyncio.sleep(0)
            log.append("done")

        async def setup():
            await asyncio.sleep(0)

            async def close():
                await asyncio.sleep(0)
                log.append("release")

            return close

        ctx.task(work)
        await ctx.effect_async(setup)

    clock = process_time_ns if cpu else perf_counter_ns
    for _ in range(120):
        events.clear()
        if interval:
            await asyncio.sleep(interval / 1000)
        start = clock()
        if count == 1:
            fork = await root.plugin_async(plugin)
            await fork.dispose()
            rows = [events]
        else:
            rows = [[] for _ in range(count)]
            forks = await asyncio.gather(*(root.plugin_async(plugin, row) for row in rows))
            await asyncio.gather(*(fork.dispose() for fork in forks))
        samples.append((clock() - start) / 1e6)
        for row in rows:
            assert row == ["abort", "done", "release"], row
    await root.adispose()
    return samples[20:]


def measure(name, project, *, standalone=False, network=False, runner=False, count=1, interval=0, cpu=False):
    mode = "tcp" if network else "local"
    unit = "cpu" if cpu else "wall"
    if name == "cordis":
        command = ["node", "--input-type=module", "-e", NODE, mode, str(count), str(interval), unit]
    else:
        script = """import sys, json, asyncio
sys.path.insert(0,"drifox-zero")
sys.path.append(sys.argv[1])
from bench_zero_async import zero, tcp
factory = None
if sys.argv[2] == "standalone":
    from drifox_zero import standalone_loop
    factory = standalone_loop
run = asyncio.run
if sys.argv[2] == "runner":
    from drifox_zero import run
opts=dict(interval=int(sys.argv[5]),cpu=sys.argv[6]=='cpu')
print(json.dumps(run(tcp(**opts) if sys.argv[3] == 'tcp' else zero(count=int(sys.argv[4]),**opts), loop_factory=factory)))"""
        command = [
            sys.executable,
            "-I",
            "-S",
            "-B",
            "-c",
            script,
            str(Path(__file__).resolve().parent),
            ("runner" if runner else "standalone" if standalone else "default") if name == "zero" else "default",
            mode,
            str(count),
            str(interval),
            unit,
        ]
    data = json.loads(subprocess.check_output(command, cwd=project, text=True, timeout=30))
    return [data]


if __name__ == "__main__":
    from benchmarks.bench_zero_context import compare, options

    parser = options(__doc__, "包含支持 plugin_async 的 drifox-zero 目录")
    loop = parser.add_mutually_exclusive_group()
    loop.add_argument("--runner", action="store_true", help="当前 Zero 使用独立宿主默认的 drifox_zero.run")
    parser.add_argument("--concurrency", type=int, default=1, help="同批挂载和释放的独立插件数（只支持非 TCP 场景）")
    loop.add_argument("--standalone", action="store_true", help="仅当前 Zero 使用可选独立循环")
    parser.add_argument("--tcp", action="store_true", help="每次挂载增加一次本机 TCP 往返，连接预先建立")
    parser.add_argument("--interval-ms", type=int, default=0, help="每次计时前空闲指定毫秒数")
    parser.add_argument("--cpu", action="store_true", help="记录进程 CPU 时间")
    args = parser.parse_args()
    if args.interval_ms < 0:
        parser.error("空闲时间不能为负")
    if args.concurrency < 1 or (args.concurrency != 1 and args.tcp):
        parser.error("并发数必须为正，TCP 单连接使用并发数 1")
    label = "tcp" if args.tcp else "async"
    if args.concurrency > 1:
        label += f"/{args.concurrency}"
    if args.interval_ms:
        label += f"/idle-{args.interval_ms}ms"
    if args.cpu:
        label += "/cpu"
    compare(
        partial(
            measure,
            standalone=args.standalone,
            network=args.tcp,
            runner=args.runner,
            count=args.concurrency,
            interval=args.interval_ms,
            cpu=args.cpu,
        ),
        (label,),
        args,
    )
