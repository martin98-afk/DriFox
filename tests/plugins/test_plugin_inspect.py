"""诊断必须来自调用方的只读能力。查询不能创建被查插件的作用域或执行其 provider。"""

import json
from pathlib import Path

import pytest

from drifox_zero.capabilities import bootstrap, metrics
from drifox_zero.capabilities.pool import CapabilityDenied
from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.extension_host.managers.plugin_manager import PluginInfo, PluginManager

ROOT = Path(__file__).resolve().parents[2]
INSPECT = "service.extension_host:inspect"
READ = "service.store:read"


@pytest.fixture
def env(monkeypatch, tmp_path):
    pm = PluginManager()
    pm._initialized = True
    pm._disabled_components_cache = frozenset()
    monkeypatch.setattr(PluginManager, "_instance", pm)
    monkeypatch.setattr(pm, "_get_enabled_set", lambda: set(pm._plugins))
    reg = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", reg)
    monkeypatch.setattr(bootstrap, "_READY", {})
    monkeypatch.setattr(metrics, "_samples", metrics.OrderedDict())
    bootstrap.ensure_runtime()
    bootstrap.ensure_registered("tool")
    for name in ("store", "reader", "faulty", "system-diagnostics"):
        manifest = {"name": name, "capabilities": [READ], "components": {"tools": True}, "api_version": 2}
        if name == "reader":
            manifest.update(
                display_name={"zh": "阅读器"},
                dependencies={"plugins": {"store": ">=1.0.0"}},
                config={"token": "never-return-this"},
                config_schema={"default": "private-value"},
            )
        elif name == "system-diagnostics":
            manifest = json.loads((ROOT / "plugins/system-diagnostics/.drifox-plugin/plugin.json").read_text())
        pm._plugins[name] = PluginInfo(name, manifest, tmp_path / name)
    bad = pm._plugins["faulty"].runtime
    bad.finish("tools", bad.begin("tools"), False, retained=True, error="ValueError")
    yield pm, reg
    reg.clear()


def _query(reg):
    pool = reg.build_pool(plugin="system-diagnostics", host=None, surface="tool")
    assert INSPECT in pool, "诊断插件未获得只读检查服务"
    return pool[INSPECT]


def test_live_dispatch_event_on_existing_object(env):
    import ast
    import types

    from drifox_zero.loaders.live_source import Change, ReloadTransaction, _replace
    from plugins.session_backend.dependencies import dispatch

    class Publisher:
        ready = dispatch.Event()

    module = types.ModuleType("plugins.session_backend.example")
    vars(module)["dispatch"] = dispatch
    instance = Publisher()
    old = instance.ready
    node = ast.parse("delivered = dispatch.Event()").body[0]
    change = Change(module, Publisher, "delivered", None, node)
    with ReloadTransaction() as undo:
        _replace(change, {}, undo)
        delivered = getattr(instance, "delivered")
        assert delivered is getattr(instance, "delivered")
        assert delivered is not getattr(Publisher(), "delivered")
    assert "delivered" not in vars(Publisher)
    assert old is instance.ready


def test_live_runtime_grant(env, monkeypatch):
    from drifox_zero import application

    pm, reg = env
    name = "qt_frontend"
    info = PluginInfo(name, {"name": name, "capabilities": [INSPECT]}, ROOT / "plugins" / name, plugin_type="system")
    pm._plugins[name] = info
    original = application.bundled()
    stale = {**original, name: {**original[name], "capabilities": []}}
    monkeypatch.setattr(application, "bundled", lambda: stale)
    handle = application._Link(INSPECT, name)
    reg.invalidate_declared(name)
    assert handle()["total"] == 5
    info.manifest["capabilities"] = []
    reg.invalidate_declared(name)
    with pytest.raises((PermissionError, CapabilityDenied)):
        handle()
    info.manifest["capabilities"] = [INSPECT]
    reg.invalidate_declared(name)
    assert handle()["total"] == 5


