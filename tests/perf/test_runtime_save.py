"""运行时组件连续保存。使用真实 watchfiles、Qt 队列和磁盘插件。"""

from statistics import median, quantiles
from time import perf_counter

import pytest
from PyQt5.QtCore import QEventLoop, QTimer

from plugins.runtime_bridge.registries.loop_policy_registry import LoopPolicyRegistry
from plugins.extension_host.loaders import runtime_component_loader as runtime
from tools.eol_guard import write_text_keep_eol as write


@pytest.mark.perf
def test_runtime_save(plugin_reload_host, monkeypatch, qtbot):
    pm, svc = plugin_reload_host
    name = "runtime-save"
    directory = pm._SYSTEM_PLUGIN_DIR / name
    manifest = directory / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    write(manifest, '{"name":"runtime-save","capabilities":[]}')
    entry = directory / "loop_policies/main.py"
    entry.parent.mkdir()
    body = "".join(f"def helper{i}(v): return v + {i}\n" for i in range(1200))
    policy = (
        "class Policy:\n    id = 'main'\n    version = VERSION\ndef register(registry): registry.register(Policy())\n"
    )
    for n in range(3):
        write(entry.with_name(f"peer{n}.py"), body + "VERSION = 0\n" + policy.replace("'main'", f"'peer{n}'"))
    write(entry, "VERSION = 0\n" + policy)
    registry = LoopPolicyRegistry()
    loader = runtime.RuntimeComponentLoader("loop_policies", registry)
    loader.scan_roots([pm._SYSTEM_PLUGIN_DIR])
    watcher = runtime._RuntimeWatcher(loader, "loop_policies")
    monkeypatch.setattr(runtime, "ensure_runtime_watcher", lambda component: watcher)
    assert svc._do_single_reload(name, "loop_policies")["loop_policies"]
    loop, timeout, pulse = QEventLoop(), QTimer(), QTimer()
    costs, delays, gaps, ticks = [], [], [], []
    reload_one = svc._do_single_reload

    def timed(*args):
        start = perf_counter()
        result = reload_one(*args)
        costs.append((perf_counter() - start) * 1000)
        return result

    monkeypatch.setattr(svc, "_do_single_reload", timed)
    monkeypatch.setattr(svc, "emit_plugin_changed", lambda *args: loop.quit())
    pulse.timeout.connect(lambda: ticks.append(perf_counter()))
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)
    svc._start_plugin_watcher()
    svc._watcher_baseline_until = svc._suppress_watcher_until = 0
    svc._watcher_suppress_refs = 0
    try:
        for i in range(10):
            write(entry, f"VERSION = {-1 - i}\n" + policy)
            qtbot.wait(300)
            if costs:
                break
        assert costs
        costs.clear()
        pulse.start(2)
        for version in range(1, 17):
            start = perf_counter()
            ticks[:] = [start]
            write(entry, body + f"VERSION = {version}\n" + policy)
            timeout.start(5000)
            loop.exec_()
            ticks.append(perf_counter())
            assert timeout.isActive()
            timeout.stop()
            current = registry.policies()
            assert current["main"].version == version
            assert all(current[f"peer{n}"].version == 0 for n in range(3))
            delays.append((ticks[-1] - start) * 1000)
            gaps.append(max(b - a for a, b in zip(ticks, ticks[1:])) * 1000)
        assert len(costs) == len(delays)
        for label, series in (("dispatch", costs), ("delivery", delays), ("gap", gaps)):
            p95 = quantiles(series[1:], n=100, method="inclusive")[94]
            print(
                f"runtime-{label} first={series[0]:.3f} p50={median(series[1:]):.3f} p95={p95:.3f} max={max(series):.3f}"
            )
    finally:
        timeout.stop()
        pulse.stop()
        svc._stop_plugin_watcher()
        loader.unload_plugin(name)
