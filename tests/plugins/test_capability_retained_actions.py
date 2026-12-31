"""通过 SDK 与真实 provider 验证旧动作、跨插件归属和停用后的资源。"""

import sys
from types import SimpleNamespace

import pytest

from drifox_zero.capabilities import bootstrap
from plugins.extension_host.capabilities import resolve
from plugins.tool_backend.capabilities.facets import FACETS
from drifox_zero.capabilities.facets import ReadOnlyFacade
from drifox_zero.capabilities.pool import CapabilityDenied
from plugins.foundation.capabilities import ui_core
from plugins.session_storage.capabilities.db_guard import PluginDBProxy
from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.extension_host.managers.plugin_manager import PluginManager
from plugins.tool_backend.toolkit.registry import ToolRegistry


@pytest.fixture
def env(monkeypatch):
    reg = CapabilityRegistry()
    tools = ToolRegistry()
    monkeypatch.setattr(ToolRegistry, "get_instance", lambda: tools)
    monkeypatch.setattr(CapabilityRegistry, "_instance", reg)
    monkeypatch.setattr(bootstrap, "_READY", {"tool": False, "ui": False})
    bootstrap.ensure_registered("tool")
    bootstrap.ensure_registered("ui")
    yield reg, tools
    reg.clear()


@pytest.mark.parametrize("surface", ["tool", "ui"])
def test_filter_owner_and_factory_result_are_bound_to_scope(env, surface):
    reg, tools = env
    pool = reg.build_pool(plugin="one", surface=surface, host=None, declared={"tool.inject"})
    api = pool["tool.inject"]()
    tools.register_schema_filter("other", lambda items, ctx: items + ["other"])
    register = api["register_schema_filter"]
    with pytest.raises(PermissionError):
        register("other", lambda items, ctx: [])
    with pytest.raises(PermissionError):
        api["unregister_schema_filter"]("other")
    register("one", lambda items, ctx: items + ["one"])
    assert tools.apply_schema_filters([]) == ["other", "one"]
    reg.release_plugin("one")
    assert tools.apply_schema_filters([]) == ["other"]
    for action, args in [(register, ("one", lambda *_: [])), (api["unregister_schema_filter"], ("one",))]:
        with pytest.raises(CapabilityDenied) as err:
            action(*args)
        assert err.value.reason == "disposed"


def test_sdk_infers_real_caller_even_when_globals_are_missing_or_foreign(env, tmp_path, monkeypatch):
    _, tools = env
    pm = PluginManager()
    monkeypatch.setattr(PluginManager, "_instance", pm)
    monkeypatch.setattr(resolve, "_resolve_host", lambda *_: None)
    root = tmp_path / "plugins"
    pm._initialized = True
    pm._plugins = {
        "one": SimpleNamespace(path=root / "one", manifest={"capabilities": []}),
        "two": SimpleNamespace(path=root / "two", manifest={"capabilities": ["tool.inject"]}),
    }
    source = (
        "from drifox_zero.sdk import tool_registry_api\n"
        "def probe(g=None): return tool_registry_api('inject', module_globals=g)\n"
    )
    probes = []
    for name in ("one", "two"):
        ns = {}
        exec(compile(source, str(root / name / "tools/probe.py"), "exec"), ns)
        probes.append(ns["probe"])
    assert probes[0]() is None
    assert probes[0]({"__file__": str(root / "two/tools/probe.py")}) is None
    probes[1]()["register_schema_filter"]("two", lambda *_: ["two"])
    assert tools.apply_schema_filters([]) == ["two"]


def test_team_bound_methods_and_storage_cannot_outlive_grant(env, monkeypatch):
    reg, _ = env
    permissions = {"storage.db", "team.manage"}
    monkeypatch.setattr(reg, "resolve_declared", lambda _: permissions)
    manager = SimpleNamespace(leave_team=lambda: "left")
    monkeypatch.setattr(type(FACETS["team.manage"]), "resolve", lambda _: manager)
    pool = reg.build_pool(plugin="one", surface="tool", host=None)
    db = pool["storage.db"]
    team = pool["team.manage"]()
    assert isinstance(db, PluginDBProxy) and db.table("x") == "plugin_one_x"
    assert isinstance(team, ReadOnlyFacade) and not hasattr(team, "get_members")
    leave = team.leave_team
    assert leave() == "left"
    permissions.clear()
    reg.invalidate_declared("one")
    permissions.update({"team.manage", "storage.db"})
    reg.invalidate_declared("one")
    sql = "delete from plugin_one_x"
    for action, args in [
        (leave, ()),
        (team.leave_team, ()),
        (db.execute, (sql,)),
        (db.execute_immediate, (sql,)),
        (db.execute_batch_immediate, ([(sql, ())],)),
        (db.query, ("select * from plugin_one_x",)),
    ]:
        with pytest.raises(CapabilityDenied) as err:
            action(*args)
        assert err.value.reason == "undeclared"
    assert manager.leave_team() == "left"


