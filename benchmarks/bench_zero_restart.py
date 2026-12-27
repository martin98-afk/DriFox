"""异步服务换代及磁盘更新对照。源码写入在计时区间外。"""

import asyncio
import json
import subprocess
import sys
import tempfile
from functools import partial
from pathlib import Path
from time import perf_counter_ns

NODE = """
import {Context} from "cordis"
import {performance} from "node:perf_hooks"
import {mkdtempSync,writeFileSync,rmSync} from "node:fs"
import {tmpdir} from "node:os"
import {join} from "node:path"
import {pathToFileURL} from "node:url"
import assert from "node:assert/strict"
const root=new Context(), samples=[], retired=[]
const disk=process.argv[1]==="disk"
const dir=mkdtempSync(join(tmpdir(),"cordis-reload-"))
const file=join(dir,"entry.mjs")
const apply=async(ctx,n)=>{
    ctx.provide("read",()=>n)
    const signal=ctx.fiber.signal
    ctx.fiber.task(async()=>{
        await new Promise(resolve=>signal.addEventListener("abort",resolve,{once:true}))
        retired.push(n)
    })
}
const resident=Number(process.argv[2])
const saved=[]
let fork,previous
try{
    for(let i=0;i<resident;i++){
        const peer=join(dir,"peer"+i+".mjs")
        writeFileSync(peer,"export default {async apply(ctx){ctx.provide('peer"+i+"',()=>"+i+")}}")
        await root.use((await import(pathToFileURL(peer).href)).default)
        saved.push(root.get("peer"+i))
    }
    for(let n=0;n<=120;n++){
        if(disk)writeFileSync(file,"export default {async apply(ctx){await Promise.resolve();ctx.provide('read',()=>"+n+")}}")
        const start=performance.now()
        if(disk){
            const entry=(await import(pathToFileURL(file).href+"?v="+n)).default
            if(!previous)fork=root.use(entry)
            else root[Context.components].replace(previous,entry)
            previous=entry
        }else if(!fork)fork=root.use(apply,n)
        else await fork.update(n)
        await fork
        const elapsed=performance.now()-start
        assert.equal(root.get("read")(),n)
        if(!disk)assert.equal(retired.length,n)
        if(n>20)samples.push(elapsed)
    }
    for(let i=0;i<resident;i++){
        assert.equal(root.get("peer"+i),saved[i])
        assert.equal(saved[i](),i)
    }
    await root.fiber.dispose()
    assert.equal(root.get("read"),undefined)
    if(!disk)assert.deepEqual(retired,Array.from({length:121},(_,i)=>i))
    console.log(JSON.stringify(samples))
}finally{
    rmSync(dir,{recursive:true,force:true})
}
"""


async def restart():
    from drifox_zero import Context

    root, samples, retired = Context(), [], []

    async def serve(ctx, n):
        ctx.provide("read", lambda: n)

        async def watch():
            await ctx.signal.wait()
            retired.append(n)

        ctx.task(watch)

    fork = await root.plugin_async(serve, 0)
    for n in range(1, 121):
        start = perf_counter_ns()
        await fork.update(n)
        elapsed = (perf_counter_ns() - start) / 1e6
        assert root["serve:read"]() == n and len(retired) == n
        if n > 20:
            samples.append(elapsed)
    await root.adispose()
    assert root.get("serve:read") is None
    assert retired == list(range(121))
    return samples


async def directory(resident=0):
    from drifox_zero import PluginManager

    samples = []
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "sample"
        manifest = path / ".drifox-plugin/plugin.json"
        entry = path / "services/__init__.py"
        manifest.parent.mkdir(parents=True)
        entry.parent.mkdir()
        manifest.write_bytes(b'{"name":"sample","capabilities":["service.sample:read"]}')
        for i in range(resident):
            peer = Path(d) / f"peer{i}"
            (peer / ".drifox-plugin").mkdir(parents=True)
            (peer / "services").mkdir()
            (peer / ".drifox-plugin/plugin.json").write_bytes(
                json.dumps({"name": peer.name, "capabilities": [f"service.{peer.name}:read"]}).encode()
            )
            (peer / "services/__init__.py").write_bytes(
                f"async def apply(ctx): ctx.provide('read',lambda:{i})".encode()
            )
        manager = PluginManager(d)
        saved = []
        try:
            for n in range(121):
                entry.write_bytes(
                    f"import asyncio\nasync def apply(ctx):\n    await asyncio.sleep(0)\n    ctx.provide('read',lambda:{n})".encode()
                )
                start = perf_counter_ns()
                if n:
                    await manager.reload_async("sample")
                else:
                    await manager.start_async()
                    saved = [manager.ctx[f"peer{i}:read"] for i in range(resident)]
                elapsed = (perf_counter_ns() - start) / 1e6
                assert manager.ctx["sample:read"]() == n
                if n > 20:
                    samples.append(elapsed)
            for i, read in enumerate(saved):
                assert read() == i and manager.ctx[f"peer{i}:read"]() == i
        finally:
            await manager.aclose()
    return samples


