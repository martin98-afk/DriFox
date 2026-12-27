"""通过两个运行时的公开服务接口发布、消费和撤销三级依赖。只读取已有的本地 Cordis。"""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
from pathlib import Path
from time import perf_counter_ns

from loguru import logger

from drifox_zero import configure

configure(Path(__file__).resolve().parents[1])

from drifox_zero.capabilities.registry import CapabilityRegistry

SOURCE = "service.data-store:read"
OUTPUT = "service.renderer:format"
WARMUP = 20
ROUNDS = 100


def measure(consumers: int) -> list[float]:
    reg = CapabilityRegistry()
    events = []

    def pool(name, *ids):
        return reg.build_pool(plugin=name, host=None, surface="tool", declared=ids)

    def convert(ready):
        events.append("render")
        value = ready[SOURCE]()
        ready.provide(OUTPUT, lambda: value.upper())
        return lambda: events.append("-render")

    def display(ready):
        events.append(ready[OUTPUT]())
        return lambda: events.append("-display")

    data = pool("data-store", SOURCE)
    samples = []
    try:
        for i in range(consumers):
            pool(f"reader-{i}", OUTPUT).inject(OUTPUT, display)
        pool("renderer", SOURCE, OUTPUT).inject(SOURCE, convert)
        assert not events
        for revision in range(WARMUP + ROUNDS):
            value = f"item-{revision}"
            events.clear()
            begin = perf_counter_ns()
            remove = data.provide(SOURCE, lambda value=value: value)
            remove()
            samples.append((perf_counter_ns() - begin) / 1e6)
            remove()
            expected = ["render"] + [value.upper()] * consumers + ["-display"] * consumers + ["-render"]
            assert events == expected and not reg.registered()
    finally:
        reg.clear()
    assert not reg._effects
    return samples[WARMUP:]


_NODE = """
import { Context } from '@cordisjs/core'
import assert from 'node:assert/strict'
import { performance } from 'node:perf_hooks'

const [source, output, consumers, warmup, rounds] = JSON.parse(process.argv[1])
const root = new Context()
const events = [], samples = [], handles = []
for (let i = 0; i < consumers; ++i) {
    handles.push(root.inject([output], ctx => {
        events.push(ctx.get(output)())
        ctx.effect(() => () => events.push('-display'))
    }))
}
handles.push(root.inject([source], ctx => {
    events.push('render')
    const value = ctx.get(source)()
    ctx.set(output, () => value.toUpperCase())
    ctx.effect(() => () => events.push('-render'))
}))
assert.equal(events.length, 0)
for (let revision = 0; revision < warmup + rounds; ++revision) {
    const value = 'item-' + revision
    events.length = 0
    const begin = performance.now()
    const remove = root.set(source, () => value)
    remove()
    samples.push(performance.now() - begin)
    remove()
    const expected = ['render', ...Array(consumers).fill(value.toUpperCase()),
        ...Array(consumers).fill('-display'), '-render']
    assert.deepEqual(events, expected)
    assert.equal(root.get(source), undefined)
    assert.equal(root.get(output), undefined)
    await new Promise(resolve => setImmediate(resolve))
}
for (const handle of handles) handle.dispose()
console.log(JSON.stringify(samples.slice(warmup)))
"""


def reference(project: Path, consumers: int) -> list[float]:
    args = json.dumps([SOURCE, OUTPUT, consumers, WARMUP, ROUNDS])
    result = subprocess.run(
        ["node", "--input-type=module", "-e", _NODE, args],
        cwd=project,
        stdout=subprocess.PIPE,
        text=True,
        check=True,
        timeout=120,
    )
    return json.loads(result.stdout)


def report(runtime: str, consumers: int, samples: list[float]) -> None:
    assert len(samples) == ROUNDS
    p50 = statistics.median(samples)
    p95 = statistics.quantiles(samples, n=100, method="inclusive")[94]
    print(f"{runtime} consumers={consumers} rounds={ROUNDS} p50_ms={p50:.4f} p95_ms={p95:.4f}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cordis-project", type=Path)
    options = parser.parse_args()
    logger.remove()
    for count in (1, 128):
        report("DriFox", count, measure(count))
        if options.cordis_project:
            report("Cordis", count, reference(options.cordis_project, count))
