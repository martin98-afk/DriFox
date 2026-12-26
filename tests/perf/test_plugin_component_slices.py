"""一个插件包含多项较慢组件时的分派、事件循环调度机会和实际回调次数。"""

from statistics import median, quantiles
from time import perf_counter, sleep

import pytest
from PyQt5.QtCore import QEventLoop, QTimer

from app.plugins.kernel import get_reloader_registry
from tools.eol_guard import write_text_keep_eol as write


@pytest.mark.perf
def test_component_slice_heartbeat(plugin_reload_host, monkeypatch):
    pm, svc = plugin_reload_host
    name = "slice-demo"
    components = ("agents", "commands", "themes", "skills", "ui", "providers")
    root = pm._SYSTEM_PLUGIN_DIR / name
    (root / ".drifox-plugin").mkdir(parents=True)
    write(root / ".drifox-plugin/plugin.json", '{"name":"slice-demo","capabilities":[]}')
    for component in components:
        (root / component).mkdir()
    write(root / "ui/__init__.py", "")
    write(root / "providers/probe.py", "")
    assert pm.rescan_plugin(name)
    calls, events, spans, gaps = [], [], [], []
    loop = QEventLoop()
    pulse, timeout = QTimer(), QTimer()
    ticks = []
    pulse.timeout.connect(lambda: ticks.append(perf_counter()))
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)

    def simulate(ctx):
        calls.append(ctx.component)
        sleep(0.003)
        return True

    def publish(result, plugin):
        events.append(plugin)
        loop.quit()

    monkeypatch.setattr(svc, "emit_plugin_changed", publish)
    for c in components:
        get_reloader_registry().register(c, simulate)
    try:
        for _ in range(26):
            calls.clear()
            events.clear()
            svc._pending_reload_targets = {(name, c) for c in components}
            timeout.start(3000)
            pulse.start(1)
            QTimer.singleShot(0, svc._do_debounced_reload)
            ticks[:] = [perf_counter()]
            loop.exec_()
            ticks.append(perf_counter())
            pulse.stop()
            assert timeout.isActive() and calls == list(components) and events == [name]
            assert not svc._reload_pending
            timeout.stop()
            spans.append((ticks[-1] - ticks[0]) * 1000)
            gaps.append(max(b - a for a, b in zip(ticks, ticks[1:])) * 1000)
    finally:
        pulse.stop()
        timeout.stop()
    for label, series in (("span", spans[1:]), ("gap", gaps[1:])):
        p95 = quantiles(series, n=100, method="inclusive")[94]
        print(f"multi-{label} p50_ms={median(series):.2f} p95_ms={p95:.2f} max_ms={max(series):.2f}")