def measure(name, project, *, disk, runner, resident=0):
    mode = "disk" if disk else "restart"
    if name == "cordis":
        command = ["node", "--input-type=module", "-e", NODE, mode, str(resident)]
    else:
        script = """import sys,json
sys.path.insert(0,"drifox-zero")
sys.path.append(sys.argv[1])
from bench_zero_restart import restart,directory
from asyncio import run
if sys.argv[2]=="runner":
    from drifox_zero import run
print(json.dumps(run(directory(int(sys.argv[4])) if sys.argv[3]=="disk" else restart())))"""
        command = [
            sys.executable,
            "-I",
            "-S",
            "-B",
            "-c",
            script,
            str(Path(__file__).resolve().parent),
            "runner" if runner and name == "zero" else "default",
            mode,
            str(resident),
        ]
    return [json.loads(subprocess.check_output(command, cwd=project, text=True, timeout=60))]


STRESS_NODE = """
import {Context} from "cordis"
import {mkdtempSync,writeFileSync,rmSync} from "node:fs"
import {tmpdir} from "node:os"
import {join} from "node:path"
import {pathToFileURL} from "node:url"
import assert from "node:assert/strict"
const root=new Context()
const dir=mkdtempSync(join(tmpdir(),"cordis-stress-"))
const file=join(dir,"entry.mjs")
let fork,previous,retained=0,failed=0
try{
    for(let i=0;i<1001;i++){
        const bad=i%10===9
        writeFileSync(file,"export default {async apply(ctx){await Promise.resolve();ctx.provide('read',()=>"+i+");"+(bad?"throw Error('rejected')":"")+"}}")
        const entry=(await import(pathToFileURL(file).href+"?v="+i)).default
        if(!previous)fork=root.use(entry)
        else root[Context.components].replace(previous,entry)
        previous=entry
        await fork.settle()
        if(bad){
            failed++
            assert.equal(fork.state,"FAILED")
            if(root.get("read")?.()===i-1)retained++
        }else assert.equal(root.get("read")(),i)
    }
    await root.fiber.dispose()
    assert.equal(root.get("read"),undefined)
    assert.equal(fork.getEffects().length,0)
    console.log("Cordis replacements=1000 failed="+failed+" retained="+retained+" state="+fork.state)
}finally{
    rmSync(dir,{recursive:true,force:true})
}
"""


async def stress():
    import gc
    import weakref

    from drifox_zero import PluginManager

    def packages():
        return {key for key in sys.modules if key.startswith("_drifox_services_")}

    refs, released = weakref.WeakSet(), []
    before = packages()
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "sample"
        manifest = path / ".drifox-plugin/plugin.json"
        entry = path / "services/__init__.py"
        manifest.parent.mkdir(parents=True)
        entry.parent.mkdir()
        manifest.write_bytes(b'{"name":"sample","capabilities":["service.sample:read","service.root:track"]}')
        manager = PluginManager(d)
        manager.ctx.provide("track", lambda ctx: (refs.add(ctx), released)[1])
        failed = 0
        try:
            for n in range(1001):
                bad = n % 10 == 9
                source = f"""import asyncio
async def apply(ctx):
    released = ctx["root:track"](ctx)
    ctx.task(ctx.signal.wait,cancel=False)
    ctx.on_dispose_async(lambda:released.append({n}))
    await asyncio.sleep(0)
    ctx.provide("read",lambda:{n})
"""
                if bad:
                    source += "    raise ValueError('rejected')"
                entry.write_bytes(source.encode())
                try:
                    if n:
                        await manager.reload_async("sample")
                    else:
                        await manager.start_async()
                except ValueError as exc:
                    assert bad and str(exc) == "rejected"
                    failed += 1
                else:
                    assert not bad
                assert manager.ctx["sample:read"]() == n - int(bad)
                assert len(packages() - before) == 1 and len(released) == n
                if n % 100 == 0:
                    await asyncio.sleep(0)
                    gc.collect()
                    assert len(refs) == 1, len(refs)
        finally:
            await manager.aclose()
    await asyncio.sleep(0)
    gc.collect()
    assert packages() == before and not refs
    assert sorted(released) == list(range(1001))
    print(f"Zero replacements=1000 failed={failed} retained={failed} releases={len(released)} live={len(refs)}")


if __name__ == "__main__":
    from benchmarks.bench_zero_context import compare, options

    parser = options(__doc__, "支持对应操作的 Zero 目录")
    parser.add_argument("--disk", action="store_true", help="测量真实文件加载、替换到可调用的耗时")
    parser.add_argument("--runner", action="store_true", help="使用独立宿主默认入口")
    parser.add_argument("--stress", action="store_true", help="连续替换一千次，每十次拒绝一个版本")
    parser.add_argument("--resident", type=int, default=0, help="额外常驻的真实目录插件数量，配合 --disk")
    args = parser.parse_args()
    if args.resident < 0 or (args.resident and (not args.disk or args.stress)):
        parser.error("--resident 需配合 --disk 使用，数量必须非负")
    if args.stress:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "drifox-zero"))
        from drifox_zero import run

        (run if args.runner else asyncio.run)(stress())
        subprocess.run(
            ["node", "--input-type=module", "-e", STRESS_NODE], cwd=args.cordis_project, check=True, timeout=60
        )
        sys.exit()
    label = "disk" if args.disk else "restart"
    if args.resident:
        label += f"/{args.resident}"
    compare(partial(measure, disk=args.disk, runner=args.runner, resident=args.resident), (label,), args)
