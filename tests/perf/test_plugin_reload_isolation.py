"""局部更新的宿主成本，真实 UI 注册、Qt 心跳和独立能力提供者变更。"""

from statistics import median, quantiles
from time import perf_counter

import pytest
from PyQt5.QtCore import QEventLoop, QTimer

from app.plugins.capabilities.registry import CapabilityRegistry
from app.plugins.registries.ui_plugin_registry import UIPluginRegistry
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
    source = "from .child import version\n" + "".join(
        f"def label{i}(v): return str(v + {i})\n" for i in range(500)
    )
    source += (
        "def register_ui(registry):\n"
        "    registry.register_input_button('large-entry', 'live', tooltip=label0(version))\n"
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
