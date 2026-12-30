"""固定监听批次，检查磁盘源码、真实 UI 注册和 Qt 事件循环响应。"""

from queue import Queue
from statistics import median, quantiles
from threading import current_thread, main_thread
from time import perf_counter

import pytest
import watchfiles
from PyQt5.QtCore import QEventLoop, QTimer, Qt

from plugins.extension_host.loaders import batch_preflight, tool_preflight
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from tools.eol_guard import write_text_keep_eol as write


@pytest.mark.perf
@pytest.mark.parametrize("policy, expected", [("sync", 0), ("first-eight", 8), ("queued", 12)])
def test_bulk_ui_save(plugin_reload_host, monkeypatch, qtbot, policy, expected):
    pm, svc = plugin_reload_host
    # 同一加载器和同一固定批次。仅在对照组禁用对应的预处理步骤。
    if policy != "queued":
        monkeypatch.setattr(batch_preflight, "needs_queue", lambda groups: False)
        monkeypatch.setattr(batch_preflight, "collect", lambda *args: {})
    if policy == "sync":
        monkeypatch.setattr(batch_preflight, "prepare_group", lambda *args: False)
    ui = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", ui)
    paths = {}
    for i in range(12):
        name = f"bulk-{i:02}"
        root = pm._SYSTEM_PLUGIN_DIR / name
        manifest = root / ".drifox-plugin/plugin.json"
        manifest.parent.mkdir(parents=True)
        write(manifest, '{"name":"' + name + '","api_version":2,"capabilities":["ui.slots"]}')
        entry = root / "ui/__init__.py"
        entry.parent.mkdir()
        write(entry, "def register_ui(registry): pass\n")
        assert svc._do_single_reload(name, "ui")["ui"]
        paths[name] = entry

    batches = Queue()
    loop, pulse, timeout = QEventLoop(), QTimer(), QTimer()
    pulse.setTimerType(Qt.PreciseTimer)
    ticks, seen, costs, hits = [], [], [], []
    gaps, totals, first = [], [], []

    def watch(*args, **kwargs):
        while (events := batches.get()) is not None:
            yield events

    def emitted(result, name):
        if not seen:
            first.append((perf_counter() - ticks[0]) * 1000)
        seen.append(name)
        if len(seen) == len(paths):
            loop.quit()

    original, take = svc._do_single_reload, tool_preflight.take_code

    def timed(*args, **kwargs):
        assert current_thread() is main_thread()
        start = perf_counter()
        result = original(*args, **kwargs)
        costs.append((perf_counter() - start) * 1000)
        return result

    def counted(path, source):
        code = take(path, source)
        hits.append(code is not None)
        return code

    monkeypatch.setattr(watchfiles, "watch", watch)
    monkeypatch.setattr(svc, "emit_plugin_changed", emitted)
    monkeypatch.setattr(svc, "_do_single_reload", timed)
    monkeypatch.setattr(tool_preflight, "take_code", counted)
    pulse.timeout.connect(lambda: ticks.append(perf_counter()))
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)
    body = "".join(f"def helper_{i}(x): return str(x + {i})\n" for i in range(950))
    svc._start_plugin_watcher()
    svc._watcher_baseline_until = svc._suppress_watcher_until = 0
    try:
        pulse.start(2)
        for version in range(6):
            for name, path in paths.items():
                write(
                    path,
                    body + "def register_ui(registry):\n"
                    f"    registry['ui.slots']('register', slot='toolbar:input', entry_id='{name}', tooltip=helper_0({version}))\n",
                )
            seen.clear()
            ticks[:] = [perf_counter()]
            batches.put({(2, str(path)) for path in paths.values()})
            timeout.start(15000)
            loop.exec_()
            ticks.append(perf_counter())
            assert timeout.isActive() and seen == list(paths)
            timeout.stop()
            assert [b.tooltip for b in ui.get_input_buttons()] == [str(version)] * len(paths)
            gaps.append(1000 * max(b - a for a, b in zip(ticks, ticks[1:])))
            totals.append(1000 * (ticks[-1] - ticks[0]))
        print(f"policy={policy} prepared={sum(hits)}/{len(hits)}")
        assert len(hits) == len(paths) * 6 and sum(hits) == expected * 6
        for key, times in (("dispatch", costs), ("qt_gap", gaps), ("first", first), ("total", totals)):
            p95 = quantiles(times, n=100, method="inclusive")[94]
            print(f"{policy}-{key} median_ms={median(times):.2f} p95_ms={p95:.2f} max_ms={max(times):.2f}")
    finally:
        pulse.stop()
        timeout.stop()
        batches.put(None)
        svc._stop_plugin_watcher()
        for name in paths:
            ui.unload_plugin(name)
