"""通过真实 CLI 向 Node.js 服务逐批发送 1 至 1,000,000，核验每批和总结果。

首批从启动 plugin run 前到收到首个已验证的结果。后续各批从生成数组前到验证结束。
总时间包括启动、所有批次和进程退出，不含创建模板。每批收到响应后才发送下一批。
"""

import argparse
import asyncio
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
CLI = [sys.executable, ROOT / "cli.py", "plugin"]
COUNT = 1_000_000


async def measure(service, env, node, batch):
    samples = []
    count, total, low, high = 0, 0, COUNT, 0
    command = [*CLI, "run", service, "summarize", "--jsonl", "--runtime", node]
    start = perf_counter()
    proc = await asyncio.create_subprocess_exec(
        *command, cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    )
    try:
        assert proc.stdin is not None and proc.stdout is not None
        async with asyncio.timeout(90):
            for line, first in enumerate(range(1, COUNT + 1, batch), 1):
                begin = perf_counter() if line > 1 else start
                last = min(first + batch - 1, COUNT)
                values = range(first, last + 1)
                payload = json.dumps([list(values)], separators=(",", ":")).encode()
                proc.stdin.write(payload + b"\n")
                await proc.stdin.drain()
                reply = json.loads(await proc.stdout.readline())
                expected = {"count": len(values), "sum": (first + last) * len(values) // 2, "min": first, "max": last}
                if reply != {"ok": True, "line": line, "result": expected}:
                    raise RuntimeError(f"第 {line} 批返回错误或统计不一致 {reply}")
                result = reply["result"]
                count += result["count"]
                total += result["sum"]
                low, high = min(low, result["min"]), max(high, result["max"])
                samples.append((perf_counter() - begin) * 1000)
            proc.stdin.close()
            if await proc.stdout.readline() or await proc.wait():
                raise RuntimeError("服务多返回一行或退出异常")
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    elapsed = perf_counter() - start
    if (count, total, low, high) != (COUNT, COUNT * (COUNT + 1) // 2, 1, COUNT):
        raise RuntimeError("总结果不一致")
    warm = samples[1:]
    return {
        "batch_size": batch,
        "batches": len(samples),
        "count": count,
        "sum": total,
        "min": low,
        "max": high,
        "first_ms": round(samples[0], 3),
        "warm_p50_ms": round(statistics.median(warm), 3),
        "warm_p95_ms": round(statistics.quantiles(warm, n=100, method="inclusive")[94], 3),
        "total_ms": round(elapsed * 1000, 3),
        "values_per_second": round(count / elapsed),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", type=int, default=10000, help="每批整数个数，100 至 250000")
    parser.add_argument("--node", default=shutil.which("node"), help="本机 Node.js 可执行文件路径")
    args = parser.parse_args()
    if not args.node or not 100 <= args.batch <= 250000:
        parser.error("需要可用的 Node.js 和 100 至 250000 之间的批量")
    node = Path(args.node).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="drifox-batches-") as directory:
        root = Path(directory).resolve()
        service = root / "stats"
        env = dict(os.environ, DRIFOX_DATA_DIR=str(root / "state"), QT_QPA_PLATFORM="offscreen")
        create = [*CLI, "init", service, "--template", "data"]
        subprocess.run(create, cwd=ROOT, env=env, check=True, timeout=30, capture_output=True)
        print(json.dumps(asyncio.run(measure(service, env, node, args.batch))))


if __name__ == "__main__":
    main()