def test_manifest_grant_and_revocation_are_enforced(env):
    pm, reg = env
    query = _query(reg)
    assert INSPECT not in reg.build_pool(plugin="other", host=None, surface="tool", declared=None)
    assert INSPECT not in reg.build_pool(plugin="reader", host=None, surface="tool")
    assert "plugin.control" not in reg.build_pool(plugin="system-diagnostics", host=None, surface="tool")
    assert query()["total"] == 4
    pm.get_plugin("system-diagnostics").manifest["capabilities"].remove(INSPECT)
    reg.invalidate_declared("system-diagnostics")
    with pytest.raises(CapabilityDenied):
        query()


def test_overview_filtered_paged_and_no_false_failure_from_old_metrics(env):
    pm, reg = env
    query = _query(reg)
    metrics.record("reader", "reload.tools", 9_500_000, "error")
    report = query(issues_only=True)
    assert report["total"] == 1 and report["summary"]["plugins"] == 4
    assert report["items"][0]["name"] == "faulty"
    assert report["items"][0]["state"] == "degraded"
    assert query(query="阅读")["items"][0]["name"] == "reader"
    first, second = (query(page=p, limit=2) for p in (1, 2))
    assert first["has_more"] and not second["has_more"]
    assert {row["name"] for row in first["items"] + second["items"]} == set(pm._plugins)
    assert query("detail", plugin="reader")["metrics"][0]["max_ms"] == 9.5
    assert query("detail", plugin="reader")["errors"] == 1
    bad = pm.get_plugin("faulty").runtime
    bad.finish("tools", bad.begin("tools"), True)
    assert not query(issues_only=True)["items"]


def test_dependency_diagnosis_is_live_and_does_not_execute_or_grant(env):
    pm, reg = env
    query = _query(reg)
    reader = reg.build_pool(plugin="reader", surface="tool", host=None)
    reader.inject(READ, lambda ready: None)
    reader.on_dispose(lambda: None)
    snapshot = query("detail", plugin="reader")
    assert snapshot["dependencies"][0]["name"] == "store"
    assert snapshot["bindings"][0]["missing"] == [READ]
    assert snapshot["waiting"] == 1 and snapshot["resources"] >= 1
    assert {x["name"] for x in query(issues_only=True)["items"]} == {"reader", "faulty"}
    snapshot["bindings"][0]["missing"].clear()
    assert query("detail", plugin="reader")["bindings"][0]["missing"] == [READ]
    publisher = reg.build_pool(plugin="store", surface="tool", host=None)
    withdraw = publisher.provide(READ, lambda: pytest.fail("诊断调用了被查服务"))
    assert query("detail", plugin="reader")["bindings"][0]["status"] == "active"
    provider = query("detail", plugin="store")
    assert "reader" in provider["dependents"] and "reader" in provider["consumers"]
    assert {"id": READ, "surface": "tool"} in provider["published"]
    caps = query("capabilities", plugin="reader", query=READ, surface="tool")["items"]
    assert caps[0]["owner"] == "store" and caps[0]["registered"] == ["tool"]
    assert caps[0]["declared"] is True
    withdraw()
    missing = query("capabilities", plugin="reader", query=READ, surface="tool")["items"][0]
    assert not missing["registered"] and missing["declared"]
    assert query("detail", plugin="reader")["waiting"] == 1
    before = len(reg.runtime_snapshot("faulty")["scopes"])
    output = json.dumps(query("detail", plugin="reader"))
    assert all(
        value not in output for value in ("never-return-this", "private-value", str(pm.get_plugin("reader").path))
    )
    query("detail", plugin="faulty")
    assert len(reg.runtime_snapshot("faulty")["scopes"]) == before == 0


