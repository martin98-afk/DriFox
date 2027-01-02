"""模型设置应用命令：仅返回当前操作 DTO，不回传凭据或整张覆盖表。"""

from types import SimpleNamespace
from copy import deepcopy

from plugins.model_backend.core.modelmeta import editor_settings
from plugins.model_backend.core.modelmeta.provider_profile import compute_provider_config_id


def _cfg(monkeypatch, *, providers=None, selected="", overrides=None, locked=False):
    cfg = SimpleNamespace(
        llm_saved_providers=SimpleNamespace(value=providers or {}),
        llm_selected_model=SimpleNamespace(value=selected),
        llm_model_overrides=SimpleNamespace(value=overrides or {}),
        secrets_locked=locked,
    )
    writes = []

    def store(item, value, *, save=False):
        assert save is True
        item.value = value
        writes.append(item)

    cfg.set = store
    monkeypatch.setattr(editor_settings, "base_settings", lambda: cfg)
    return cfg, writes


def test_provider_save_receipt_and_model_selection_migration(monkeypatch):
    old = {"provider_name": "demo", "API_URL": "http://localhost:8123",
           "API_KEY": "fixture-old", "模型名称": "model-a", "metadata": {"plugin": 1}}
    old_id = compute_provider_config_id(old)
    form = {**old, "config_id": old_id, "API_KEY": "fixture-new"}
    form.pop("metadata")
    before = deepcopy(form)
    cfg, writes = _cfg(monkeypatch, providers={old_id: old}, selected=old_id)
    result = editor_settings.save_provider("demo", form)
    new_id = compute_provider_config_id(form)

    assert result == {"ok": True, "config_id": new_id, "migrated_from": old_id}
    assert cfg.llm_selected_model.value == new_id
    assert cfg.llm_saved_providers.value == {new_id: {**old, **form, "config_id": new_id}}
    assert writes == [cfg.llm_saved_providers, cfg.llm_selected_model]
    assert form == before
    assert "fixture-new" not in repr(result)


def test_locked_and_collision_refuse_before_write(monkeypatch):
    provider = {"name": "demo", "API_URL": "http://localhost:8123", "API_KEY": "fixture"}
    cid = compute_provider_config_id(provider)
    cfg, writes = _cfg(monkeypatch, providers={cid: provider}, locked=True)
    assert editor_settings.save_provider("demo", provider, is_new=True) == {"ok": False, "reason": "locked"}
    cfg.secrets_locked = False
    assert editor_settings.save_provider("demo", provider, is_new=True) == {
        "ok": False, "reason": "collision", "existing_name": "demo",
    }
    assert not writes


def test_declaration_snapshot_update_only_target(monkeypatch):
    cfg, writes = _cfg(monkeypatch, overrides={
        "demo||x": {"协议入口": "responses", "temperature": 0.2},
        "other||x": {"temperature": 0.4},
    })
    assert editor_settings.declaration_snapshot("demo", "x") == {
        "declared": {}, "protocol": "transport:openai_responses",
    }
    editor_settings.save_declarations("demo", "x", {"声明_支持思考": True}, "")
    assert editor_settings.declaration_snapshot("demo", "x") == {
        "declared": {"声明_支持思考": True}, "protocol": "",
    }
    assert cfg.llm_model_overrides.value == {
        "demo||x": {"声明_支持思考": True, "temperature": 0.2},
        "other||x": {"temperature": 0.4},
    }
    assert writes == [cfg.llm_model_overrides]


def test_model_editor_catalog_and_refresh_projection(monkeypatch):
    monkeypatch.setattr(editor_settings, "constants", SimpleNamespace(
        get_merged_provider_models=lambda: {"demo": ["gpt-4", "gpt-6", "gpt-6.1"]}))
    assert editor_settings.initial_models(
        "demo", [], "gpt-4", "gpt-4", is_new=True,
    ) == ["gpt-6", "gpt-6.1"]
    assert editor_settings.initial_models(
        "demo", ["gpt-4", "gpt-6", "gpt-6.1"], "gpt-4", "", selected="gpt-4",
    ) == ["gpt-4", "gpt-6", "gpt-6.1"]
    assert editor_settings.switched_models("demo", "custom-id") == ["gpt-6", "gpt-6.1", "custom-id"]
    assert editor_settings.initial_models("demo", [], "", "", custom=True) == []
    result = editor_settings.merge_fetched_models(["gpt-4", "local-id"], ["gpt-6", "gpt-6.1"], "", [])
    assert result["existing"] == ["local-id"]
    assert result["fetched"] == ["gpt-6", "gpt-6.1"]
    assert result["meta"]["status"] == "ok"
    assert result["meta"]["ts"]
    assert editor_settings.failed_fetch_status()["status"] == "unreachable"


def test_catalog_projection_and_single_flight_refresh(monkeypatch):
    from plugins.model_backend.core.modelmeta import models_dev_sync

    data = SimpleNamespace(model_capabilities={"model": {"private": "do not project"}},
                           provider_models={"demo": ["model"]}, fetched_at=1, from_cache=True)
    monkeypatch.setattr(models_dev_sync, "get_dynamic_models", lambda: data)
    pending = []
    requests = []

    def join(callback):
        pending.append(callback)
        return True

    def request(**kwargs):
        requests.append(kwargs)
        return False

    monkeypatch.setattr(models_dev_sync, "join_pending_refresh", join)
    monkeypatch.setattr(models_dev_sync, "refresh_dynamic_models_async", request)
    result = []
    editor_settings.refresh_catalog(result.append, prefer_cached=True)
    assert len(pending) == 1 and not result and not requests
    pending[0](data)
    assert result[-1] == {"count": 1, "dynamic_count": 1, "has_cache": True,
                          "fetched_at": 1, "from_cache": True, "ok": False}
    assert "private" not in repr(result)
    monkeypatch.setattr(models_dev_sync, "join_pending_refresh", lambda _: False)
    editor_settings.refresh_catalog(result.append, prefer_cached=True)
    assert len(result) == 2 and not requests
    editor_settings.refresh_catalog(result.append, force=True)
    assert len(requests) == 1 and requests[0]["force"] and requests[0]["join_if_busy"]
    data.from_cache = False
    requests[0]["on_done"](data)
    assert result[-1]["ok"] is True


