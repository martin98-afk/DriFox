"""独立 Context 对照。每次启动独立进程，旧版只接受已知的反向清理顺序。"""

import argparse
import json
import statistics
import subprocess
import sys
from pathlib import Path

ZERO = """import logging, json, sys, time

sys.path.insert(0, "drifox-zero")
from drifox_zero import Context

logging.disable(logging.CRITICAL)


def bench(n, chain):
    root, ev, ms = Context(), [], []
    a, b = "service.root:input", "service.root:output"

    def convert(sub):
        ev.append("render")
        v = sub[a]()
        sub.provide(b, lambda: v.upper())
        return lambda: ev.append("-render")

    def display(sub):
        if chain:
            ev.append(sub[b]())
        else:
            ev.append(sub[a]() + sub[b]())
        return lambda: ev.append("-display")

    if not chain:
        root.provide(b, lambda: "!")
    listeners = [root.inject([b] if chain else [a, b], display) for _ in range(n)]
    if chain:
        mid = root.inject(a, convert)
    assert not ev
    for i in range(120):
        v = "item-" + str(i)
        ev.clear()
        start = time.perf_counter_ns()
        remove = root.provide(a, lambda v=v: v)
        remove()
        ms.append((time.perf_counter_ns() - start) / 1e6)
        if chain:
            tail = ["-display"] * n + ["-render"]
            if sys.argv[1] == "baseline" and not hasattr(Context, "plugin_async"):
                tail = ["-render"] + ["-display"] * n
            assert ev == ["render"] + [v.upper()] * n + tail, ev
        else:
            assert ev == [v + "!"] * n + ["-display"] * n, ev
    assert root.get(a) is None and (not chain or root.get(b) is None)
    root.dispose()
    return ms[20:]


print(json.dumps([bench(n, s) for n in (1, 128) for s in (False, True)]))
"""
CORDIS = """
import {Context} from 'cordis'
import assert from 'node:assert/strict'
import {performance} from 'node:perf_hooks'
async function bench(n,chain){
    const root=new Context(), ev=[], ms=[]
    const a="service.root:input",b="service.root:output"
    const convert=(sub)=>{
        ev.push("render")
        const v=sub.get(a)()
        sub.provide(b,()=>v.toUpperCase())
        return ()=>{ev.push("-render")}
    }
    const display=(sub)=>{
        ev.push(chain ? sub.get(b)() : sub.get(a)()+sub.get(b)())
        return ()=>{ev.push("-display")}
    }
    if(!chain)root.provide(b,()=>'!')
    const listeners=Array.from({length:n},()=>root.inject(chain?[b]:[a,b],display))
    const mid=chain?root.inject([a],convert):null
    if(mid) await mid.settle()
    await Promise.all(listeners.map(listener=>listener.settle()))
    assert.equal(ev.length,0)
    for(let i=0;i<120;i++){
        const v='item-'+i
        ev.length=0
        const start=performance.now()
        const remove=root.provide(a,()=>v)
        if(mid) await mid
        await Promise.all(listeners)
        await remove()
        ms.push(performance.now()-start)
        const expected=chain ? ['render',...Array(n).fill(v.toUpperCase()),...Array(n).fill('-display'),'-render'] : [...Array(n).fill(v+'!'),...Array(n).fill('-display')]
        assert.deepEqual(ev,expected)
    }
    assert.equal(root.get(a),undefined)
    if(chain) assert.equal(root.get(b),undefined)
    await root.fiber.dispose()
    return ms.slice(20)
}
const all=[]
for(const n of [1,128])for(const s of [false,true])all.push(await bench(n,s))
console.log(JSON.stringify(all))
"""


def measure(name, project):
    command = (
        ["node", "--input-type=module", "-e", CORDIS]
        if name == "cordis"
        else [sys.executable, "-I", "-S", "-B", "-c", ZERO, name]
    )
    return json.loads(subprocess.check_output(command, cwd=project, text=True, timeout=60))


