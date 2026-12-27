"""通过原生文件事件修改一组运行时组件中的一个入口，测量注册和 Qt 心跳。"""

from __future__ import annotations

from statistics import median, quantiles
from time import perf_counter

import pytest
from PyQt5.QtCore import QEventLoop, Qt, QTimer

from plugins.conversation_engine.loaders import provider_loader
from plugins.conversation_engine.registries.loop_policy_registry import LoopPolicyRegistry
from plugins.conversation_engine.registries.provider_registry import ProviderRegistry
from plugins.extension_host.loaders import runtime_component_loader as runtime
from plugins.extension_host.loaders import tool_preflight
from tools.eol_guard import write_text_keep_eol as write


@pytest.mark.perf
@pytest.mark.parametrize("component", ["loop_policies", "providers"])
@pytest.mark.parametrize("mode", ["sync", "preflight"])
def test_runtime_save_latency(plugin_reload_host, monkeypatch, qtbot, component, mode):
    pm, host = plugin_reload_host
    if mode == "sync":
        # 同一版加载器关闭预编译和同组代码复用。磁盘复核、权限、注册和回滚逻辑保持一致。
        monkeypatch.setattr(tool_preflight, "prepare_runtime", lambda *args: None)

        def compile_now(path, digest, size, prepared, compile_input):
            return compile(compile_input, str(path), "exec")

        monkeypatch.setattr(runtime, "_runtime_code", compile_now)
    name = "runtime-save"
    directory = pm._SYSTEM_PLUGIN_DIR / name
    manifest = directory / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    write(manifest, '{"name":"runtime-save","capabilities":[],"independent_providers":true}')
    root = directory / component
    root.mkdir()
    body = "def payload(x):\n" + "".join(f"    x += {i}\n" for i in range(3000)) + "    return x\n"
    entries = {}
    for index in range(6):
        source = (
            f"class Policy:\n    id = 'policy{index}'\n    def version(self): return VERSION\n"
            "def register(registry): registry.register(Policy())\n" + body
        )
        if component == "providers":
            source = (
                "from plugins.conversation_engine.registries.provider_registry import ProviderDef\n"
                f"def register(registry): registry.register(ProviderDef(name='item{index}', default_model=str(VERSION)))\n"
                + body
            )
        entries[root / f"part{index}.py"] = source
    for target, content in entries.items():
        write(target, content + "VERSION = 0\n")
    path = root / "part5.py"
    source = entries[path]
    if component == "loop_policies":
        registry = LoopPolicyRegistry()
        loader = runtime.RuntimeComponentLoader("loop_policies", registry)
        watcher = runtime._RuntimeWatcher(loader, "loop_policies")
        monkeypatch.setattr(runtime, "_plugin_roots", lambda: [pm._SYSTEM_PLUGIN_DIR])
        monkeypatch.setattr(runtime, "ensure_loop_policy_watcher", lambda: watcher)

        def policy_versions():
            policies = registry.policies()
            return [getattr(policies[f"policy{i}"], "version")() for i in range(6)]

        versions = policy_versions
    else:
        providers = ProviderRegistry()
        providers._warmup_done = True
        watcher = provider_loader.ProviderWatcher(providers, roots=[pm._SYSTEM_PLUGIN_DIR])
        monkeypatch.setattr(provider_loader, "ensure_provider_watcher", lambda: watcher)

        def provider_versions():
            values = []
            for i in range(6):
                item = providers.get(f"item{i}")
                assert item is not None
                values.append(int(item.default_model))
            return values

        versions = provider_versions
    assert host._do_single_reload(name, component)[component]
    loop, pulse, timeout = QEventLoop(), QTimer(), QTimer()
    costs, delays, gaps, ticks = [], [], [], []
    reload_one = host._do_single_reload

    def timed(*args):
        start = perf_counter()
        result = reload_one(*args)
        costs.append((perf_counter() - start) * 1000)
        return result

    monkeypatch.setattr(host, "_do_single_reload", timed)
    monkeypatch.setattr(host, "emit_plugin_changed", lambda *args: loop.quit())
    pulse.setTimerType(Qt.TimerType.PreciseTimer)
    pulse.timeout.connect(lambda: ticks.append(perf_counter()))
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)
    host._start_plugin_watcher()
    host._watcher_baseline_until = host._suppress_watcher_until = 0
    host._watcher_suppress_refs = 0
    try:
        for _ in range(12):
            write(path, source + "VERSION = 0\n")
            qtbot.wait(300)
            if costs:
                break
        assert costs
        costs.clear()
        pulse.start(2)
        for version in range(1, 21):
            ticks[:] = [perf_counter()]
            write(path, source + f"VERSION = {version}\n")
            timeout.start(5000)
            loop.exec_()
            ticks.append(perf_counter())
            assert timeout.isActive()
            timeout.stop()
            assert versions() == [0] * 5 + [version]
            delays.append((ticks[-1] - ticks[0]) * 1000)
            gaps.append(max(b - a for a, b in zip(ticks, ticks[1:])) * 1000)
        assert len(costs) == len(delays)
        for key, times in (("dispatch", costs), ("delivery", delays), ("gap", gaps)):
            tail = quantiles(times, n=100, method="inclusive")[94]
            print(f"{mode}-{component}-{key} p50_ms={median(times):.2f} p95_ms={tail:.2f} max_ms={max(times):.2f}")
    finally:
        timeout.stop()
        pulse.stop()
        host._stop_plugin_watcher()
        watcher.unload_plugin(name)