def test_control_actions_retire_when_provider_is_replaced():
    reg = CapabilityRegistry()
    reg.register("plugin.control", ui_core._plugin_control)
    pool = reg.build_pool(plugin="one", surface="ui", host=None, declared={"plugin.control"})
    control = pool["plugin.control"]()
    reg.register("plugin.control", lambda _: lambda: {"reload": lambda _: "fresh"})
    with pytest.raises(CapabilityDenied) as error:
        control["reload"]("other")
    assert error.value.reason == "replaced"
    assert pool["plugin.control"]()["reload"]("other") == "fresh"


def test_previous_filter_cleanup_does_not_remove_new_version_or_run_after_revoke(env, monkeypatch):
    reg, tools = env
    permissions = {"tool.inject"}
    monkeypatch.setattr(reg, "resolve_declared", lambda _: permissions)
    calls = []

    def install(surface):
        api = reg.build_pool(plugin="one", surface=surface, host=None)["tool.inject"]()
        api["register_schema_filter"]("one", lambda items, ctx: calls.append(surface) or [surface])

    install("ui")
    install("tool")
    reg.release_plugin("one", surface="ui")
    assert tools.apply_schema_filters([]) == ["tool"]
    permissions.clear()
    reg.invalidate_declared("one")
    assert not tools._schema_filters
    assert tools.apply_schema_filters([]) == []
    assert calls == ["tool"] and not tools._schema_filters


def test_repeated_schema_filter_replacement_keeps_one_live_registration(env):
    reg, tools = env
    pool = reg.build_pool(plugin="one", surface="tool", host=None, declared={"tool.inject"})
    for version in range(100):
        pool["tool.inject"]()["register_schema_filter"]("one", lambda *_, v=version: [v])
    assert tools.apply_schema_filters([]) == [99]
    assert len(reg._effects["tool.inject", "tool"]) == len(pool._scope._callbacks) == 1
    pool["tool.inject"]()["unregister_schema_filter"]("one")
    assert not reg._effects and not pool._scope._callbacks and not tools._schema_filters


def test_ui_filter_registered_via_sdk_is_released_with_ui(env, plugin_reload_host, monkeypatch):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from tools.eol_guard import write_text_keep_eol as write

    _, tools = env
    pm, _ = plugin_reload_host
    monkeypatch.setattr(resolve, "_resolve_host", lambda *_: None)
    root = pm._SYSTEM_PLUGIN_DIR / "one"
    manifest = root / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    write(manifest, '{"name":"one","api_version":2,"capabilities":["tool.inject"]}')
    entry = root / "ui/__init__.py"
    entry.parent.mkdir()
    write(
        entry,
        "from drifox_zero.sdk import tool_registry_api\n"
        "def register_ui(registry):\n"
        "    api = tool_registry_api('inject')\n"
        "    from _test_ui_filter import callbacks\n"
        "    callbacks['saved'] = api['register_schema_filter']\n"
        "    callbacks['saved']('one', lambda rows, ctx: rows + [1])\n",
    )
    assert pm.rescan_plugin("one")
    ui = UIPluginRegistry()
    callbacks = {}
    monkeypatch.setitem(sys.modules, "_test_ui_filter", SimpleNamespace(callbacks=callbacks))
    try:
        assert ui.load_plugin("one", root)
        assert tools.apply_schema_filters([]) == [1]
    finally:
        ui.unload_plugin("one")
    assert not tools._schema_filters
    with pytest.raises(CapabilityDenied):
        callbacks["saved"]("one", lambda *_: [])


