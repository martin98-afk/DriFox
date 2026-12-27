"""只计时真实组件加载和 Qt 等待，预热与写盘不计入主线程分派耗时。"""

import json
import threading
from statistics import median, quantiles
from time import perf_counter

import pytest
from PyQt5.QtCore import QEventLoop, QTimer

from plugins.tool_runtime.loaders import plugin_tool_loader
from plugins.conversation_engine.loaders import provider_loader
from plugins.conversation_engine.registries.provider_registry import ProviderRegistry
from plugins.tool_runtime.toolkit.registry import ToolRegistry
from tools.eol_guard import write_text_keep_eol


def _report(label, samples):
    p95 = quantiles(samples, n=100, method="inclusive")[94]
    print(f"{label} p50_ms={median(samples):.3f} p95_ms={p95:.3f} max_ms={max(samples):.3f}")


@pytest.mark.perf
@pytest.mark.parametrize("component", ["providers", "tools"])
def test_hot_dispatch(plugin_reload_host, monkeypatch, component):
    pm, svc = plugin_reload_host
    name = "reload-hot"
    root = pm._SYSTEM_PLUGIN_DIR / name
    manifest = root / ".drifox-plugin" / "plugin.json"
    manifest.parent.mkdir(parents=True)
    write_text_keep_eol(manifest, json.dumps({"name": name, "api_version": 2, "capabilities": []}))
    source = root / component / "entry.py"
    source.parent.mkdir()
    if component == "providers":
        for i in range(160):
            (root.parent / f"sibling-{i}").mkdir()
        reg = ProviderRegistry()
        reg._warmup_done = True
        watcher = provider_loader.ProviderWatcher(reg, roots=[root.parent])
        monkeypatch.setattr(provider_loader, "ensure_provider_watcher", lambda: watcher)
        code = (
            "from plugins.conversation_engine.registries.provider_registry import ProviderDef\n"
            "def register(registry):\n"
            "    registry.register(ProviderDef(name='hot', default_model=str(VERSION)))\n"
        )
    else:
        reg = ToolRegistry()
        watcher = plugin_tool_loader.PluginToolWatcher(reg, roots=[root.parent])
        monkeypatch.setattr(plugin_tool_loader, "ensure_plugin_tool_watcher", lambda: watcher)
        code = (
            "def register(registry):\n"
            "    registry.register('hot', {'description':'hot','parameters':{'type':'object','properties':{}}}, "
            "impl=lambda: VERSION, danger='safe')\n"
            "def payload(x):\n" + "".join(f"    x += {i}\n" for i in range(1800)) + "    return x\n"
        )
    delays, timings, preparation = [], [], []
    seen = []
    svc._hot_reload_requested.connect(lambda n, c: seen.append((n, c)))
    # 同步运行同一监听分支，分开报告预处理和主线程耗时。实际跨线程交付另测。
    svc._plugin_watcher_thread = threading.current_thread()
    svc._watcher_dedup_cache = {}
    svc._watcher_dedup_lock = threading.Lock()
    try:
        for i in range(26):
            write_text_keep_eol(source, code + f"VERSION = {i}\n")
            if i == 0:
                assert svc._do_single_reload(name, component)[component]
                continue
            start = perf_counter()
            svc._emit_precise_known_changes([(2, str(source))], svc._build_plugin_path_index())
            preparation.append((perf_counter() - start) * 1000)
            assert seen == [(name, component)]
            loop = QEventLoop()
            QTimer.singleShot(0, loop.quit)
            start = perf_counter()
            assert svc._do_single_reload(*seen.pop())[component]
            timings.append((perf_counter() - start) * 1000)
            loop.exec_()
            delays.append((perf_counter() - start) * 1000)
            entry = reg.get("hot")
            assert (entry.impl() if component == "tools" else int(entry.default_model)) == i
    finally:
        watcher.unload_plugin(name)
    _report(component + "-prepare", preparation)
    _report(component + "-dispatch", timings)
    _report(component + "-first-qt-turn", delays)


@pytest.mark.perf
def test_builtin_provider_edit(plugin_reload_host, monkeypatch):
    """复制实际内置服务商目录，逐轮修改一份源码并核对注册结果。"""
    import shutil
    from pathlib import Path

    from drifox_zero import distribution
    from drifox_zero.capabilities.bootstrap import ensure_runtime

    pm, svc = plugin_reload_host
    # 运行时服务照常装配，磁盘编辑在隔离的分发根下完成。用户目录中的同名副本不能调用 use。
    ensure_runtime()
    dist = pm._SYSTEM_PLUGIN_DIR
    pm._SYSTEM_PLUGIN_DIR = dist / "plugins"
    monkeypatch.setattr(distribution, "_root", dist.resolve())
    name = "system-providers"
    original = Path(__file__).resolve().parents[2] / "plugins" / name
    root = pm._SYSTEM_PLUGIN_DIR / name
    shutil.copytree(original, root, ignore=shutil.ignore_patterns("__pycache__"))
    manifest = root / ".drifox-plugin" / "plugin.json"
    data = json.loads(manifest.read_text())
    data["independent_providers"] = True
    write_text_keep_eol(manifest, json.dumps(data))
    path = root / "providers" / "anthropic.py"
    source = path.read_text()
    reg = ProviderRegistry()
    reg._warmup_done = True
    watcher = provider_loader.ProviderWatcher(reg, roots=[root.parent])
    monkeypatch.setattr(provider_loader, "ensure_provider_watcher", lambda: watcher)
    monkeypatch.setenv("DRIFOX_NO_CODEBUDDY_REFRESH", "1")
    loads, timings = [], []
    load = provider_loader._load_module
    seen = []

    def count(*args, **kwargs):
        seen.append(args[1])
        return load(*args, **kwargs)

    monkeypatch.setattr(provider_loader, "_load_module", count)
    try:
        assert svc._do_single_reload(name, "providers")["providers"]
        expected = reg.names()
        assert len(expected) >= 30
        for i in range(25):
            seen.clear()
            edit = source.replace('default_model="', f'default_model="test-{i}-', 1)
            assert edit != source
            write_text_keep_eol(path, edit)
            old = reg.get("Anthropic")
            start = perf_counter()
            assert svc._do_single_reload(name, "providers")["providers"]
            timings.append((perf_counter() - start) * 1000)
            assert reg.names() == expected and reg.get("Anthropic") is not old
            assert reg.get("Anthropic").default_model.startswith(f"test-{i}-")
            loads.append(len(seen))
    finally:
        watcher.unload_plugin(name)
    _report(f"builtin-provider loads={min(loads)}-{max(loads)}", timings)
