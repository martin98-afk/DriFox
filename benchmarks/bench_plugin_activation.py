"""相同的独立服务分发目录，比较立即启动与按需启动。仅在临时目录运行。"""

import asyncio
import json
import multiprocessing
import statistics
import tempfile
import time
from pathlib import Path

import psutil

from drifox_zero import PluginManager
from tools.eol_guard import write_text_keep_eol as write

ENTRY = """
import os
def register_services(pool):
    pool.provide("service.worker{index}:ping", os.getpid)
"""


async def measure(lazy, count=12, *, immediate=False):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        for index in range(count):
            name = f"worker{index}"
            manifest = root / name / ".drifox-plugin/plugin.json"
            entry = root / name / "services/__init__.py"
            manifest.parent.mkdir(parents=True)
            entry.parent.mkdir()
            process = {"actions": ["ping"]}
            if lazy:
                process.update(lazy=True, idle_timeout_ms=500)
            write(entry, ENTRY.format(index=index))
            write(
                manifest,
                json.dumps(
                    dict(
                        name=name,
                        capabilities=[f"service.{name}:ping"],
                        service_process=process,
                    )
                ),
            )
        manager = PluginManager(root)
        now = time.perf_counter
        started = now()
        try:
            ctx = manager.start()
            registered = now()
            workers = [ctx.registry._service_scopes[f"worker{i}"].worker for i in range(count)]

            def processes():
                return [
                    child.pid
                    for child in multiprocessing.active_children()
                    if child.name.startswith("services-") and child.is_alive()
                ]

            def rss_mib(pids):
                return sum(psutil.Process(pid).memory_info().rss for pid in pids) / (1024 * 1024)

            ping = ctx["worker0:ping"]
            if immediate:
                await ping()
                return {"immediate_ms": (now() - started) * 1000}

            while any(w.snapshot()["pending"] for w in workers):
                assert now() - started < 20
                await asyncio.sleep(0.001)
            settled = now()
            assert all(w.snapshot()["ready"] and not w.snapshot()["error"] for w in workers)
            before = len(processes())
            called = now()
            first = await ping()
            answered = now()
            samples = []
            for _ in range(50):
                start = now()
                assert await ping() == first
                samples.append((now() - start) * 1000)
            active = processes()
            assert first in active
            during = len(active)
            active_mib = rss_mib(active)
            await asyncio.sleep(1.25)
            remaining = processes()
            after = len(remaining)
            idle_mib = rss_mib(remaining)
            assert (before, during, after) == ((0, 1, 0) if lazy else (count, count, count))
            start = now()
            assert (await ping() != first) is lazy
            return dict(
                register_ms=(registered - started) * 1000,
                settled_ms=(settled - started) * 1000,
                first_ms=(answered - called) * 1000,
                total_ms=(answered - started) * 1000,
                warm_ms=statistics.median(samples),
                warm_p95_ms=sorted(samples)[47],
                next_ms=(now() - start) * 1000,
                before=before,
                during=during,
                after=after,
                active_rss_mib=active_mib,
                idle_rss_mib=idle_mib,
            )
        finally:
            manager.close()


async def main():
    results = {False: [], True: []}
    for mode in (False, True, True, False, False, True):
        sample = await measure(mode)
        await asyncio.sleep(0.35)
        sample.update(await measure(mode, immediate=True))
        results[mode].append(sample)
        print("lazy" if mode else "eager", json.dumps(sample), flush=True)
        await asyncio.sleep(0.35)
    for mode, rows in results.items():
        print(
            "median",
            "lazy" if mode else "eager",
            {key: round(statistics.median(row[key] for row in rows), 3) for key in rows[0]},
        )


if __name__ == "__main__":
    asyncio.run(main())
