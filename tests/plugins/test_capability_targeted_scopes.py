"""局部撤权必须覆盖所有入口和子作用域，不能依赖遍历其它插件。"""

import gc
import json
from contextlib import ExitStack
from weakref import ref

import pytest

from drifox_zero import distribution, manager
from drifox_zero.capabilities import registry
from drifox_zero.capabilities.pool import CapabilityDenied
from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.capabilities.scope import PluginScope
from tools.eol_guard import write_text_keep_eol


def test_targeted_revoke_covers_resident_runtime_trial_and_cross_surface(monkeypatch):
    reg = CapabilityRegistry()
    cid = "session.write"
    grants = {cid}
    monkeypatch.setattr(reg, "resolve_declared", lambda _: grants)
    reg.register(cid, lambda _: lambda: 1, surface="tool")
    args = dict(surface="tool", host=None)
    live = reg.build_pool(**args, plugin="target")
    peer = reg.build_pool(**args, plugin="peer")
    runtime = PluginScope("target", "services")
    external = reg.runtime_pool(runtime, "target", "tool", None)
    cross = reg.cross_surface_pool("target", "ui", "tool", None)
    child = cross.branch(cid).branch(cid)
    with ExitStack() as cleanup, reg.stage_reload("target", cleanup, surface="tool") as publish:
        trial = reg.build_pool(**args, plugin="target")
        pools = (live, external, cross, child, trial, trial.branch(cid))
        saved = [pool[cid] for pool in pools]
        assert [call() for call in saved] == [1] * len(pools)
        assert len(reg.runtime_snapshot("target")["scopes"]) == 7
        grants.clear()
        reg.invalidate_declared("target")
        grants.add(cid)
        reg.invalidate_declared("target")
        for pool, call in zip(pools, saved):
            assert cid not in pool
            with pytest.raises(CapabilityDenied):
                call()
        assert peer[cid]() == 1
        with publish():
            pass
    assert reg.build_pool(**args, plugin="target")[cid]() == 1
    reg.release_plugin("target", surface="ui")
    assert child.status(cid) == "disposed" and not runtime.closed
    reg.release_plugin("target")
    assert runtime.closed and not reg.runtime_snapshot("target")["scopes"]
    assert peer[cid]() == 1
    reg.clear()


def test_targeted_revoke_only_queries_requested_manifest(monkeypatch):
    class Manifests(dict):
        def __iter__(self):
            pytest.fail("定向撤权不能遍历全部清单")

    reg = CapabilityRegistry()
    manifests = Manifests(target={}, unrelated={})
    monkeypatch.setattr(registry, "bundled", lambda: manifests)
    calls = []

    def resolve(name, *, runtime):
        calls.append((name, runtime))
        return frozenset()

    monkeypatch.setattr(reg, "resolve_declared", resolve)
    reg.invalidate_declared("target")
    reg.invalidate_declared("external")
    assert calls == [("target", True)]
    reg.clear()


def test_index_releases_unloaded_names_and_dead_runtime_scopes():
    reg = CapabilityRegistry()
    for i in range(100):
        name = f"target-{i}"
        scope = PluginScope(name, "services")
        reg.runtime_pool(scope, name, "tool", None, declared=())
        alive = ref(scope)
        del scope
        pool = reg.build_pool(plugin=name, host=None, surface="tool", declared=())
        child = pool.branch()
        child.close()
        reg.release_plugin(name)
        del pool, child
    gc.collect()
    assert alive() is None
    assert not reg._scope_groups


def test_only_contract_changed_revokes_existing_runtime_action(plugin_reload_host, monkeypatch):
    pm, _ = plugin_reload_host
    name = "extension_host"
    cid = "service.qt_frontend:active_view"
    role = "frontend.active_view"
    root = pm._SYSTEM_PLUGIN_DIR.parent.resolve()
    pm._SYSTEM_PLUGIN_DIR = root / "plugins"
    monkeypatch.setattr(distribution, "_root", root)
    directory = pm._SYSTEM_PLUGIN_DIR / name
    (directory / "services").mkdir(parents=True)
    write_text_keep_eol(directory / "services/__init__.py", "")
    path = directory / ".drifox-plugin/plugin.json"
    path.parent.mkdir(parents=True)
    reg = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", reg)
    monkeypatch.setattr(manager, "get_manager", lambda: pm)
    reg.register(cid, lambda _: lambda: "active", surface="runtime")

    def rescan(uses, **metadata):
        data = {"name": name, "capabilities": [], "api_version": 2, "system_services": {"uses": uses, **metadata}}
        write_text_keep_eol(path, json.dumps(data))
        assert pm.rescan_plugin(name)

    rescan([role])
    args = dict(plugin=name, surface="runtime", declared={cid}, host=None)
    pool = reg.build_pool(**args)
    old = pool[cid]
    assert old() == "active"
    rescan([role, role], initialize=False)
    assert reg.build_pool(**args) is pool
    rescan([])
    assert cid not in reg.build_pool(**args)
    with pytest.raises(CapabilityDenied):
        old()
    rescan([role])
    assert reg.build_pool(**args)[cid]() == "active"
    with pytest.raises(CapabilityDenied):
        old()
    reg.clear()
