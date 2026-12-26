"""固定规模的事件路由与多组件主线程重载基准。"""

import json
from statistics import median, quantiles
from time import perf_counter

import pytest
from PyQt5.QtCore import QEventLoop, QTimer

from app.plugins.kernel import get_reloader_registry
from tools.eol_guard import write_text_keep_eol


def _report(label, samples):
    p95 = quantiles(samples, n=100, method="inclusive")[94]
    print(f"{label} p50_ms={median(samples):.2f} p95_ms={p95:.2f} max_ms={max(samples):.2f}")


@pytest.mark.perf
def test_event_routing(plugin_reload_host):
    pm, svc = plugin_reload_host
    roots = {svc._normalize_watch_path(pm._SYSTEM_PLUGIN_DIR / f"demo-{n}"): f"demo-{n}" for n in range(48)}
    changes = [(2, f"{root}/ui/page{i}.py") for root in roots for i in range(10)]
    seen = []
    svc._hot_reload_requested.connect(lambda name, component: seen.append((name, component)))
    samples = []
    for _ in range(12):
        seen.clear()
        start = perf_counter()
        assert svc._emit_precise_known_changes(changes, roots)
        samples.append((perf_counter() - start) * 1000)
        assert sorted(seen) == sorted((name, "ui") for name in roots.values())
    _report("route-480", samples)


@pytest.mark.perf
def test_plugin_batch_cost(plugin_reload_host, monkeypatch):
    pm, svc = plugin_reload_host
    names = [f"probe-{i}" for i in range(16)]
    components = ("commands", "skills", "ui")
    for name in names:
        root = pm._SYSTEM_PLUGIN_DIR / name
        manifest = root / ".drifox-plugin" / "plugin.json"
        manifest.parent.mkdir(parents=True)
        write_text_keep_eol(manifest, json.dumps({"name": name, "api_version": 2, "capabilities": []}))
        for component in components:
            (root / component).mkdir()
        write_text_keep_eol(root / "ui" / "__init__.py", "")
        pm.rescan_plugin(name)
    calls, scans, emitted = [], [], []
    for component in components:
        get_reloader_registry().register(component, lambda ctx: calls.append((ctx.plugin_name, ctx.component)) or True)
    rescan = pm.rescan_plugin
    monkeypatch.setattr(pm, "rescan_plugin", lambda name: scans.append(name) or rescan(name))
    monkeypatch.setattr(svc, "emit_plugin_changed", lambda result, name: emitted.append(name))
    samples, stalls = [], []
    for _ in range(25):
        calls.clear()
        scans.clear()
        emitted.clear()
        targets = {(name, component) for name in names for component in components}
        svc._pending_reload_targets = targets.copy()
        loop = QEventLoop()
        start = perf_counter()
        QTimer.singleShot(0, loop.quit)
        svc._do_debounced_reload()
        loop.exec_()
        stalls.append((perf_counter() - start) * 1000)
        while svc._reload_pending and perf_counter() - start < 3:
            loop.processEvents()
        samples.append((perf_counter() - start) * 1000)
        assert set(calls) == targets and len(calls) == len(targets)
        assert sorted(emitted) == sorted(names)
        assert sorted(scans) == sorted(names)
    _report(f"batch-48 scans={len(scans)}", samples)
    _report("first-qt-turn", stalls)