def test_impact_follows_only_active_exports_and_preserves_surface_and_case(env):
    _, reg = env
    query = _query(reg)
    out = "service.reader:format"
    other = "service.reader:other"

    def pool(name, *ids, side="tool"):
        return reg.build_pool(plugin=name, host=None, surface=side, declared=ids)

    def never():
        pytest.fail("诊断执行了服务")

    reader = pool("reader", READ, out, other)
    reader.provide(other, never)
    pool("other-client", other).inject(other, lambda _: None)
    pool("waiting", READ, "service.wait:missing").inject([READ, "service.wait:missing"], lambda _: None)
    pool("ui-client", READ, side="ui").inject(READ, lambda _: None)
    pool("store", READ, side="ui").provide(READ, never)
    leaf = pool("leaf", out)
    for _ in range(2):
        leaf.inject([], lambda _: None, optional=out)
    branch = reader.branch(READ, out)
    branch.inject(READ, lambda ready: ready.provide(out, never))
    assert query("impact", plugin="store", surface="tool")["total"] == 0
    remove = pool("store", READ).provide(READ, never)
    first, second = (query("impact", plugin="store", surface="tool", limit=1, page=p) for p in (1, 2))
    assert first["consumers"] == first["depth"] == first["total"] == 2
    assert first["has_more"] and not second["has_more"]
    assert first["items"] == [
        dict(provider="store", consumer="reader", id=READ, surface="tool", required=True, bindings=1, depth=1)
    ]
    assert second["items"] == [
        dict(provider="reader", consumer="leaf", id=out, surface="tool", required=False, bindings=2, depth=2)
    ]
    assert query("impact", plugin="store", query=READ.upper())["total"] == 0
    assert query("impact", plugin="store", query=READ)["total"] == 3
    branch.close()
    assert query("impact", plugin="store", surface="tool")["items"] == []
    remove()
    assert query("impact", plugin="store")["items"][0]["consumer"] == "ui-client"
    with pytest.raises(ValueError):
        query("impact")


def test_capability_catalog_is_metadata_only_and_surface_specific(env):
    _, reg = env
    query = _query(reg)
    reg.register("session.read", lambda _: pytest.fail("不应构造 provider"), surface="tool")
    entry = query("capabilities", plugin="reader", query="session.read", surface="tool")["items"][0]
    assert entry["id"] == "session.read" and not entry["declared"] and entry["registered"] == ["tool"]
    assert not query("capabilities", query="plugin.control", surface="tool")["items"]
    assert query("capabilities", query="plugin.control", surface="ui")["items"][0]["level"] == "high"
    with pytest.raises((ValueError, TypeError)):
        query("execute", plugin="reader")
    with pytest.raises(ValueError):
        query("detail")
    with pytest.raises(ValueError):
        query(limit=-1)


def test_real_tool_uses_only_injected_capability_and_structured_data(env):
    from plugins.tool_backend.loaders.plugin_tool_loader import _load_module, _PluginRegistryProxy
    from plugins.tool_backend.toolkit.registry import ToolRegistry

    pm, reg = env
    _query(reg)
    tool = ROOT / "plugins/system-diagnostics/tools/plugin_inspect.py"
    module = _load_module("system-diagnostics", tool, "system")
    registry = ToolRegistry()
    assert module is not None
    module.register(_PluginRegistryProxy(registry, "system-diagnostics", ROOT / "plugins"))
    entry = registry.get("plugin_inspect")
    assert entry is not None and entry.impl is not None
    assert entry.danger == "safe" and entry.source == "plugin:system-diagnostics"
    assert not entry.impl({}).success
    pool = reg.build_pool(plugin="system-diagnostics", surface="tool", host=None)
    ctx = {"capabilities": pool}
    result = entry.impl(ctx, action="detail", plugin="faulty")
    assert result.success and result.data == json.loads(result.content)
    assert result.data["components"]["tools"] == "retained"
    impact = entry.impl(ctx, action="impact", plugin="store")
    assert impact.success and impact.data["items"] == []
    assert not entry.impl(ctx, action="impact").success
    assert not entry.impl(ctx, action="detail", plugin="absent").success
    assert not entry.impl(ctx, action="reload", plugin="reader").success
    assert not entry.impl(ctx, action="overview", execute=True).success
    pm._initialized = False
    assert not entry.impl(ctx, action="overview").success


