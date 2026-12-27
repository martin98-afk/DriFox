"""假设工具已在导入阶段注册，之后发现另一个可用插件，测量启动对齐代价。"""

from statistics import median, quantiles
from time import perf_counter

import pytest

from plugins.tool_runtime.loaders import plugin_tool_loader as loader
from plugins.tool_runtime.toolkit.registry import ToolRegistry
from tools.eol_guard import write_text_keep_eol as write


@pytest.mark.perf
def test_align_one_new_owner(plugin_reload_host, monkeypatch):
    pm, _ = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR
    active = set()
    reg = ToolRegistry()
    watcher = loader.PluginToolWatcher(reg, roots=[root])
    monkeypatch.setattr(loader, "_is_plugin_enabled", active.__contains__)

    def add(name):
        path = root / name / "tools/entry.py"
        path.parent.mkdir(parents=True)
        write(
            path,
            "def register(registry):\n"
            f"    registry.register('{name}', {{'description':'probe','parameters':"
            "{'type':'object','properties':{}}}, "
            f"impl=lambda:'{name}', danger='safe')\n",
        )
        active.add(name)

    for i in range(32):
        add(f"aligned{i}")
    watcher.scan_now()
    assert len(reg.list()) == 32
    add("late")
    loads, timings = [], []
    load = loader._load_module

    def counted(*args, **kwargs):
        loads.append(args[0])
        return load(*args, **kwargs)

    monkeypatch.setattr(loader, "_load_module", counted)
    try:
        for _ in range(26):
            start = perf_counter()
            watcher.scan_now(force=False)
            timings.append((perf_counter() - start) * 1000)
            assert reg.get("late").impl() == "late" and len(reg.list()) == 33
            watcher.unload_plugin("late")
    finally:
        for name in active:
            watcher.unload_plugin(name)
    p95 = quantiles(timings[1:], n=100, method="inclusive")[94]
    print(f"align-33 p50_ms={median(timings[1:]):.3f} p95_ms={p95:.3f} modules={len(loads) / 26:.1f}")