def measure_pool(name, project):
    """复用应用的能力池基准，用 Cordis 4 的 provide 并等待实际完成。"""
    if name != "cordis":
        script = """import json, logging, sys
sys.path.insert(0,sys.argv[1])
from benchmarks import bench_capability_cycles as cycles, bench_plugin_service_chain as chain
cycles.logger.remove()
logging.disable(logging.CRITICAL)
print(json.dumps([fn(n) for n in (1,128) for fn in (cycles.drifox,chain.measure)]))"""
        command = [sys.executable, "-B", "-c", script, str(project.resolve() / "drifox-zero")]
        return json.loads(
            subprocess.check_output(command, cwd=Path(__file__).resolve().parents[1], text=True, timeout=60)
        )

    from benchmarks import bench_capability_cycles as cycles
    from benchmarks import bench_plugin_service_chain as chain

    def execute(script, args):
        command = ["node", "--input-type=module", "-e", script, json.dumps(args)]
        return json.loads(subprocess.check_output(command, cwd=project, text=True, timeout=60))

    def upgrade(script, waits):
        script = script.replace("@cordisjs/core", "cordis").replace(".set(", ".provide(")
        for old, new in waits:
            if script.count(old) != 1:
                raise ValueError(f"Cordis 3 参考脚本已变更，需核对 {old}")
            script = script.replace(old, new)
        return script.replace(
            "for (const handle of handles) handle.dispose()", "await Promise.all(handles.map(h=>h.dispose()))"
        )

    dependencies = upgrade(
        cycles._NODE,
        [
            ("if (version) remove()", "if (version) await remove()"),
            ("samples.push(", "await Promise.all(handles)\n    samples.push("),
        ],
    )
    levels = upgrade(
        chain._NODE,
        [
            (
                "    remove()\n    samples",
                "    await handles.at(-1)\n    await Promise.all(handles)\n    await remove()\n    samples",
            ),
        ],
    )
    rows = []
    for n in (1, 128):
        rows.append(execute(dependencies, [n, cycles._ROUNDS, cycles._WARMUP, cycles._NAMES]))
        rows.append(execute(levels, [chain.SOURCE, chain.OUTPUT, n, chain.WARMUP, chain.ROUNDS]))
    return rows


def report(rows):
    assert len(rows) == 100
    return statistics.median(rows), statistics.quantiles(rows, n=100, method="inclusive")[94]


def compare(run, labels, args):
    roots = {"zero": Path(__file__).resolve().parents[1], "cordis": args.cordis_project}
    if args.baseline:
        roots["baseline"] = args.baseline
    if args.rounds < 1:
        raise ValueError("轮数应大于 0")
    runs = {name: [] for name in roots}
    names = list(roots)
    for i in range(args.rounds):
        start = i % len(names)
        for name in names[start:] + names[:start]:
            rows = run(name, roots[name])
            if len(rows) != len(labels) or not all(len(row) == 100 for row in rows):
                raise ValueError(f"{name} 样本数量不符")
            runs[name].append(rows)
    if args.json:
        print(json.dumps(runs))
        return
    for name, rows in runs.items():
        for label, group in zip(labels, zip(*rows), strict=True):
            median, p95 = (statistics.median(v) for v in zip(*map(report, group)))
            print(f"{name} {label} p50_ms={median:.5f} p95_ms={p95:.5f}")


def options(description, baseline):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--cordis-project", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, help=baseline)
    parser.add_argument("--json", action="store_true", help="输出每轮原始数据")
    parser.add_argument("--rounds", type=int, default=3, help="轮换启动顺序的进程组数")
    return parser


if __name__ == "__main__":
    parser = options(__doc__, "包含原始 drifox-zero 目录的 9d2d73e61 导出目录")
    parser.add_argument("--pool", action="store_true", help="运行 DriFox 应用的能力池场景")
    args = parser.parse_args()
    compare(measure_pool if args.pool else measure, ("dual/1", "chain/1", "dual/128", "chain/128"), args)
