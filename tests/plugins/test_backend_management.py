"""验证四层插件之间的装配边界以及临时注册能力的生命周期。"""

import ast
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from drifox_zero.capabilities import catalog
from drifox_zero.capabilities.bootstrap import ServiceContractError, _prepare, ensure_runtime
from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.capabilities.scope import PluginScope
from drifox_zero.distribution import bundled, implementations
from drifox_zero.loaders.registration import contribute, registrations

ROOT = Path(__file__).resolve().parents[2] / "plugins"
MANAGERS = {
    "interaction_service",
    "session_service",
    "runtime_service",
    "tool_service",
    "model_service",
    "permission_service",
    "event_service",
    "context_service",
    "hook_service",
    "session_storage",
}


def test_only_managers_bind_implementation_contracts():
    services = {n: m["system_services"] for n, m in bundled().items()}
    assert MANAGERS <= services.keys()
    private = {name for name, spec in services.items() if spec.get("contract_only")}
    assert private and private.isdisjoint(MANAGERS)
    for name in private:
        for role in services[name]["implements"]:
            assert len(list(implementations(role))) == 1
            consumers = {n for n, s in services.items() if role in s.get("uses", ())}
            assert consumers and consumers <= MANAGERS, (name, role, consumers)
    for path in ROOT.glob("*/.drifox-plugin/plugin.json"):
        info = json.loads(path.read_bytes())
        for cap in info.get("capabilities", []):
            assert cap.partition(":")[0].removeprefix("service.") not in private, (path, cap)
    for name in MANAGERS | private:
        for path in (ROOT / name).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_bytes())):
                if isinstance(node, ast.Import):
                    assert all(not alias.name.startswith("plugins.") for alias in node.names), path
                if isinstance(node, ast.ImportFrom):
                    assert not (node.module or "").startswith("plugins."), path


def test_session_completion_delegates_transport_to_model_service():
    manifest = json.loads((ROOT / "session_backend/.drifox-plugin/plugin.json").read_bytes())
    grants = set(manifest["capabilities"])
    assert "service.model_service:requests" in grants
    assert grants.isdisjoint(
        {
            "service.foundation:http_client",
            "service.model_service:retry_helper_api",
            "service.model_service:request_control_api",
        }
    )


def test_private_service_cannot_be_requested_by_frontend():
    ensure_runtime()
    registry = CapabilityRegistry.get_instance()
    cid = "service.runtime_bridge:connection"
    pool = registry.build_pool(host=None, surface="runtime", plugin="qt_frontend", declared={cid})
    with pytest.raises(PermissionError):
        pool[cid]("RuntimeConnection")
    authorized = registry.build_pool(host=None, surface="runtime", plugin="runtime_service", declared={cid})
    assert authorized[cid]("RuntimeConnection").__name__ == "RuntimeConnection"


def test_registration_owners_and_wildcards():
    caps = {spec["capability"]: owner for owner, spec in registrations().values()}
    assert caps == {
        "interaction.entry.register": "interaction_service",
        "runtime.executor.register": "runtime_service",
        "runtime.register": "runtime_service",
        "runtime.policy.register": "runtime_service",
        "model.adapter.register": "model_service",
        "model.provider.register": "model_service",
        "model.serializer.register": "model_service",
        "model.stream.register": "model_service",
        "model.transport.register": "model_service",
        "storage.register": "session_storage",
        "context.tier.register": "context_service",
        "context.budget.register": "context_service",
        "hook.policy.register": "hook_service",
        "tool.provider.register": "tool_service",
        "session.engine.register": "session_service",
        "gateway.register": "integrations",
    }
    for key, owner in caps.items():
        assert catalog.OWNERS[key] == owner
        assert key not in catalog.expand(["*", key.split(".")[0] + ".*"])


@pytest.mark.parametrize("fail", [False, True])
def test_registration_is_scoped_to_callback_thread_and_domain(fail):
    scope = PluginScope("demo")
    submitted, saved = [], []

    def register(pool):
        assert set(pool) == {"runtime.register"}
        with pytest.raises(KeyError):
            pool["model.adapter.register"]
        with pytest.raises(AttributeError):
            pool.unregister_source("someone")
        submit = pool["runtime.register"]
        saved.append(submit)
        with ThreadPoolExecutor(max_workers=1) as executor:
            with pytest.raises(PermissionError):
                executor.submit(submit, "late").result()
        if fail:
            raise ValueError("aborted")
        submit("driver")

    try:
        if fail:
            with pytest.raises(ValueError, match="aborted"):
                contribute("agent_runtimes", scope, register, submitted.append)
        else:
            contribute("agent_runtimes", scope, register, submitted.append)
        with pytest.raises(PermissionError):
            saved[0]("late")
        assert submitted == ([] if fail else ["driver"])
    finally:
        scope.close()


