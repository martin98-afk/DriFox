"""原生文件监听、Qt 分派和 Node 服务换代。仅使用临时用户插件目录。"""

import asyncio
import json
import threading
from pathlib import Path
from time import perf_counter

import pytest
import watchfiles
from PyQt5.QtCore import QTimer, Qt

from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.loaders import service_loader
from plugins.cli.plugin_dev import _create
from tools.eol_guard import write_text_keep_eol as write


@pytest.mark.parametrize("template", ["node", "typescript"])
def test_stdio_watcher_keeps_last_healthy_generation(
    plugin_reload_host, monkeypatch, qtbot, template, node_for_template
):
    node = node_for_template(template)
    pm, host = plugin_reload_host
    root = pm._app_data_dir / "plugins" / "node-live"
    name = root.name
    report = _create(root, template)
    cid = report["service"]
    entry = Path(report["entry"])
    original = entry.read_text()
    monkeypatch.setenv("DRIFOX_SERVICE_RUNTIMES", json.dumps({str(root.resolve()): {"node": node}}))
    registry = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", registry)
    monkeypatch.setattr(service_loader, "ensure_registered", lambda _: None)
    ready = threading.Event()
    real_watch = watchfiles.watch
    events, ticks, processes = [], [], []

    def observe(*args, **kwargs):
        for batch in real_watch(*args, **kwargs):
            ready.set()
            yield batch

    def emitted(result, plugin):
        events.append((plugin, result["services"], threading.current_thread()))

    monkeypatch.setattr(watchfiles, "watch", observe)
    monkeypatch.setattr(host, "emit_plugin_changed", emitted)
    pulse = QTimer()
    pulse.setTimerType(Qt.PreciseTimer)

    def heartbeat():
        if worker.snapshot()["pending"]:
            ticks.append(perf_counter())

    pulse.timeout.connect(heartbeat)
    try:
        assert host._do_single_reload(name, "services")["services"]
        worker = registry._service_scopes[name].worker
        qtbot.waitUntil(lambda: not worker.snapshot()["pending"], timeout=8000)
        assert worker.snapshot()["ready"]
        pool = registry.build_pool(plugin="probe", host=None, surface=service_loader.primary_surface(), declared={cid})
        ping = pool[cid]
        assert asyncio.run(ping()) == "pong"
        processes.append(worker._current.active.process)
        host._start_plugin_watcher()
        qtbot.waitUntil(ready.is_set, timeout=5000)
        host._watcher_baseline_until = host._suppress_watcher_until = 0

        def save(source):
            count = len(events)
            write(entry, source)
            qtbot.waitUntil(lambda: len(events) > count and not worker.snapshot()["pending"], timeout=8000)
            assert events[-1] == (name, True, threading.main_thread())
            return worker.snapshot()

        # 首次换代故意延迟模块求值，确认 Qt 心跳在等待子进程期间仍能运行。
        pulse.start(2)
        latest = save("await new Promise(r => setTimeout(r, 120))\n" + original.replace("pong", "next"))
        pulse.stop()
        assert len(ticks) > 3
        assert latest["ready"] and not latest["error"]
        assert asyncio.run(ping()) == "next"
        processes.append(worker._current.active.process)
        assert processes[-1] is not processes[0]
        broken = save("export function ping( {")
        assert broken["ready"] and broken["error"] and broken["generation"] == latest["generation"]
        assert asyncio.run(ping()) == "next"

        started = perf_counter()
        repaired = save(original.replace("pong", "back"))
        assert repaired["generation"] > latest["generation"] and not repaired["error"]
        assert asyncio.run(ping()) == "back"
        processes.append(worker._current.active.process)
        gap = max(b - a for a, b in zip(ticks, ticks[1:]))
        print(
            f"stdio {template} repaired_ms={(perf_counter() - started) * 1000:.2f} preparing_qt_gap_ms={gap * 1000:.2f}"
        )
        registry.release_plugin(name)
        worker.join()
        assert all(process.poll() is not None for process in processes)
        assert cid not in pool
        with pytest.raises(PermissionError):
            asyncio.run(ping())
    finally:
        pulse.stop()
        host._stop_plugin_watcher()
        registry.clear()
