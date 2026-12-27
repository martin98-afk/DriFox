"""隔离测量监听预处理和主线程提交时间。用真实模块、现有实例和同长源码反复替换。"""

from __future__ import annotations

import statistics
import sys
import tempfile
import types
from pathlib import Path
from time import perf_counter_ns

from drifox_zero import configure
from tools.eol_guard import write_text_keep_eol


def measure_session_snapshot(directory, module, live_source):
    """模拟一个旧会话跨越同模块的批量函数发布，只计已预处理后的主线程操作。"""
    import json
    import tracemalloc

    from drifox_zero import turns

    old = turns.Version()
    path = directory / "view.py"
    source = path.read_text(encoding="utf-8")
    write_text_keep_eol(path, source.replace("return 0", "return 1"))
    live_source.prepare_changes("sample", directory, [path])
    trace = "--memory" in sys.argv
    if trace:
        tracemalloc.start()
    start = perf_counter_ns()
    try:
        published = live_source.refresh("sample", directory, [path], lambda: False)
        assert published
        elapsed = (perf_counter_ns() - start) / 1e6
        peak = tracemalloc.get_traced_memory()[1] if trace else None
    finally:
        if trace:
            tracemalloc.stop()
    receipt = live_source.reload_status("sample")
    assert receipt["definitions"] == 1000 and receipt["prepared"] == 1
    for i in range(1000):
        function = getattr(module, f"row{i}")
        assert old.run(function) == 0 and function() == 1
    print(json.dumps({"functions": 1000, "commit_ms": round(elapsed, 2), "peak_bytes": peak}))


def main():
    versioned = "--session" in sys.argv
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        directory = root / "plugins" / "sample"
        for name, body in (
            ("services/__init__.py", ""),
            (
                ".drifox-plugin/plugin.json",
                '{"name":"sample","system_services":{"turn_bound":true},"reload_paths":{"view.py":["services"]}}',
            ),
        ):
            target = directory / name
            target.parent.mkdir(parents=True, exist_ok=True)
            write_text_keep_eol(target, body)
        configure(root)
        from drifox_zero.loaders import live_source

        path = directory / "view.py"
        source = "class View:\n" + "".join(f"    def row{i}(self): return {i}\n" for i in range(500))
        if versioned:
            source = "".join(f"def row{i}(): return 0\n" for i in range(1000))
        write_text_keep_eol(path, source)
        module = types.ModuleType("plugins.sample.view")
        module.__file__ = str(path)
        sys.modules[module.__name__] = module
        try:
            exec(compile(source, str(path), "exec"), vars(module))
            live_source.track_sources()
            if versioned:
                return measure_session_snapshot(directory, module, live_source)
            row = module.View().row499
            for prepare in (False, True):
                timings = []
                for i in range(36):
                    value = 498 + i % 2
                    write_text_keep_eol(path, source.replace("return 499", f"return {value}"))
                    begin = perf_counter_ns()
                    if prepare:
                        live_source.prepare_changes("sample", directory, [path])
                    commit = perf_counter_ns()
                    assert live_source.refresh("sample", directory, [path], lambda: False)
                    end = perf_counter_ns()
                    assert row() == value
                    receipt = live_source.reload_status("sample")
                    assert receipt["definitions"] == 1 and receipt["prepared"] == int(prepare)
                    if i >= 6:
                        timings.append(((commit - begin) / 1e6, (end - commit) / 1e6))
                for phase, samples in zip(("prepare", "commit"), zip(*timings)):
                    p95 = statistics.quantiles(samples, n=100, method="inclusive")[94]
                    print(f"{prepare=} {phase} median_ms={statistics.median(samples):.3f} p95_ms={p95:.3f}")
        finally:
            live_source.clear()
            sys.modules.pop(module.__name__, None)


if __name__ == "__main__":
    main()