def test_every_domain_publishes_and_receives_through_its_registration_port():
    ensure_runtime()
    registry = CapabilityRegistry.get_instance()
    specs = {name: info["system_services"] for name, info in bundled().items()}
    ports = {name: spec["registration_port"] for name, spec in specs.items() if "registration_port" in spec}
    assert ports == {
        name: ("storage" if name == "session_storage" else name.removesuffix("_service")) + ".implementation.register"
        for name in MANAGERS
    }
    for owner, port in ports.items():
        # 管理插件不得把其它领域的私有操作一并收编为自己的下游。
        domain = port.partition(".")[0]
        assert {role.partition(".")[0] for role in specs[owner]["uses"]} == {domain}, owner
        assert catalog.OWNERS[port] == owner
        assert port not in catalog.expand(["*", port.split(".")[0] + ".*"])
        assert "entry_only" in specs[owner]["provides"][port]["flags"]
        assert (port, "runtime") in registry._service_batches[owner, "runtime"].entries
        with pytest.raises(ServiceContractError):
            _prepare(SimpleNamespace(register_system=lambda services: None), owner, "runtime")
    for name, spec in specs.items():
        if not spec.get("contract_only"):
            continue
        required = {port for owner, port in ports.items() if set(spec["implements"]).intersection(specs[owner]["uses"])}
        assert required and required == set(bundled()[name]["capabilities"]).intersection(ports.values())
        actual = registry._service_batches[name, "runtime"].entries
        assert set(actual) == {(f"service.{name}:{action}", "runtime") for action in spec["implements"].values()}


@pytest.mark.parametrize("fail", [False, True])
def test_implementation_registration_is_scoped_and_atomic(fail):
    from plugins.approval_backend.services.api import register

    ensure_runtime()
    registry = CapabilityRegistry.get_instance()
    key = ("approval_backend", "runtime")
    published = registry._service_batches[key]
    port = "permission.implementation.register"
    saved = []

    def contribute_approval(pool):
        assert set(pool) == {port}
        with pytest.raises(PermissionError):
            pool["tool.implementation.register"]
        submit = pool[port]
        saved.append(submit)
        with ThreadPoolExecutor(max_workers=1) as executor:
            with pytest.raises(PermissionError):
                executor.submit(submit, register).result()

        def declare(writer):
            saved.append(writer)
            with pytest.raises(PermissionError):
                writer.provide("resources", lambda: None)
            register(writer)
            with pytest.raises(PermissionError):
                writer.provide("broker_api", lambda: None)

        submit(declare)
        if fail:
            raise RuntimeError("abort")

    candidate = SimpleNamespace(register_system=contribute_approval)
    if fail:
        with pytest.raises(RuntimeError, match="abort"):
            _prepare(candidate, *key)
    else:
        assert set(_prepare(candidate, *key).entries) == set(published.entries)
    assert registry._service_batches[key] is published
    with pytest.raises(PermissionError):
        saved[0](register)
    with pytest.raises(PermissionError):
        saved[1].provide("broker_api", lambda: None)


def test_missing_or_revoked_implementation_registration_fails_closed(monkeypatch):
    ensure_runtime()
    registry = CapabilityRegistry.get_instance()
    name = "approval_backend"
    port = "permission.implementation.register"
    empty = SimpleNamespace(register_system=lambda pool: None)
    with pytest.raises(ValueError, match="未登记"):
        _prepare(empty, name, "runtime")
    with pytest.raises(ValueError, match="缺少契约操作"):
        _prepare(SimpleNamespace(register_system=lambda pool: pool[port](lambda writer: None)), name, "runtime")
    monkeypatch.setitem(registry._runtime_policies, name, frozenset())
    with pytest.raises(PermissionError):
        _prepare(empty, name, "runtime")
    pool = registry.build_pool(host=None, surface="runtime", plugin="qt_frontend", declared={port})
    with pytest.raises(PermissionError):
        pool[port](lambda writer: None)


def test_managers_and_approval_do_not_execute_turns_or_tools():
    forbidden = {
        "ToolExecutor",
        "ChatWorker",
        "_execute_tool",
        "_execute_tools",
        "_call_external",
        "_call_child_tool",
        "bind_python",
        "call_mcp",
    }
    for owner in MANAGERS | {"approval_backend", "session_backend"}:
        for path in (ROOT / owner).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_bytes())):
                if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    assert node.name not in forbidden, (path, node.name)
                if owner in MANAGERS and isinstance(node, (ast.Import, ast.ImportFrom)):
                    modules = [node.module or ""] if isinstance(node, ast.ImportFrom) else [a.name for a in node.names]
                    assert not {m.split(".")[0] for m in modules}.intersection(
                        {"sqlite3", "subprocess", "openai", "anthropic", "PyQt5"}
                    ), path
    assert "tool.execute" not in catalog.OWNERS
    assert not (ROOT / "tool_backend/execution/tool_executor.py").exists()
    from plugins.tool_backend.execution.resources import ToolResources

    assert not hasattr(ToolResources, "execute")
    assert callable(ToolResources.bind)


