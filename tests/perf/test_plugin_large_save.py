"""大工具连续冷编辑，测量真实 watchfiles 到可用、主线程分派和 Qt 心跳。"""

from statistics import median, quantiles
from time import perf_counter

import pytest
from PyQt5.QtCore import QEventLoop, QTimer

from plugins.tool_runtime.loaders import plugin_tool_loader as tools
from plugins.tool_runtime.toolkit.registry import ToolRegistry
from tools.eol_guard import write_text_keep_eol


@pytest.mark.perf
@pytest.mark.parametrize("entries", [1, 32])
def test_large_tool_save(plugin_reload_host, monkeypatch, qtbot, entries):
    pm, svc = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR / "large"
    manifest = root / ".drifox-plugin" / "plugin.json"
    manifest.parent.mkdir(parents=True)
    option = ',"tool_reload":"independent"' if entries > 1 else ""
    write_text_keep_eol(manifest, '{"name":"large","capabilities":[]' + option + "}")
    source = root / "tools" / "entry.py"
    source.parent.mkdir()
    body = "".join(f"def helper_{i}(x):\n    return (x + {i}) * 7 - 1\n" for i in range(1500 if entries == 1 else 550))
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
    for i in range(1, entries):
        sibling = source.with_name(f"peer_{i}.py")
        write_text_keep_eol(sibling, body.replace("large_probe", f"peer_{i}") + f"VERSION = {i}\n")
    assert svc._do_single_reload("large", "tools")["tools"]
    peers = {f"peer_{i}": registry.get(f"peer_{i}") for i in range(1, entries)}
    reload = svc._do_single_reload
    costs, delays, gaps, finished = [], [], [], []
    ticks = []

    def probe_value():
        tool = registry.get("large_probe")
        assert tool is not None and tool.impl is not None
        return tool.impl()

    def measure(*args):
        start = perf_counter()
        result = reload(*args)
        finished.append(perf_counter())
        costs.append((finished[-1] - start) * 1000)
        return result

    timer = QTimer()
    timer.timeout.connect(lambda: ticks.append(perf_counter()))
    monkeypatch.setattr(svc, "_do_single_reload", measure)
    svc._start_plugin_watcher()
    svc._watcher_baseline_until = svc._suppress_watcher_until = 0
    svc._watcher_suppress_refs = 0
    try:
        timer.start(2)
        for warmup in range(1, 21):
            start = perf_counter()
            ticks[:] = [start]
            write_text_keep_eol(source, body + f"VERSION = -{warmup}\n")
            qtbot.wait(300)
            if costs:
                break
        else:
            pytest.fail("未收到大型工具入口的首次重载")
        assert probe_value() == -warmup * 7 - 1
        # 首次监听交付包含创建独立解释器的成本，统计区间截止到分派完成。
        first = [tick for tick in ticks if tick < finished[0]] + [finished[0]]
        gap = max(b - a for a, b in zip(first, first[1:]))
        print(f"first-tool delivery_ms={(finished[0] - start) * 1000:.2f} qt_gap_ms={gap * 1000:.2f}")
        costs.clear()
        for version in range(1, 16):
            start = perf_counter()
            ticks[:] = [start]
            write_text_keep_eol(source, body + f"VERSION = {version}\n")
            timeout = QTimer()
            timeout.setSingleShot(True)
            timeout.timeout.connect(loop.quit)
            timeout.start(5000)
            loop.exec_()
            assert timeout.isActive() and probe_value() == version * 7 - 1
            timeout.stop()
            delays.append((perf_counter() - start) * 1000)
            ticks.append(perf_counter())
            gaps.append(max(b - a for a, b in zip(ticks, ticks[1:])) * 1000)
        assert len(costs) == len(delays)
        for name, peer in peers.items():
            assert peer is not None and peer.impl is not None
            assert registry.get(name) is peer
            assert peer.impl() == int(name.split("_")[1]) * 7 - 1
        print(f"watch-entries={entries}")
        for key, values in (("dispatch", costs), ("delivery", delays), ("qt_gap", gaps)):
            p95 = quantiles(values, n=100, method="inclusive")[94]
            print(f"large-{key} p50_ms={median(values):.2f} p95_ms={p95:.2f} max_ms={max(values):.2f}")
    finally:
        timer.stop()
        svc._stop_plugin_watcher()
        watcher.unload_plugin("large")
