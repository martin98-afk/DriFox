"""跨引擎行为对照。独立 Zero 用例及对应 Cordis 4 探针必须全部通过。"""

import argparse
import subprocess
import sys
from pathlib import Path

NODE = """
import {Context} from "cordis"
import {readFileSync} from "node:fs"
import assert from "node:assert/strict"
console.log("Cordis",JSON.parse(readFileSync(new URL(import.meta.resolve("cordis/package.json")))).version)

const root = new Context()
const bus = root[Context.events]
const dispatched = []
const gate = Promise.withResolvers()
bus.once("save",async n=>{ await gate.promise; dispatched.push(n) })
bus.once("save",async ()=>{ gate.resolve(); throw new Error("two") })
bus.once("save",()=>{ throw new Error("three") })
await assert.rejects(bus.emitAsync("save",3),e=>e.errors.length===2)
assert.deepEqual(dispatched,[3])
bus.on("check",()=>0)
bus.once("check",()=>false,{prepend:true})
assert.equal(bus.bail("check"),false)
assert.equal(await bus.bailAsync("check"),0)
bus.once("hook", async (s,next)=>{
    const value=await next()
    assert.throws(next)
    return s+value+s
})
bus.on("hook",(s,next)=>next())
assert.equal(await bus.cascade("hook","*",async()=>"end"),"*end*")
bus.on("hook",()=>"stopped",{prepend:true})
assert.equal(bus.cascade("hook","!",()=>assert.fail()),"stopped")
console.log("events",dispatched,"bail, cascade, errors OK")

const key = Symbol()
const a = root.isolate("db",key), b = root.isolate("db",key)
root.provide("db",()=>1)
root.provide("log",()=>42)
const ids = []
const reader = b.inject(["db","log"],ctx=>{
    ids.push([ctx.get("missing")?.() ?? ctx.get("db")(),ctx.get("log")()])
    return ()=>{ ids.push("end") }
})
await reader.settle()
const remove = a.provide("db",()=>2)
await reader
reader.setInject(["log","db"])
await reader
assert.equal(ids.length,1)
reader.setInject(["log","missing"])
assert.equal((await reader.settle()).state,"PENDING")
root.provide("missing",()=>3)
await reader
await reader.dispose()
await remove()
assert.deepEqual(ids,[[2,42],"end",[3,42],"end"])
assert.equal(root.get("db")(),1)
assert.equal(b.get("db"),undefined)
console.log("isolation, rebind",ids)

const mounts=[]
const hot=root.use((ctx,c)=>{
    mounts.push(c.n)
    let n=c.n
    ctx.provide("num",()=>n)
    ctx.fiber.on("update",async (cfg,next)=>{
        await Promise.resolve()
        if (cfg.restart) return next()
        n=cfg.n
    })
},{n:1})
await hot
const previous=root.get("num")
await hot.update({n:2})
await hot
assert.equal(previous,root.get("num"))
assert.equal(previous(),2)
await hot.update({n:3,restart:true})
await hot
assert.notEqual(previous,root.get("num"))
assert.deepEqual(mounts,[1,3])
assert.equal(root.get("num")(),3)
console.log("async update",mounts)
await hot.dispose()

const switching = Promise.withResolvers(), proceed = Promise.withResolvers()
const retired = []
const restarting = root.use(async (ctx,n)=>{
    ctx.provide("restarting",()=>n)
    ctx.effect(()=>()=>{retired.push(n)})
    if(n===2){
        switching.resolve()
        await proceed.promise
        throw new Error("rejected candidate")
    }
},1)
await restarting
const readOld=root.get("restarting")
await restarting.update(2)
await switching.promise
const during=root.get("restarting")?.()
proceed.resolve()
await restarting.settle()
console.log("async failed restart", {during,after:root.get("restarting")?.(),saved:readOld(),state:restarting.state,retired})
assert.equal(restarting.state,"FAILED")
assert.equal(root.get("restarting"),undefined)
await restarting.dispose()

const slow = Promise.withResolvers()
const starts = []
const plugin = {
    Config:{"~standard":{validate:async n=>{
        if(n===1) await slow.promise
        return n<0?{issues:[{message:"invalid"}]}:{value:n}
    }}},
    apply:(ctx,n)=>{starts.push(n)}
}
const f=root.use(plugin,0)
await f
const first=f.update(1).catch(e=>e.constructor.name)
await f.update(2)
await f
slow.resolve()
assert.equal(await first,"UpdateSupersededError")
await assert.rejects(f.update(-1))
assert.deepEqual(starts,[0,2])
console.log("committed configs",starts)
await f.dispose()

for (const inject of [[],["log"]]){
    const good = {inject,apply:ctx=>{ctx.provide("read",()=>1)}}
    const bad = {inject,apply:ctx=>{ctx.provide("read",()=>2); throw new Error("trial")}}
    const old = root.use(good)
    await old
    const saved = root.get("read")
    const changed = root[Context.components].replace(good,bad)
    await Promise.all(changed.map(f=>f.settle()))
    assert.equal(old.state,"FAILED")
    assert.equal(root.get("read"),undefined)
    assert.equal(saved(),1)
    console.log("replace",inject,old.state,"current",root.get("read"),"saved",saved())
    await old.dispose()
}
import {mkdtempSync,writeFileSync,rmSync} from "node:fs"
import {tmpdir} from "node:os"
import {join} from "node:path"
import {pathToFileURL} from "node:url"
const folder=mkdtempSync(join(tmpdir(),"cordis-disk-"))
try {
    const file=join(folder,"plugin.mjs")
    const load=async n=>{
        writeFileSync(file, "export default {async apply(ctx){await Promise.resolve();ctx.provide('disk',()=>"+n+");"+(n===2?"throw Error('rejected')":"")+"}}")
        return (await import(pathToFileURL(file).href+"?v="+n)).default
    }
    const original=await load(1), fork=root.use(original)
    await fork
    const saved=root.get("disk")
    assert.equal(saved(),1)
    const broken=await load(2)
    const replaced=root[Context.components].replace(original,broken)
    await Promise.all(replaced.map(f=>f.settle()))
    assert.equal(fork.state,"FAILED")
    assert.equal(root.get("disk"),undefined)
    console.log("disk async replace",fork.state,"current",root.get("disk"),"saved",saved())
    const fixed=root[Context.components].replace(broken,await load(3))
    await Promise.all(fixed.map(f=>f.settle()))
    assert.equal(root.get("disk")(),3)
    await fork.dispose()
    console.log("disk repaired",3)
} finally {
    rmSync(folder,{recursive:true,force:true})
}
const serve=async (ctx,n)=>{
    ctx.provide("read",()=>n)
    const signal=ctx.fiber.signal
    ctx.fiber.task(()=>new Promise(r=>signal.addEventListener("abort",r,{once:true})))
}
const service=root.use(serve,0)
await service
for(let n=1;n<=1000;n++){
    await service.update(n)
    await service
    assert.equal(root.get("read")(),n)
}
await root.fiber.dispose()
assert.equal(service.state,"DISPOSED")
assert.equal(root.get("read"),undefined)
assert.equal(service.getEffects().length,0)
console.log("1000 updates, disposed")
"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cordis-project", type=Path, required=True)
    project = parser.parse_args().cordis_project
    root = Path(__file__).resolve().parents[1]
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "drifox-zero/tests/test_lifetime.py",
            "drifox-zero/tests/test_domains.py",
            "drifox-zero/tests/test_async_restart.py",
            "drifox-zero/tests/test_async_directory.py",
            "drifox-zero/tests/test_standalone_loop.py",
            "drifox-zero/tests/test_native_ready.py",
            "drifox-zero/tests/test_event_delivery.py",
            "drifox-zero/tests/test_async_lifecycle.py",
        ],
        cwd=root,
        check=True,
        timeout=120,
    )
    subprocess.run(["node", "--input-type=module", "-e", NODE], cwd=project, check=True, timeout=60)