def test_live_turn_keeps_its_implementation_but_not_its_registration_grant(monkeypatch):
    from drifox_zero import turns
    from drifox_zero.capabilities import bootstrap

    registry = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", registry)
    monkeypatch.setattr(bootstrap, "_READY", {})
    ensure_runtime()
    name = "approval_backend"
    port = "permission.implementation.register"
    cid = "service.permission_service:broker_api"

    def resolve():
        pool = registry.build_pool(host=None, plugin="runtime_bridge", surface="runtime", declared={cid})
        return pool[cid]("ApprovalBroker")

    original = resolve()
    version = turns.Version()
    saved = []

    def install(pool):
        saved.append(pool[port])

        def declare(writer):
            for action in bundled()[name]["system_services"]["implements"].values():
                writer.provide(action, lambda member: "new")

        pool[port](declare)

    entry = bootstrap._entry

    def load(plugin, candidate=None):
        if plugin == name:
            return SimpleNamespace(register_system=install)
        return entry(plugin, candidate)

    monkeypatch.setattr(bootstrap, "_entry", load)
    assert bootstrap.reload_system(name)
    assert bootstrap.reload_system("permission_service")
    assert version.run(resolve) is original
    assert resolve() == "new"
    with pytest.raises(PermissionError):
        saved[0](lambda writer: None)
    failed = SimpleNamespace(register_system=lambda pool: None)
    monkeypatch.setattr(bootstrap, "_entry", lambda *_: failed)
    with pytest.raises(ValueError, match="未登记"):
        bootstrap.reload_system(name)
    assert version.run(resolve) is original
    assert resolve() == "new"
    assert bootstrap.reload_system(name, enabled=False)
    for run in (version.run, lambda fn: fn()):
        with pytest.raises((LookupError, PermissionError)):
            run(resolve)


def test_runtime_decisions_cannot_return_to_other_domains():
    rules = {
        "model_backend": {
            "_loop_policy",
            "_check_loop_round_limit",
            "_trigger_worker_hook",
            "_assistant_hook",
            "_check_permission",
            "_call_external",
            "_execute_tools",
            "_drain_pending_hooks_before_exit",
            "_compute_tool_call_signature",
            "_trigger_interject_user_hooks",
        },
        "tool_backend": {
            "_check_permission",
            "_execute_tools",
            "_call_external",
            "_trigger_pre_tool_use",
            "_trigger_post_tool_use",
            "queue_reads",
            "_loop_policy",
            "_call_child_tool",
        },
        "approval_backend": {
            "_execute_tool",
            "_execute_tools",
            "_call_external",
            "_call_child_tool",
            "_assistant_hook",
            "_trigger_post_tool_use",
            "_trigger_pre_tool_use",
        },
    }
    for plugin, forbidden in rules.items():
        for path in (ROOT / plugin).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_bytes())):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    assert node.name not in forbidden, (path, node.name)
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    assert node.func.attr not in forbidden, (path, node.func.attr)
                    if isinstance(node.func.value, ast.Attribute) and node.func.value.attr == "tool_resources":
                        assert node.func.attr not in {"bind", "execute"}, path


def test_only_permission_domain_resolves_role_and_interaction_policy():
    from plugins.approval_backend.rules import bind_checker

    assert bind_checker("interactive")("read", {}) == "deny"
    assert bind_checker("unknown")("read", {}) == "deny"
    assert bind_checker("auto_allow")("read", {}) == "allow"
    assert bind_checker("agent_config", permissions={"read": "ask"})("read", {}) == "deny"
    callback = lambda name, arguments: "ask"
    assert bind_checker("interactive", interactive=callback) is callback
    for name in ("session_backend", "tool_backend", "runtime_bridge"):
        caps = bundled()[name]["capabilities"]
        assert "service.permission_service:rules" in caps
        assert "service.session_service:agent_api" not in caps


def test_engine_session_uses_hook_contract():
    from plugins.extension_host.loaders.runtime_component_loader import warmup_runtime_components
    from plugins.session_backend.core.conversation.engine_session import EngineSessionImpl

    source = ROOT / "session_backend/core/conversation/engine_session.py"
    attrs = {node.attr for node in ast.walk(ast.parse(source.read_bytes())) if isinstance(node, ast.Attribute)}
    assert attrs.isdisjoint({"should_trigger", "trigger_event", "HookPolicyRegistry"})
    warmup_runtime_components()
    calls = []

    def trigger(name, **kwargs):
        calls.append((name, kwargs["context"]["engine_name"], kwargs["trigger_async"]))
        return [SimpleNamespace(success=True, output="ok"), SimpleNamespace(success=False, output="error")]

    backend = SimpleNamespace(hook_manager=SimpleNamespace(trigger_event=trigger))
    for policy in ("none", "tool_only", "unknown", "all"):
        session = EngineSessionImpl(
            engine_name="probe", get_model_config=lambda: {}, backend=backend, hook_policy_id=policy
        )
        try:
            assert session._session_start_injections == (["ok"] if policy == "all" else [])
        finally:
            session.cleanup()
    assert calls == [("SessionStart", "probe", False)]
