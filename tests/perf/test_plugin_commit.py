"""真实磁盘定向重扫与独立服务换代。报告调度成本、消费者启动次数和过渡状态。"""

from contextlib import ExitStack
from statistics import median, quantiles
from time import perf_counter

import pytest
from PyQt5.QtCore import QEventLoop, QTimer

from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.extension_host import reload_events
from plugins.extension_host.managers.plugin_manager import PluginInfo
from tools.eol_guard import write_text_keep_eol


def _report(label, samples):
    tail = quantiles(samples, n=100, method="inclusive")[94]
    print(f"{label} p50_ms={median(samples):.3f} p95_ms={tail:.3f}")


@pytest.mark.perf
def test_indexed_edit(plugin_reload_host, monkeypatch):
    pm, svc = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR / "edited"
    manifest = root / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    write_text_keep_eol(manifest, '{"name":"edited","capabilities":[]}')
    (root / "skills").mkdir()
    path = root / "skills" / "SKILL.md"
    for i in range(512):
        name = f"peer-{i}"
        pm._plugins[name] = PluginInfo(name, {"name": name}, root.parent / name)
    pm.rescan_plugin("edited")
    svc._watcher_prefixes_ref = [svc._build_plugin_path_index()]
    seen, costs, gaps = [], [], []
    monkeypatch.setattr(svc, "emit_plugin_changed", lambda result, name: seen.append(name))
    for i in range(27):
        write_text_keep_eol(path, str(i))
        loop = QEventLoop()
        QTimer.singleShot(0, loop.quit)
        start = perf_counter()
        groups, unknown = reload_events.partition([(2, str(path))], svc._watcher_prefixes_ref[0])
        costs.append((perf_counter() - start) * 1000)
        assert not unknown and list(groups) == ["edited"]
        svc._pending_reload_targets = {("edited", "skills")}
        start = perf_counter()
        svc._do_debounced_reload()
        loop.exec_()
        gaps.append((perf_counter() - start) * 1000)
        assert seen.pop() == "edited"
    _report("route-1-of-513", costs[2:])
    _report("edit-qt-1-of-513", gaps[2:])


@pytest.mark.perf
def test_optional_consumers():
    reg = CapabilityRegistry()
    ids = tuple(f"service.store:item{i}" for i in range(4))
    calls, timings = [], []

    def replace(version):
        with ExitStack() as cleanup, reg.stage_reload("store", cleanup, surface="tool") as publish:
            candidate = reg.build_pool(plugin="store", surface="tool", host=None, declared=ids)
            for cid in ids:
                candidate.provide(cid, lambda v=version: v)
            with publish():
                pass

    try:
        replace(0)
        for i in range(128):
            pool = reg.build_pool(plugin=f"p-{i}", surface="tool", host=None, declared=ids)
            pool.inject([], lambda ready: calls.append(tuple(fn() for fn in ready.values())), optional=ids)
        for version in range(1, 27):
            calls.clear()
            start = perf_counter()
            replace(version)
            timings.append((perf_counter() - start) * 1000)
            assert calls == [(version,) * len(ids)] * 128
        _report(f"optional-128 setups={len(calls)}", timings[1:])
    finally:
        reg.clear()
