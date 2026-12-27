"""通过服务商入口和正式 SDK 验证候选、保留、撤权和卸载。"""

import sys

import pytest

from drifox_zero.capabilities.pool import CapabilityDenied
from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.conversation_engine.loaders import provider_loader as loader
from plugins.conversation_engine.registries.provider_registry import ProviderRegistry
from tools.eol_guard import write_text_keep_eol as write

_NAME = "entry-lifetime"


def _entry(name, version, fail=""):
    return f"""
from drifox_zero.sdk import pool_for
from plugins.conversation_engine.registries.provider_registry import ProviderDef

def view():
    return pool_for(surface="tool")

pool = view()
# 退出时读取能力已撤销。登记在有效作用域内拿到的清理函数。
pool.on_dispose(pool["session.read"]("acquire", {version}))
pool.inject("session.read", lambda ready: ready["session.read"]("start", {version}))
{"raise RuntimeError('exec')" if fail == "exec" else ""}

def register(registry):
    registry.register(ProviderDef(name={name!r}, default_model="{version}", balance_fetcher=lambda _: view()))
    {"raise RuntimeError('register')" if fail == "register" else "pass"}
"""


@pytest.fixture
def env(plugin_reload_host, monkeypatch):
    pm, svc = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR / _NAME
    manifest = root / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    write(
        manifest,
        '{"name":"entry-lifetime","capabilities":["session.read","process.start"],'
        '"api_version":2,"independent_providers":true}',
    )
    folder = root / "providers"
    folder.mkdir()
    write(folder / "a.py", _entry("a", 1))
    write(folder / "b.py", _entry("b", 2))
    caps = CapabilityRegistry()
    reg = ProviderRegistry()
    reg._warmup_done = True
    watcher = loader.ProviderWatcher(reg, roots=[root.parent])
    monkeypatch.setattr(loader, "ensure_provider_watcher", lambda: watcher)
    monkeypatch.setattr(CapabilityRegistry, "_instance", caps)
    monkeypatch.setattr("drifox_zero.capabilities.bootstrap.ensure_registered", lambda _: None)
    monkeypatch.setattr("plugins.extension_host.capabilities.resolve._resolve_host", lambda *args: None)
    events = []

    def record(action, n):
        if action == "acquire":
            return lambda: record("retire", n)
        events.append((action, n, watcher._scan_lock.locked()))
        if action == "start":
            return lambda: record("stop", n)

    caps.register("session.read", lambda _: record, surface="tool")
    caps.register("process.start", lambda _: lambda: "live", surface="tool")
    assert pm.rescan_plugin(_NAME)
    try:
        yield folder, svc, watcher, reg, events, caps
    finally:
        watcher.unload_plugin(_NAME)
        caps.clear()


@pytest.mark.parametrize("fail", ["exec", "register"])
def test_failed_trial_never_starts_and_independent_edit_preserves_siblings(env, fail):
    folder, svc, watcher, reg, events, caps = env
    assert svc._do_single_reload(_NAME, "providers")["providers"]
    assert events == [("start", 1, False), ("start", 2, False)]
    old, sibling = reg.get("a"), reg.get("b")
    first = old.balance_fetcher({})
    saved = first["process.start"]
    saved_read = first["session.read"]
    resident = caps.build_pool(plugin=_NAME, surface="tool", host=None)
    write(folder / "a.py", _entry("a", 3, fail))
    assert not watcher.reload_plugin(_NAME)
    assert reg.get("a") is old and saved() == "live"
    assert events[2:] == [("retire", 3, False)]
    write(folder / "a.py", _entry("a", 4))
    assert watcher.reload_plugin(_NAME)
    assert events[3:] == [("stop", 1, False), ("retire", 1, False), ("start", 4, False)]
    assert reg.get("b") is sibling and sibling.balance_fetcher({})["process.start"]() == "live"
    assert old.balance_fetcher({}) is None and not first
    with pytest.raises(CapabilityDenied, match="卸载"):
        saved()
    with pytest.raises(CapabilityDenied, match="卸载"):
        saved_read("acquire", 1)
    live = reg.get("a").balance_fetcher({})
    watcher.unload_plugin(_NAME)
    assert not live and not caps._effects
    assert resident["process.start"]() == "live"
    assert sorted(n for action, n, _ in events if action == "retire") == [1, 2, 3, 4]
    assert not any(locked for _, _, locked in events)


def test_cold_registration_failure_does_not_remove_sibling_or_keep_candidate(env):
    folder, _, watcher, reg, events, caps = env
    write(folder / "b.py", _entry("b", 2, "register"))
    loader.load_providers(registry=reg, plugin_roots=[folder.parent.parent])
    assert reg.names() == ["a"]
    assert ("retire", 2, False) in events and ("start", 2, False) not in events
    assert f"_plugin_provider_{_NAME}_b" not in sys.modules
    watcher.adopt_existing_state()
    live = reg.get("a").balance_fetcher({})
    assert live["process.start"]() == "live"
    watcher.unload_plugin(_NAME)
    assert not live and not caps._effects


def test_replaced_sibling_aborts_publication_without_overwriting_foreign_module(env, monkeypatch):
    from types import ModuleType

    folder, _, watcher, reg, events, _ = env
    assert watcher.reload_plugin(_NAME)
    original = reg.get("a")
    name = f"_plugin_provider_{_NAME}_b"
    other = ModuleType(name)
    register = loader._run_register

    def replace_sibling(*args, **kwargs):
        result = register(*args, **kwargs)
        patch.setitem(sys.modules, name, other)
        return result

    write(folder / "a.py", _entry("a", 3))
    with monkeypatch.context() as patch:
        patch.setattr(loader, "_run_register", replace_sibling)
        assert not watcher.reload_plugin(_NAME)
        assert sys.modules.get(name) is other
    assert reg.get("a") is original
    assert events[2:] == [("retire", 3, False)]
