"""真实文件监听与 Qt 调度。轮流保存大型服务入口、子模块，验证每次发布的版本。"""

from statistics import median, quantiles
from time import perf_counter

import pytest
from PyQt5.QtCore import QEventLoop, QTimer, Qt

from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.loaders import service_loader
from tools.eol_guard import write_text_keep_eol as write


@pytest.mark.perf
def test_service_save(plugin_reload_host, monkeypatch, qtbot):
    pm, host = plugin_reload_host
    name = "service-save"
    root = pm._SYSTEM_PLUGIN_DIR / name
    manifest = root / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    cid = f"service.{name}:read"
    write(manifest, '{"name":"service-save","capabilities":["service.service-save:read"]}')
    entry, child = root / "services/__init__.py", root / "services/child.py"
    entry.parent.mkdir()
    helpers = "# 服务计算示例\n" + "".join(f"def helper_{i}(x): return (x + {i}) * 7 - 1\n" for i in range(1200))
    code = helpers + f"from . import child\ndef register_services(pool): pool.provide({cid!r}, lambda: (v, child.v))\n"
    write(entry, code + "v = 0")
    write(child, helpers + "v = 0")
    reg = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", reg)
    monkeypatch.setattr(service_loader, "ensure_registered", lambda _: None)
    loop, pulse, timeout = QEventLoop(), QTimer(), QTimer()
    pulse.setTimerType(Qt.PreciseTimer)
    ticks, commits, gaps, delays, events = [], [], [], [], []
    pulse.timeout.connect(lambda: ticks.append(perf_counter()))
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)
    try:
        assert host._do_single_reload(name, "services")["services"]
        reader = reg.build_pool(plugin="probe", host=None, surface=service_loader.primary_surface(), declared={cid})
        assert reader[cid]() == (0, 0)
        reload = host._do_single_reload

        def measure(*args):
            before = perf_counter()
            result = reload(*args)
            commits.append((perf_counter() - before) * 1000)
            return result

        def published(result, plugin):
            events.append((plugin, result["services"]))
            loop.quit()

        monkeypatch.setattr(host, "_do_single_reload", measure)
        monkeypatch.setattr(host, "emit_plugin_changed", published)
        host._start_plugin_watcher()
        host._watcher_baseline_until = host._suppress_watcher_until = 0
        host._watcher_suppress_refs = 0
        pulse.start(2)
        for warm in range(1, 21):
            write(child, helpers + f"v = -{warm}")
            qtbot.wait(350)
            if events:
                break
        assert events and reader[cid]() == (0, -warm)
        events.clear()
        commits.clear()
        for version in range(1, 21):
            ticks[:] = [perf_counter()]
            if version % 2:
                write(child, helpers + f"v = {version}")
            else:
                write(entry, code + f"v = {version}")
            timeout.start(5000)
            loop.exec_()
            ticks.append(perf_counter())
            assert timeout.isActive() and events == [(name, True)] * version
            timeout.stop()
            assert reader[cid]() == (version // 2 * 2, (version - 1) // 2 * 2 + 1)
            gaps.append(max(b - a for a, b in zip(ticks, ticks[1:])) * 1000)
            delays.append((ticks[-1] - ticks[0]) * 1000)
        for key, times in (("commit", commits), ("gap", gaps), ("delivery", delays)):
            p95 = quantiles(times, n=100, method="inclusive")[94]
            print(f"service-{key} median_ms={median(times):.2f} p95_ms={p95:.2f} max_ms={max(times):.2f}")
    finally:
        pulse.stop()
        timeout.stop()
        host._stop_plugin_watcher()
        reg.clear()
