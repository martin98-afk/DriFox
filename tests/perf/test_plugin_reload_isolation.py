"""局部更新的宿主成本，真实 UI 注册、Qt 心跳和独立能力提供者变更。"""

from statistics import median, quantiles
from time import perf_counter

import pytest
from PyQt5.QtCore import QEventLoop, QTimer

from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from tools.eol_guard import write_text_keep_eol


def _report(label, samples):
    p95 = quantiles(samples, n=100, method="inclusive")[94]
    print(f"{label} p50_ms={median(samples):.3f} p95_ms={p95:.3f} max_ms={max(samples):.3f}")


@pytest.mark.perf
def test_changed_child_with_large_entry(qapp, tmp_path):
    registry = UIPluginRegistry()
    name = "large-entry"
    ui = tmp_path / "ui"
    ui.mkdir()
    source = "from .child import version\n" + "".join(f"def label{i}(v): return str(v + {i})\n" for i in range(500))
    source += (
        "def register_ui(registry):\n"
        "    registry['ui.slots']('register', slot='toolbar:input', entry_id='live', tooltip=label0(version))\n"
    )
    write_text_keep_eol(ui / "__init__.py", source)
    timings, waits = [], []
    try:
        for version in range(26):
            write_text_keep_eol(ui / "child.py", f"version = {version}\n")
            loop = QEventLoop()
            QTimer.singleShot(0, loop.quit)
            start = perf_counter()
            assert registry.reload_plugin(name, tmp_path)
            timings.append((perf_counter() - start) * 1000)
            loop.exec_()
            waits.append((perf_counter() - start) * 1000)
            assert [b.tooltip for b in registry.get_input_buttons()] == [str(version)]
    finally:
        registry.unload_plugin(name)
    _report("changed-child", timings[1:])
    _report("changed-child-qt", waits[1:])


@pytest.mark.perf
def test_unrelated_provider_change(qapp):
    reg = CapabilityRegistry()
    reg.register("session.read", lambda _: object())
    args = [dict(plugin=f"p-{i}", surface="ui", host=None, declared={"session.read"}) for i in range(200)]
    timings = []
    for _ in range(26):
        pools = [reg.build_pool(**kw) for kw in args]
        previous = [pool["session.read"] for pool in pools]
        start = perf_counter()
        reg.register("session.write", lambda _: object())
        current = [pool["session.read"] for pool in pools]
        timings.append((perf_counter() - start) * 1000)
        assert current == previous
    _report("unrelated-200", timings[1:])


@pytest.mark.perf
def test_many_slices(plugin_reload_host, monkeypatch):
    """隔离调度器开销，每次只允许一个插件执行，计时不包括定时器睡眠。"""
    _, svc = plugin_reload_host
    monkeypatch.setattr(svc, "_RELOAD_BUDGET_MS", 0)
    callbacks, seen, timings = [], [], []
    monkeypatch.setattr(svc, "_arm_reload_timer", lambda delay: callbacks.append(svc._do_debounced_reload))
    monkeypatch.setattr(svc, "_do_single_reload", lambda p, c: {c: True})
    monkeypatch.setattr(svc, "emit_plugin_changed", lambda result, name: seen.append(name))
    targets = {(f"demo-{i}", "ui") for i in range(96)}
    for _ in range(26):
        seen.clear()
        svc._pending_reload_targets = targets.copy()
        start = perf_counter()
        svc._do_debounced_reload()
        while callbacks:
            callbacks.pop()()
        timings.append((perf_counter() - start) * 1000)
        assert sorted(seen) == sorted(p for p, _ in targets)
    _report("slices-96", timings[1:])


@pytest.mark.perf
@pytest.mark.parametrize("target", ["entry", "child"])
def test_changed_large_ui_entry(plugin_reload_host, monkeypatch, qtbot, target):
    """真实文件通知到新按钮可见，分开记录主线程分派和事件循环最大间隔。"""
    pm, svc = plugin_reload_host
    name = "large-ui"
    root = pm._SYSTEM_PLUGIN_DIR / name
    manifest = root / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    write_text_keep_eol(manifest, '{"name":"large-ui","capabilities":["ui.slots"]}')
    entry = root / "ui" / "__init__.py"
    entry.parent.mkdir()
    source = "".join(f"def label{i}(v): return str(v + {i})\n" for i in range(500))
    registration = (
        "def register_ui(registry):\n    registry['ui.slots']('register', slot='toolbar:input', entry_id='live', tooltip=label0(version))\n"
    )
    if target == "child":
        write_text_keep_eol(entry, "from .child import label0, version\n" + registration)
        entry = entry.with_name("child.py")
        source += "".join(f"def child{i}(v): return v + {i}\n" for i in range(1500))
    else:
        source += registration
    registry = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", registry)
    write_text_keep_eol(entry, source + "version = 0\n")
    assert svc._do_single_reload(name, "ui")["ui"]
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
        # 用小文件确认监听已启动，首次大模块编辑单独计入解释器创建成本。
        warmup = "def label0(v): return str(v)\nversion = 0\n"
        if target == "entry":
            warmup += registration
        for _ in range(10):
            write_text_keep_eol(entry, warmup)
            qtbot.wait(300)
            if costs:
                break
        assert costs
        costs.clear()
        pulse.start(2)
        for version in range(1, 17):
            start = perf_counter()
            ticks[:] = [start]
            write_text_keep_eol(entry, source + f"version = {version}\n")
            timeout.start(5000)
            loop.exec_()
            ticks.append(perf_counter())
            assert timeout.isActive()
            timeout.stop()
            assert [b.tooltip for b in registry.get_input_buttons()] == [str(version)]
            delays.append((ticks[-1] - start) * 1000)
            gaps.append(max(b - a for a, b in zip(ticks, ticks[1:])) * 1000)
        assert len(costs) == len(delays)
        print(f"ui-{target}-first dispatch_ms={costs[0]:.3f} delivery_ms={delays[0]:.3f} qt_gap_ms={gaps[0]:.3f}")
        _report(f"ui-{target}-dispatch", costs[1:])
        _report(f"ui-{target}-delivery", delays[1:])
        _report(f"ui-{target}-qt-gap", gaps[1:])
    finally:
        timeout.stop()
        pulse.stop()
        svc._stop_plugin_watcher()
        registry.unload_plugin(name)
