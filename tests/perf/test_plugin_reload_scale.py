"""局部更新在多插件宿主内的开销。写盘、建立依赖和销毁不计时。"""

from statistics import median, quantiles
from time import perf_counter

import pytest

from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.extension_host.managers.plugin_manager import PluginInfo
from tools.eol_guard import write_text_keep_eol


def _report(label, samples):
    tail = quantiles(samples, n=100, method="inclusive")[94]
    print(f"{label} p50_ms={median(samples):.3f} p95_ms={tail:.3f}")


@pytest.mark.perf
def test_one_manifest_in_many_bindings(monkeypatch):
    reg = CapabilityRegistry()
    ids = ("session.read", "session.write")
    for cid in ids:
        reg.register(cid, lambda _: 1, surface="tool")
    active = set(ids)
    monkeypatch.setattr(reg, "resolve_declared", lambda _: active)
    calls, timings = [], []
    try:
        for i in range(256):
            pool = reg.build_pool(plugin=f"p-{i}", surface="tool", host=None, declared=ids)
            for _ in range(16):
                pool.inject(ids, lambda _, n=i: lambda: calls.append(n))
        for _ in range(26):
            start = perf_counter()
            reg.invalidate_declared("p-42")
            timings.append((perf_counter() - start) * 1000)
        assert not calls
        active.clear()
        reg.invalidate_declared("p-42")
        assert calls == [42] * 16
        _report("invalidate-1-of-256", timings[1:])
    finally:
        reg.clear()


@pytest.mark.perf
def test_rescan_among_many_plugins(plugin_reload_host):
    pm, _ = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR / "edited"
    manifest = root / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    write_text_keep_eol(manifest, '{"name":"edited","capabilities":[]}')
    (root / "ui").mkdir()
    entry = root / "ui/__init__.py"
    for i in range(512):
        name = f"peer-{i}"
        pm._plugins[name] = PluginInfo(name, {"name": name}, root.parent / name)
    timings = []
    for i in range(27):
        write_text_keep_eol(entry, f"revision = {i}")
        start = perf_counter()
        assert pm.rescan_plugin("edited")
        timings.append((perf_counter() - start) * 1000)
        assert pm.get_plugin("edited").has_component("ui")
    _report("rescan-1-of-513", timings[2:])


@pytest.mark.perf
def test_directory_signature_and_schema_replay(plugin_reload_host, monkeypatch):
    from plugins.extension_host.registries.plugin_config_registry import PluginConfigRegistry
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    pm, _ = plugin_reload_host
    ui = UIPluginRegistry()
    config = PluginConfigRegistry()
    monkeypatch.setattr(PluginConfigRegistry, "get_instance", lambda: config)
    monkeypatch.setattr(UIPluginRegistry, "_instance", ui)
    for i in range(128):
        root = pm._SYSTEM_PLUGIN_DIR / f"demo-{i}"
        manifest = root / ".drifox-plugin/plugin.json"
        manifest.parent.mkdir(parents=True)
        write_text_keep_eol(
            manifest,
            '{"name":"' + root.name + '","api_version":2,"capabilities":[],'
            '"config_schema":{"title":"Item","fields":[{"key":"q","label":"text","type":"text"}]}}',
        )
    assert len(pm.rescan(load_ui=False)["added"]) == 128
    assert pm.replay_config_cards() == 128
    signatures, reloads, counts = [], [], []
    for i in range(26):
        start = perf_counter()
        assert pm.rescan(load_ui=False) == {"added": [], "removed": [], "changed": []}
        signatures.append((perf_counter() - start) * 1000)
        start = perf_counter()
        assert pm.rescan_plugin(f"demo-{i}")
        counts.append(pm.replay_config_cards())
        reloads.append((perf_counter() - start) * 1000)
        assert len(ui.get_settings_cards()) == 128
    _report("signature-128", signatures[1:])
    _report(f"replay-128 cards={sum(counts[1:])}", reloads[1:])