def test_approval_model_tree_is_names_only_and_preserves_fallback(monkeypatch):
    from plugins.model_backend.capabilities import model_meta
    from plugins.model_backend.core.modelmeta import selection

    monkeypatch.setattr(model_meta, "directory", lambda _host: lambda **_: {
        "providers": [{"id": "a", "display_name": "A", "API_KEY": "secret"},
                      {"id": "b", "display_name": "A"}],
        "catalog": {"a": [{"name": "m", "is_current": True, "API_KEY": "secret"}]},
    })
    assert selection.approval_model_tree() == [("A", [("m", True)])]
    monkeypatch.setattr(model_meta, "directory", lambda _host: lambda **_: {"providers": [], "catalog": {}})
    monkeypatch.setattr(selection, "base_settings", lambda: SimpleNamespace(
        llm_saved_providers=SimpleNamespace(value={"a": {
            "provider_name": "A", "模型名称": "old", "API_KEY": "secret"}})))
    assert selection.approval_model_tree() == [("A", [("old", False)])]


def test_provider_editor_view_does_not_echo_credentials():
    info = {"config_id": "demo", "provider_name": "custom", "API_KEY": "SECRET-OLD", "模型列表": ["old"]}
    plan = editor_settings.prepare_provider_edit(
        {"api_url": "http://127.0.0.1:1234", "api_key": "SECRET-NEW", "models": [], "name": "demo"}, info,
    )
    assert plan["confirm_clear"] and plan["payload"]["config_id"] == "demo"
    assert "API_KEY" not in plan["payload"] and "SECRET" not in repr(plan)
    rows = editor_settings.saved_provider_rows({"demo": info})
    assert rows == [("demo", 0, "chat", "API")]
    models = editor_settings.provider_model_rows({**info, "模型名称": "legacy", "模型关闭列表": ["old"]})
    assert models["models"] == [("old", False), ("legacy", True)]
    assert models["total"] == 1 and models["enabled_count"] == 0
    assert "SECRET" not in repr((rows, models))


def test_explicit_reorder_obeys_authoritative_group_and_locked_state(monkeypatch):
    providers = {
        "a": {"provider_name": "Demo A", "API_KEY": "SECRET"},
        "b": {"provider_name": "Demo B"},
        "local": {"provider_name": "Demo Local", "认证方式": "none"},
    }
    cfg, writes = _cfg(monkeypatch, providers=providers)
    assert not editor_settings.reorder_saved_providers("a", "local")
    assert not writes
    assert editor_settings.reorder_saved_providers("b", "a") is True
    assert list(cfg.llm_saved_providers.value) == ["b", "a", "local"]
    assert cfg.llm_saved_providers.value["a"]["API_KEY"] == "SECRET"
    cfg.secrets_locked = True
    assert not editor_settings.reorder_saved_providers("a", "b")
    assert len(writes) == 1


def test_discovery_preview_owns_hook_and_default_fields(monkeypatch):
    from plugins.model_backend.core.modelmeta import provider_models

    monkeypatch.setattr(editor_settings, "_model_discovery_hook", lambda name: None)
    assert editor_settings.model_discovery_missing_field("demo", "", False, "bearer") == "API URL"
    assert editor_settings.model_discovery_missing_field("demo", "http://127.0.0.1:9", False, "bearer") == "API Key"
    assert not editor_settings.model_discovery_missing_field("demo", "http://127.0.0.1:9", False, "none")
    calls = []
    monkeypatch.setattr(provider_models, "fetch_provider_models", lambda *a: calls.append(a) or (["one"], ["audio"], "ok"))
    assert editor_settings.fetch_model_preview("http://127.0.0.1:9", "", "demo", "none", "chat", "old") == (["one"], ["audio"])
    assert len(calls) == 1
    captured = []
    monkeypatch.setattr(editor_settings, "_model_discovery_hook", lambda name: lambda conf: captured.append(conf) or ["hook"])
    assert not editor_settings.model_discovery_missing_field("demo", "", False, "bearer")
    assert editor_settings.fetch_model_preview("", "entered", "demo", "bearer", "chat", "old") == (["hook"], [])
    assert captured == [{"API_URL": "", "API_KEY": "entered", "模型名称": "old", "认证方式": "bearer"}]
    assert len(calls) == 1


def test_provider_wall_snapshot_uses_host_only_and_never_return_hooks(monkeypatch):
    from plugins.model_backend.registries import provider_registry

    provider = SimpleNamespace(name="demo", capability_type="chat", api_url="https://user:SECRET@example.invalid/v1?token=SECRET",
                               auth_type="bearer", capabilities={"login_hook": lambda: None}, family="local")
    registry = SimpleNamespace(all=lambda: [provider])
    monkeypatch.setattr(provider_registry, "ProviderRegistry", SimpleNamespace(get_instance=lambda: registry))
    rows = editor_settings.provider_wall_projection()
    assert rows == [("demo", "chat", "OAuth", "example.invalid")]
    assert "SECRET" not in repr(rows)
