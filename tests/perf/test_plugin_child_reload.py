"""真实 UI 子模块连续保存与能力授权变更基准。"""

from statistics import median, quantiles
from time import perf_counter

import pytest
from PyQt5.QtCore import QEventLoop, QTimer

from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from tools.eol_guard import write_text_keep_eol as write


def _report(label, samples):
    p95 = quantiles(samples, n=100, method="inclusive")[94]
    print(f"{label} p50_ms={median(samples):.3f} p95_ms={p95:.3f} max_ms={max(samples):.3f}")


@pytest.mark.perf
def test_changed_large_ui_child(plugin_reload_host, monkeypatch, qtbot):
    pm, svc = plugin_reload_host
    name = "child-edit"
    root = pm._SYSTEM_PLUGIN_DIR / name
    manifest = root / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    write(manifest, '{"name":"child-edit","api_version":2,"capabilities":["ui.slots"]}')
    child = root / "ui/widgets/button.py"
    child.parent.mkdir(parents=True)
    write(
        root / "ui/__init__.py",
        "from .widgets.button import title\n"
        "def register_ui(registry):\n"
        "    registry['ui.slots']('register', slot='toolbar:input', entry_id='version', tooltip=title)\n",
    )
    body = "".join(f"def label{i}(v): return str(v + {i})\n" for i in range(1200))
    write(child, body + "title = label0(0)\n")
    registry = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", registry)
    assert svc._do_single_reload(name, "ui")["ui"]
    ticks, costs, delays, gaps = [], [], [], []
    loop, pulse, timeout = QEventLoop(), QTimer(), QTimer()
    pulse.timeout.connect(lambda: ticks.append(perf_counter()))
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)
    original = svc._do_single_reload

    def timed(*args):
        start = perf_counter()
        result = original(*args)
        costs.append((perf_counter() - start) * 1000)
        return result

    monkeypatch.setattr(svc, "_do_single_reload", timed)
    monkeypatch.setattr(svc, "emit_plugin_changed", lambda *args: loop.quit())
    svc._start_plugin_watcher()
    svc._watcher_baseline_until = svc._suppress_watcher_until = 0
    svc._watcher_suppress_refs = 0
    try:
        for _ in range(10):
            write(child, body + "title = label0(0)\n")
            qtbot.wait(300)
            if costs:
                break
        assert costs
        costs.clear()
        pulse.start(2)
        for version in range(1, 16):
            ticks[:] = [perf_counter()]
            write(child, body + f"title = label0({version})\n")
            timeout.start(5000)
            loop.exec_()
            ticks.append(perf_counter())
            assert timeout.isActive()
            timeout.stop()
            assert [b.tooltip for b in registry.get_input_buttons()] == [str(version)]
            delays.append((ticks[-1] - ticks[0]) * 1000)
            gaps.append(max(b - a for a, b in zip(ticks, ticks[1:])) * 1000)
        assert len(costs) == len(delays)
        for label, series in (("dispatch", costs), ("delivery", delays), ("gap", gaps)):
            _report("ui-child-" + label, series)
    finally:
        timeout.stop()
        pulse.stop()
        svc._stop_plugin_watcher()
        registry.unload_plugin(name)


@pytest.mark.perf
def test_targeted_authorization_change(monkeypatch, qapp):
    reg = CapabilityRegistry()
    reg.register("session.read", lambda _: 1)
    permissions = frozenset({"session.read"})
    monkeypatch.setattr(reg, "resolve_declared", lambda _: permissions)
    calls, timings = [], []
    try:
        for i in range(400):
            pool = reg.build_pool(plugin=f"p-{i}", surface="ui", host=object())
            for _ in range(5):
                pool.inject("session.read", lambda _: calls.append(1) or (lambda: calls.append(-1)))
        assert len(calls) == 2000
        for i in range(51):
            start = perf_counter()
            reg.invalidate_declared(f"p-{i}")
            timings.append((perf_counter() - start) * 1000)
        assert len(calls) == 2000
        permissions = frozenset()
        reg.invalidate_declared("p-0")
        assert calls[2000:] == [-1] * 5
        _report("grant-update", timings[1:])
    finally:
        reg.clear()
