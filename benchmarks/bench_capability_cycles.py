"""相同的双依赖停止与恢复场景。可选对照已安装 @cordisjs/core 的本地 Node 项目。"""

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

_WARMUP = 20
_ROUNDS = 100
_NAMES = ("session.read", "agent.read")


def drifox(size: int) -> list[float]:
    reg = CapabilityRegistry()
    starts = stops = 0

    def stop():
        nonlocal stops
        stops += 1

    def start(ready):
        nonlocal starts
        assert ready[_NAMES[0]] == version and ready[_NAMES[1]] == 1
        starts += 1
        return stop

    reg.register(_NAMES[1], lambda _: 1, surface="tool")
    for n in range(size):
        pool = reg.build_pool(plugin=f"p{n}", host=None, surface="tool", declared=_NAMES)
        pool.inject(_NAMES, start)
    assert starts == 0
    elapsed = []
    for version in range(_WARMUP + _ROUNDS + 1):
        begin = perf_counter_ns()
        if version:
            reg.unregister(_NAMES[0], surface="tool")
        reg.register(_NAMES[0], lambda _, *, v=version: v, surface="tool")
        elapsed.append((perf_counter_ns() - begin) / 1e6)
        assert starts == (version + 1) * size and stops == version * size
    reg.clear()
    assert starts == stops
    return elapsed[-_ROUNDS:]


_NODE = """
import { Context } from '@cordisjs/core'
import { performance } from 'node:perf_hooks'
import assert from 'node:assert/strict'
const [size, rounds, warmup, names] = JSON.parse(process.argv[1])
const ctx = new Context()
let starts = 0, stops = 0, version = 0, remove
const handles = [], samples = []
ctx.set(names[1], 1)
for (let i = 0; i < size; i++) {
    handles.push(ctx.inject(names, sub => {
        assert.equal(sub.get(names[0]), version)
        assert.equal(sub.get(names[1]), 1)
        starts++
        sub.effect(() => () => { stops++ })
    }))
}
assert.equal(starts, 0)
for (; version <= warmup + rounds; version++) {
    const begin = performance.now()
    if (version) remove()
    remove = ctx.set(names[0], version)
    samples.push(performance.now() - begin)
    assert.equal(starts, (version + 1) * size)
    assert.equal(stops, version * size)
    await new Promise(resolve => setImmediate(resolve))
}
for (const handle of handles) handle.dispose()
assert.equal(starts, stops)
console.log(JSON.stringify(samples.slice(-rounds)))
"""


def cordis(project: Path, size: int) -> list[float]:
    args = json.dumps([size, _ROUNDS, _WARMUP, _NAMES])
    result = subprocess.run(
        ["node", "--input-type=module", "-e", _NODE, args],
        cwd=project,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return json.loads(result.stdout)


def report(name: str, size: int, samples: list[float]) -> None:
    assert len(samples) == _ROUNDS
    p95 = statistics.quantiles(samples, n=100, method="inclusive")[94]
    print(f"{name} consumers={size} p50_ms={statistics.median(samples):.4f} p95_ms={p95:.4f}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cordis-project", type=Path)
    options = parser.parse_args()
    logger.remove()
    for count in (1, 128):
        report("DriFox", count, drifox(count))
        if options.cordis_project:
            report("Cordis", count, cordis(options.cordis_project, count))
