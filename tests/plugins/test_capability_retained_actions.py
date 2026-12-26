"""通过 SDK 与真实 provider 验证旧动作、跨插件归属和停用后的资源。"""

from types import SimpleNamespace

import pytest

from app.plugins.capabilities import bootstrap, resolve
from app.plugins.capabilities.facets import FACETS, ReadOnlyFacade
from app.plugins.capabilities.pool import CapabilityDenied
from app.plugins.capabilities.providers import ui_core
from app.plugins.capabilities.providers.db_guard import PluginDBProxy
from app.plugins.capabilities.registry import CapabilityRegistry
from app.plugins.managers.plugin_manager import PluginManager
from app.tools.registry import ToolRegistry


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
        "from app.plugins.sdk import tool_registry_api\n"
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
        (leave, ()), (team.leave_team, ()), (db.execute, (sql,)), (db.execute_immediate, (sql,)),
        (db.execute_batch_immediate, ([(sql, ())],)), (db.query, ("select * from plugin_one_x",)),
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
    assert tools.apply_schema_filters([]) == []
    assert calls == ["tool"] and not tools._schema_filters


def test_pauses_are_owned_by_instance_and_expire_on_cleanup_or_loss_of_access(env, monkeypatch):
    from app.core.services import plugin_host_service as service

    cls = service.PluginHostService
    svc = cls.__new__(cls)
    monkeypatch.setattr(service, "_watcher_holds", {})
    monkeypatch.setattr(cls, "_watcher_suppress_refs", 0)
    monkeypatch.setattr(cls, "_suppress_watcher_until", 0.0)
    monkeypatch.setattr(cls, "_watcher_baseline_until", 0.0)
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
