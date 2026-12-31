"""服务商目录刷新时的会话隔离、入口回收和模型合并。"""

from types import SimpleNamespace
from weakref import WeakSet, ref

import pytest

from drifox_zero import turns
from drifox_zero.capabilities.scope import PluginScope
from plugins.model_backend.core.modelmeta import models_dev_sync
from plugins.model_backend.registries import provider_registry
from plugins.model_backend.registries.provider_registry import ProviderDef, ProviderRegistry


@pytest.fixture
def registry(monkeypatch):
    # 只有本用例的会话能延长入口寿命，避免同进程其它用例的运行时仍持有版本。
    monkeypatch.setattr(turns, "_sessions", WeakSet())
    registry = ProviderRegistry()
    registry._warmup_done = True
    return registry


def test_first_cross_root_override_preserves_existing_session_and_scope(registry):
    lower = ProviderDef("shared", models=["original"])
    scope = PluginScope("lower")
    assert registry.register(lower, source="plugin:lower")
    assert registry.reconcile_entry_scopes({scope: {"shared": lower}}) == ([], [scope])
    session = turns.Version()
    before = registry.snapshot()
    candidate = registry.stage_reload("plugin:upper", before, set())
    upper = ProviderDef("shared", models=["updated"])
    assert candidate.register(upper, source="plugin:upper", replace=lower)
    registry.publish_reload("plugin:upper", before, candidate)

    assert registry.reconcile_entry_scopes({}) == ([], [])
    assert registry.get("shared") is upper
    assert session.run(registry.get, "shared") is lower
    assert not scope.closed
    del session
    assert scope.closed


def test_batch_retirement_checks_snapshots_once_and_keeps_each_generation(registry, monkeypatch):
    first, sibling = ProviderDef("a"), ProviderDef("b")
    first_scope, sibling_scope = PluginScope("demo"), PluginScope("demo")
    assert registry.register(first, source="plugin:demo")
    assert registry.register(sibling, source="plugin:demo")
    registry.reconcile_entry_scopes({first_scope: {"a": first}, sibling_scope: {"b": sibling}})
    older = turns.Version()
    before = registry.snapshot()
    candidate = registry.stage_reload("plugin:demo", before, {"b"})
    second = ProviderDef("a")
    second_scope = PluginScope("demo")
    assert candidate.register(second, source="plugin:demo")
    registry.publish_reload("plugin:demo", before, candidate)
    registry.reconcile_entry_scopes({second_scope: {"a": second}})
    newer = turns.Version()
    registry.publish_reload("plugin:demo", registry.snapshot(), ProviderRegistry())
    snapshots = turns.snapshots
    calls = []

    def track(key):
        calls.append(key)
        return snapshots(key)

    monkeypatch.setattr(turns, "snapshots", track)
    assert registry.reconcile_entry_scopes({}) == ([], [])
    assert calls == [registry]
    assert older.run(registry.get, "a") is first
    assert newer.run(registry.get, "a") is second
    del newer
    assert second_scope.closed
    assert not sibling_scope.closed and not first_scope.closed
    del older
    assert sibling_scope.closed and first_scope.closed


def test_unloading_releases_retired_definition_even_with_open_session(registry):
    original = ProviderDef("shared")
    scope = PluginScope("demo")
    assert registry.register(original, source="plugin:demo")
    registry.reconcile_entry_scopes({scope: {"shared": original}})
    session = turns.Version()
    candidate = ProviderRegistry()
    assert candidate.register(ProviderDef("shared"), source="plugin:demo")
    registry.publish_reload("plugin:demo", registry.snapshot(), candidate)
    assert registry.reconcile_entry_scopes({}) == ([], [])
    assert session.run(registry.get, "shared") is original
    previous = ref(original)
    del original

    registry.clear_source("plugin:demo")
    assert session.run(registry.get, "shared") is None
    assert scope.closed
    assert previous() is None


def test_merge_filters_only_changed_models_and_returns_independent_lists(registry, monkeypatch):
    for name in ("static", "duplicates", "updated"):
        assert registry.register(ProviderDef(name, models=["glm-4", "glm-5"]))
    dynamic = {"duplicates": [" GLM-4 ", "glm-5", ""], "updated": ["glm-6", "GLM-6"]}
    monkeypatch.setattr(models_dev_sync, "get_dynamic_models", lambda: SimpleNamespace(provider_models=dynamic))
    filtered = []
    recent_models = provider_registry.recent_models

    def track(models):
        filtered.append(list(models))
        return recent_models(models)

    monkeypatch.setattr(provider_registry, "recent_models", track)
    result = registry.get_merged_provider_models()
    assert result == {"static": ["glm-4", "glm-5"], "duplicates": ["glm-4", "glm-5"], "updated": ["glm-5", "glm-6"]}
    assert filtered == [["glm-4", "glm-5", "glm-6"]]
    result["static"].clear()
    result["updated"].append("local")
    dynamic.clear()
    assert registry.get_merged_provider_models() == registry.provider_models()
    assert filtered == [["glm-4", "glm-5", "glm-6"]]