def test_filter_only_tool_trial_failure_and_replacement_use_real_sdk(env, plugin_reload_host, monkeypatch):
    from plugins.tool_backend.loaders.plugin_tool_loader import PluginToolWatcher
    from tools.eol_guard import write_text_keep_eol as write

    _, tools = env
    pm, _ = plugin_reload_host
    monkeypatch.setattr(resolve, "_resolve_host", lambda *_: None)
    root = pm._SYSTEM_PLUGIN_DIR / "one"
    manifest = root / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    write(manifest, '{"name":"one","api_version":2,"capabilities":["tool.inject"]}')
    source = root / "tools/filters.py"
    source.parent.mkdir()
    implementation = (
        "from drifox_zero.sdk import tool_registry_api\n"
        "def register(registry):\n"
        "    api = tool_registry_api('inject')\n"
        "    api['register_schema_filter']('one', lambda rows, ctx: rows + [VERSION])\n"
    )
    write(source, implementation + "VERSION=1\n")
    assert pm.rescan_plugin("one")
    watcher = PluginToolWatcher(tools, roots=[root.parent])
    try:
        assert watcher.reload_plugin("one")
        assert tools.apply_schema_filters([]) == [1]
        write(source, implementation + "    raise ValueError('bad candidate')\n")
        assert not watcher.reload_plugin("one")
        assert tools.apply_schema_filters([]) == [1]
        write(source, implementation + "VERSION=2\n")
        assert watcher.reload_plugin("one")
        assert tools.apply_schema_filters([]) == [2]
    finally:
        watcher.unload_plugin("one")
    assert not tools._schema_filters


def test_pauses_are_owned_by_instance_and_expire_on_cleanup_or_loss_of_access(env, monkeypatch):
    from plugins.extension_host import host as service

    cls = service.PluginHostService
    svc = cls.__new__(cls)
    monkeypatch.setattr(service, "_watcher_holds", {})
    monkeypatch.setattr(cls, "_watcher_suppress_refs", 0)
    monkeypatch.setattr(cls, "_suppress_watcher_until", 0.0)
    monkeypatch.setattr(cls, "_watcher_baseline_until", 0.0)
    monkeypatch.setattr(cls, "_watcher_sync_until", 0.0)
    reg, _ = env
    permissions = {"plugin.control"}
    monkeypatch.setattr(reg, "resolve_declared", lambda _: permissions)

    def controls(name):
        return reg.build_pool(plugin=name, host=None, surface="ui")["plugin.control"]()

    a, b = controls("a"), controls("b")
    a["suppress_watcher"]()
    a["suppress_watcher"]()
    b["resume_watcher"]()
    assert svc._watcher_suppressed() and cls._watcher_suppress_refs == 2
    controls("a")["resume_watcher"]()
    b["suppress_watcher"]()
    reg.release_plugin("a")
    assert cls._watcher_suppress_refs == 1
    with pytest.raises(CapabilityDenied):
        a["resume_watcher"]()
    permissions.clear()
    reg.invalidate_declared("b")
    assert svc._watcher_suppressed() and cls._watcher_suppress_refs == 0
    permissions.add("plugin.control")
    controls("a")["suppress_watcher"](0.0)
    cls._suppress_watcher_until = 0.0
    assert not svc._watcher_suppressed() and cls._watcher_suppress_refs == 0
    reg.clear()
    assert not service._watcher_holds


def test_sync_and_installation_cannot_shorten_each_others_deadlines(monkeypatch):
    from plugins.extension_host import host as service

    cls = service.PluginHostService
    svc = cls.__new__(cls)
    now = [100.0]
    monkeypatch.setattr(service, "time", SimpleNamespace(time=lambda: now[0]))
    monkeypatch.setattr(service, "_watcher_holds", {})
    for key in ("_watcher_suppress_refs", "_suppress_watcher_until", "_watcher_sync_until", "_watcher_baseline_until"):
        monkeypatch.setattr(cls, key, 0)
    service.suppress_plugin_watcher(60)
    cls.suppress_watcher_for_sync(35)
    now[0] += 5
    cls.suppress_watcher_for_sync(8.5)
    service.resume_plugin_watcher()
    now[0] = 134
    assert svc._watcher_suppressed()
    now[0] = 136
    assert not svc._watcher_suppressed()
    cls.suppress_watcher_for_sync(5)
    service.suppress_plugin_watcher(10)
    now[0] += 6
    assert svc._watcher_suppressed()
    now[0] += 5
    assert not svc._watcher_suppressed() and not cls._watcher_suppress_refs
