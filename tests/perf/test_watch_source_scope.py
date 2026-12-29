"""真实宿主和文件读取，隔离测量随包服务的监听准备与 Qt 提交成本。"""

import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from statistics import median
from time import perf_counter
from types import ModuleType, SimpleNamespace

import pytest
from PyQt5.QtCore import QEventLoop, QTimer

from drifox_zero import distribution
from drifox_zero.loaders import live_source, service_loader
from plugins.extension_host.loaders import tool_preflight
from tools.eol_guard import write_text_keep_eol as write


@pytest.mark.perf
@pytest.mark.parametrize("kind", ["manifest", "mixed", "shared"])
def test_watcher_source_scope(plugin_reload_host, monkeypatch, kind):
    pm, host = plugin_reload_host
    base = pm._SYSTEM_PLUGIN_DIR.parent.resolve()
    pm._SYSTEM_PLUGIN_DIR = base / "plugins"
    folder = pm._SYSTEM_PLUGIN_DIR / "scope_probe"
    entry, manifest = folder / "services/__init__.py", folder / ".drifox-plugin/plugin.json"
    shared = folder / "shared"
    for directory in (shared, entry.parent, manifest.parent):
        directory.mkdir(parents=True)
    write(entry, "def register_system(services): pass")
    declaration = '{"name":"scope_probe","capabilities":[],"reload_paths":{"shared":["services"]},"version":"%s"}'
    write(manifest, declaration % 0)
    target = shared / "panel.py"
    source = "".join(f"def row{i}(): return {i}\n" for i in range(1600))
    write(target, source + "VALUE = 0\n")
    for i in range(128):
        write(shared / f"peer{i}.py", source)
    module = ModuleType("plugins.scope_probe.shared.panel")
    module.__file__ = str(target)
    module.VALUE = 0
    monkeypatch.setitem(sys.modules, module.__name__, module)
    assert pm.rescan_plugin(folder.name)
    monkeypatch.setattr(distribution, "_root", base)
    info = {folder.name: {"system_services": {}, "reload_paths": {"shared": ["services"]}}}
    for owner in (distribution, live_source):
        monkeypatch.setattr(owner, "bundled", lambda: info)
    for key in ("_sources", "_prepared", "_receipts", "_retry"):
        monkeypatch.setattr(live_source, key, {})
    live_source.track(folder.name, folder)
    published = []

    def reload(name, plugin, *, source_paths):
        return live_source.refresh(name, plugin.path, source_paths, lambda: published.append(name) or True)

    monkeypatch.setattr(service_loader, "reload_services", reload)
    loop = QEventLoop()
    timeout = QTimer()
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)
    monkeypatch.setattr(host, "emit_plugin_changed", lambda *args: loop.quit())
    monkeypatch.setattr(host, "_arm_reload_timer", lambda delay: None)
    host._plugin_watcher_stop = threading.Event()
    host._plugin_watcher_started = True
    host._hot_reload_requested.connect(host._on_hot_reload_requested)
    index = host._build_plugin_path_index()
    noise = []
    if kind == "mixed":
        for i in range(12):
            root = pm._SYSTEM_PLUGIN_DIR / f"unrelated{i}"
            index[str(root).lower()] = root.name
            index.paths[root.name] = root
            noise.append((2, str(root / "README.md")))
    elif kind == "shared":
        noise = [(2, str(shared / f"peer{i}.py")) for i in range(12)]
    batches = []
    monkeypatch.setattr(host, "_watch_batch_ready", SimpleNamespace(emit=lambda *args: batches.append(args)))
    costs, totals, hits = [], [], []
    with ThreadPoolExecutor(1) as worker:
        host._plugin_watcher_thread = worker.submit(threading.current_thread).result()
        try:
            for version in range(13):
                if kind == "manifest":
                    write(manifest, declaration % version)
                else:
                    write(target, source + f"VALUE = {version + 1}\n")
                events = [(2, str(manifest if kind == "manifest" else target)), *noise]
                start = perf_counter()
                worker.submit(host._emit_precise_known_changes, events, index).result()
                ready = perf_counter()
                host._deliver_watcher_batch(*batches.pop())
                host._do_debounced_reload()
                # 多文件预编译会异步投递到 Qt，收齐本轮提交后才能读取回执。
                if host._reload_pending:
                    timeout.start(15000)
                    loop.exec_()
                    assert timeout.isActive() and not host._reload_pending
                    timeout.stop()
                end = perf_counter()
                receipt = live_source.reload_status(folder.name)
                assert receipt["state"] == "committed"
                if kind == "manifest":
                    assert len(published) == version + 1 and pm.get_plugin(folder.name).version == str(version)
                else:
                    assert module.VALUE == version + 1 and not published
                if version:
                    costs.append((end - ready) * 1000)
                    totals.append((end - start) * 1000)
                    hits.append(receipt["prepared"])
        finally:
            if compiler := host.__dict__.get("_batch_compiler"):
                compiler.close()
            worker.submit(tool_preflight.close_compiler).result()
    print(
        f"{kind} commit_p50_ms={median(costs):.3f} max_ms={max(costs):.3f} "
        f"total_p50_ms={median(totals):.3f} prepared={sum(hits)}"
    )
