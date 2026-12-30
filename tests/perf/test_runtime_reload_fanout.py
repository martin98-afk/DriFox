"""修改一个用户策略时，记录实际执行的入口数、发布延迟和 Qt 首次获得调度的时间。"""

from statistics import median, quantiles
from time import perf_counter

import pytest
from PyQt5.QtCore import QEventLoop, QTimer

from plugins.extension_host.loaders import runtime_component_loader as runtime
from plugins.runtime_bridge.registries.loop_policy_registry import LoopPolicyRegistry
from tools.eol_guard import write_text_keep_eol


@pytest.mark.perf
def test_runtime_one_user_policy(plugin_reload_host, monkeypatch):
    pm, svc = plugin_reload_host
    roots = [pm._SYSTEM_PLUGIN_DIR, pm._app_data_dir / "plugins"]
    monkeypatch.setattr(runtime, "_root_kind", lambda path: "system" if path == roots[0] else "user")
    registry = LoopPolicyRegistry()
    loader = runtime.RuntimeComponentLoader("loop_policies", registry)
    watcher = runtime._RuntimeWatcher(loader, "loop_policies")
    monkeypatch.setattr(runtime, "ensure_runtime_watcher", lambda component: watcher)

    def plugin(root, name, key):
        directory = root / name
        (directory / ".drifox-plugin").mkdir(parents=True)
        (directory / "loop_policies").mkdir()
        path = directory / "loop_policies" / "entry.py"
        write_text_keep_eol(directory / ".drifox-plugin/plugin.json", f'{{"name":"{name}","capabilities":[]}}')
        code = f"class Policy:\n    id = '{key}'\n    version = VERSION\ndef register(reg): reg.register(Policy())\n"
        write_text_keep_eol(path, "VERSION = 0\n" + code)
        assert pm.rescan_plugin(name)
        return path, code

    for i in range(40):
        plugin(roots[0], f"bench-{i}", f"policy-{i}")
    path, code = plugin(roots[1], "bench-override", "policy-0")
    loader.scan_roots(roots)
    entries, durations, waits = [], [], []
    load = runtime.RuntimeComponentLoader._load_module
    seen = []

    def trace(self, path, plugin, kind):
        seen.append(plugin)
        return load(self, path, plugin, kind)

    monkeypatch.setattr(runtime.RuntimeComponentLoader, "_load_module", trace)
    before = registry.policies()
    try:
        for i in range(1, 27):
            write_text_keep_eol(path, f"VERSION = {i}\n" + code)
            seen.clear()
            loop = QEventLoop()
            QTimer.singleShot(0, loop.quit)
            start = perf_counter()
            assert svc._reload_single_plugin("bench-override", "loop_policies")["loop_policies"]
            durations.append((perf_counter() - start) * 1000)
            loop.exec_()
            waits.append((perf_counter() - start) * 1000)
            entries.append(len(seen))
            current = registry.policies()
            assert current["policy-0"].version == i
            assert all(current[key] is obj for key, obj in before.items() if key != "policy-0")
        for key, samples in (("dispatch", durations[1:]), ("first-qt", waits[1:])):
            p95 = quantiles(samples, n=100, method="inclusive")[94]
            print(f"runtime-{key} modules={median(entries)} p50_ms={median(samples):.3f} p95_ms={p95:.3f}")
    finally:
        loader.unload_plugin("bench-override")
        for i in range(40):
            loader.unload_plugin(f"bench-{i}")