def test_worker_executor_resolves_only_the_inspection_service(env, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace

    from plugins.tool_backend.execution.python_provider import bind_python
    from plugins.tool_backend.execution.resources import ToolResources
    from plugins.tool_backend.loaders.plugin_tool_loader import _load_module, _PluginRegistryProxy
    from plugins.tool_backend.toolkit.registry import ToolRegistry
    from plugins.tool_backend.toolkit.tool_loading import can_discover

    pm, reg = env
    registry = ToolRegistry()
    monkeypatch.setattr(ToolRegistry, "_instance", registry)
    tool = ROOT / "plugins/system-diagnostics/tools/plugin_inspect.py"
    module = _load_module("system-diagnostics", tool, "system")
    assert module is not None
    module.register(_PluginRegistryProxy(registry, "system-diagnostics"))
    assert can_discover("plugin_inspect", "monitor", set())
    assert not can_discover("plugin_inspect", "monitor", {"plugin_inspect"})
    entry = registry.get("plugin_inspect")
    assert entry is not None and entry.metadata["legacy_services"] == ()
    executor = ToolResources.__new__(ToolResources)
    executor._builtin_tools = None
    executor._backend = SimpleNamespace(_window_id="test-inspection")
    executor._workdir = str(tmp_path)
    executor._call_id = "inspect-call"

    def run():
        return bind_python(executor, entry, {"action": "overview", "issues_only": True}, "monitor")()

    with ThreadPoolExecutor(max_workers=1) as worker:
        result = worker.submit(run).result(timeout=5)
        assert result.success and result.data["items"][0]["name"] == "faulty"
        pm.get_plugin("system-diagnostics").manifest["capabilities"].remove(INSPECT)
        reg.invalidate_declared("system-diagnostics")
        result = worker.submit(run).result(timeout=5)
        assert not result.success and "undeclared" in result.error


def test_unknown_capability_and_unregistered_dependency_are_explainable(env):
    pm, reg = env
    query = _query(reg)
    pm.get_plugin("reader").manifest["capabilities"].append("wrong.read")
    rows = query("capabilities", plugin="reader", surface="tool")["items"]
    assert {row["id"]: row["status"] for row in rows} == {READ: "unavailable", "wrong.read": "unknown"}
    found = query("capabilities", plugin="reader", surface="tool", query="session.read")["items"]
    assert found[0]["status"] == "undeclared"
    reg.build_pool(plugin="store", surface="tool", host=None).provide(READ, lambda: 1)
    rows = query("capabilities", plugin="reader", surface="tool")["items"]
    assert next(item["status"] for item in rows if item["id"] == READ) == "registered"


def test_overview_reads_switches_once_and_does_not_mix_component_errors(env, monkeypatch):
    pm, reg = env
    query = _query(reg)
    reads = []
    monkeypatch.setattr(pm, "_get_enabled_set", lambda: reads.append(True) or set(pm._plugins))
    snapshot = query("overview")
    assert len(reads) == 1
    assert snapshot["summary"]["attention"] == 1
    assert snapshot["items"][0]["name"] == "faulty"


def test_catalog_does_not_invent_providers_or_leak_registration_across_surfaces(env):
    pm, reg = env
    query = _query(reg)
    cid = "plugin.config.read"
    pm.get_plugin("reader").manifest["capabilities"].append(cid)
    item = query("capabilities", plugin="reader", surface="ui", query=cid)["items"][0]
    assert item["registered"] == ["tool"] and item["status"] == "unavailable"
    assert query("capabilities", query="service.not-real:secret")["total"] == 0
    control = query("capabilities", plugin="reader", query="plugin.control", surface="tool")["items"][0]
    assert control["status"] == "unsupported_surface"
    assert not query("capabilities", plugin="reader", surface="ui", query="service.store:read")["items"][0][
        "registered"
    ]
    bootstrap.ensure_registered("ui")
    item = query("capabilities", plugin="reader", surface="ui", query=cid)["items"][0]
    assert item["status"] == "registered" and "ui" in item["registered"]


def test_service_discovery_uses_preserved_case(env):
    pm, reg = env
    query = _query(reg)
    pm.get_plugin("reader").manifest["capabilities"] = ["service.Store:read"]
    rows = query("capabilities", plugin="reader", query="service.Store:read")["items"]
    assert [r["id"] for r in rows] == ["service.Store:read"]
