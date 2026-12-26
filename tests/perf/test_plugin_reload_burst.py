"""真实宿主、磁盘插件和 Qt 事件循环的突发重载基准。"""

import json
import statistics
import sys
from time import perf_counter
from types import ModuleType

import pytest
from PyQt5.QtCore import QEventLoop, QTimer

from app.plugins import kernel
from tools.eol_guard import write_text_keep_eol


@pytest.mark.perf
def test_plugin_reload_burst(plugin_reload_host, monkeypatch):
    pm, svc = plugin_reload_host
    names = [f"burst{i}" for i in range(6)]
    for name in names:
        root = pm._SYSTEM_PLUGIN_DIR / name
        manifest = root / ".drifox-plugin" / "plugin.json"
        manifest.parent.mkdir(parents=True)
        write_text_keep_eol(manifest, json.dumps({"name": name, "module_prefixes": [name]}))
        for component in ("skills", "commands"):
            (root / component).mkdir()
        pm.rescan_plugin(name)

    calls, events = [], []
    for component in ("skills", "commands"):
        kernel.get_reloader_registry().register(component, lambda ctx: calls.append(ctx.component) or True)
    monkeypatch.setattr(svc, "emit_plugin_changed", lambda result, name: events.append(name))
    timings, stalls, scans = [], [], []
    rescan = pm.rescan_plugin

    def counted(name):
        scans.append(name)
        return rescan(name)

    monkeypatch.setattr(pm, "rescan_plugin", counted)
    for _ in range(10):
        for name in names:
            module = ModuleType(name)
            module.__file__ = str(pm.get_plugin(name).path / "helper.py")
            monkeypatch.setitem(sys.modules, name, module)
        events.clear()
        calls.clear()
        svc._pending_reload_targets = {(name, comp) for name in names for comp in ("skills", "commands")}
        loop = QEventLoop()
        then = start = perf_counter()
        gaps = []

        def heartbeat():
            nonlocal then
            now = perf_counter()
            gaps.append((now - then) * 1000)
            then = now
            if len(events) == len(names) or now - start > 5:
                loop.quit()
            else:
                QTimer.singleShot(1, heartbeat)

        QTimer.singleShot(0, heartbeat)
        svc._do_debounced_reload()
        loop.exec_()
        assert sorted(events) == names and len(calls) == 2 * len(names)
        assert not any(name in sys.modules for name in names)
        stalls.append(max(gaps))
        timings.append((perf_counter() - start) * 1000)
    assert sorted(scans) == sorted(names * 10)
    print(f"burst p50_ms={statistics.median(timings):.2f} qt_max_gap_ms={max(stalls):.2f} scans={len(scans) / 10}")


@pytest.mark.perf
def test_plugin_path_batch(plugin_reload_host, monkeypatch):
    pm, svc = plugin_reload_host
    prefixes = {str(pm._SYSTEM_PLUGIN_DIR / f"demo{i}").lower(): f"demo{i}" for i in range(80)}
    paths = [(2, f"{root}/ui/part{index}.py") for root in prefixes for index in range(8)]
    seen = []
    svc._hot_reload_requested.connect(lambda name, component: seen.append((name, component)))
    times = []
    for _ in range(5):
        seen.clear()
        start = perf_counter()
        assert svc._emit_precise_known_changes(paths, prefixes)
        times.append((perf_counter() - start) * 1000)
        assert set(seen) == {(name, "ui") for name in prefixes.values()}
    print(f"paths p50_ms={statistics.median(times):.2f}")
