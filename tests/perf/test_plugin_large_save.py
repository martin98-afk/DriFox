"""大工具连续冷编辑，测量真实 watchfiles 到可用、主线程分派和 Qt 心跳。"""

from statistics import median, quantiles
from time import perf_counter

import pytest
from PyQt5.QtCore import QEventLoop, QTimer

from app.plugins.loaders import plugin_tool_loader as tools
from app.tools.registry import ToolRegistry
from tools.eol_guard import write_text_keep_eol


@pytest.mark.perf
def test_large_tool_save(plugin_reload_host, monkeypatch, qtbot):
    pm, svc = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR / "large"
    manifest = root / ".drifox-plugin" / "plugin.json"
    manifest.parent.mkdir(parents=True)
    write_text_keep_eol(manifest, '{"name":"large","capabilities":[]}')
    source = root / "tools" / "entry.py"
    source.parent.mkdir()
    body = "".join(f"def helper_{i}(x):\n    return (x + {i}) * 7 - 1\n" for i in range(1500))
    body += (
        "def register(registry):\n"
        "    registry.register('large_probe', {'description':'probe','parameters':"
        "{'type':'object','properties':{}}}, impl=lambda: helper_0(VERSION), danger='safe')\n"
    )
    body += f"# {root}\n"
    registry = ToolRegistry()
    watcher = tools.PluginToolWatcher(registry, roots=[pm._SYSTEM_PLUGIN_DIR])
    monkeypatch.setattr(tools, "ensure_plugin_tool_watcher", lambda: watcher)
    loop = QEventLoop()
    monkeypatch.setattr(svc, "emit_plugin_changed", lambda *args: loop.quit())
    write_text_keep_eol(source, body + "VERSION = 0\n")
    assert svc._do_single_reload("large", "tools")["tools"]
    reload = svc._do_single_reload
    costs, delays, gaps = [], [], []
    ticks = []

    def measure(*args):
        start = perf_counter()
        result = reload(*args)
        costs.append((perf_counter() - start) * 1000)
        return result

    timer = QTimer()
    timer.timeout.connect(lambda: ticks.append(perf_counter()))
    monkeypatch.setattr(svc, "_do_single_reload", measure)
    svc._start_plugin_watcher()
    svc._watcher_baseline_until = svc._suppress_watcher_until = 0
    svc._watcher_suppress_refs = 0
    try:
        for _ in range(20):
            write_text_keep_eol(source, body + "VERSION = 0\n")
            qtbot.wait(300)
            if costs:
                break
        assert costs
        costs.clear()
        timer.start(2)
        for version in range(1, 16):
            start = perf_counter()
            ticks[:] = [start]
            write_text_keep_eol(source, body + f"VERSION = {version}\n")
            timeout = QTimer()
            timeout.setSingleShot(True)
            timeout.timeout.connect(loop.quit)
            timeout.start(5000)
            loop.exec_()
            assert timeout.isActive() and registry.get("large_probe").impl() == version * 7 - 1
            timeout.stop()
            delays.append((perf_counter() - start) * 1000)
            ticks.append(perf_counter())
            gaps.append(max(b - a for a, b in zip(ticks, ticks[1:])) * 1000)
        assert len(costs) == len(delays)
        for key, values in (("dispatch", costs), ("delivery", delays), ("qt_gap", gaps)):
            p95 = quantiles(values, n=100, method="inclusive")[94]
            print(f"large-{key} p50_ms={median(values):.2f} p95_ms={p95:.2f} max_ms={max(values):.2f}")
    finally:
        timer.stop()
        svc._stop_plugin_watcher()
        watcher.unload_plugin("large")
