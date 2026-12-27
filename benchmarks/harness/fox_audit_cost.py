"""相同的长上下文和工具定义逐步追加，计入账本生成、验证、压缩、SQLite 持久化。"""

import argparse
import gc
import json
import statistics
import tempfile
import time
import tracemalloc
from pathlib import Path

import orjson

from fox_runtime.governance import BoundAudit, RunJournal


def trial(journal, steps, number):
    audit = BoundAudit("benchmark")
    audit.run_id = str(number)
    tools = [("tool_schema", "", f"t{i}", 80 + i) for i in range(32)]
    history = [("system", "", "system", 2000)]
    for i in range(steps):
        audit.step = i + 1
        history.extend((("assistant", "", f"assistant{i}", 50), ("tool", str(i), f"read{i}", 160)))
        audit.project("send", history, history, tools, policy="test")
    audit.finish("completed")
    journal.put(audit.export(native=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--steps", type=int, default=64)
    parser.add_argument("--repeat", type=int, default=9)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        journal = RunJournal(Path(tmp) / "runs.db", encode=orjson.dumps)
        try:
            elapsed = []
            for n in range(args.repeat + 1):
                gc.collect()
                start = time.perf_counter_ns()
                trial(journal, args.steps, n)
                elapsed.append((time.perf_counter_ns() - start) / 1e6)
            tracemalloc.start()
            trial(journal, args.steps, "peak")
            peak = tracemalloc.get_traced_memory()[1]
            tracemalloc.stop()
            row = journal.get("peak")
            assert row and len(row["ledgers"]) == args.steps
            assert all(len(entry["request_routes"]) == 2 * entry["step"] + 33 for entry in row["ledgers"])
            print(
                json.dumps(
                    dict(
                        steps=args.steps,
                        samples_ms=elapsed[1:],
                        median_ms=statistics.median(elapsed[1:]),
                        python_peak_bytes=peak,
                    )
                )
            )
        finally:
            journal.close()


if __name__ == "__main__":
    main()
