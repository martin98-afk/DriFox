"""Desktop settings use a domain projection and explicit, declared field operations."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from plugins.extension_host.contracts.plugin_config import PluginConfigField, PluginConfigSchema
from plugins.extension_host.managers.plugin_config_store import PluginConfigStore
from plugins.extension_host.managers.plugin_manager import PluginInfo
from plugins.extension_host.registries.plugin_config_registry import PluginConfigRegistry
from plugins.extension_host.services import settings_ui
from plugins.qt_frontend import dependencies


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    registry = PluginConfigRegistry()
    monkeypatch.setattr(PluginConfigRegistry, "get_instance", staticmethod(lambda: registry))
    name = "settings-contract-test"
    schema = PluginConfigSchema(name, "插件设置", [
        PluginConfigField("visible", "普通设置", required=True),
        PluginConfigField("token", "凭据", type="password"),
        PluginConfigField("hidden", "内部设置", hidden=True),
        PluginConfigField("source", "环境值", env="DFX_SETTINGS_UI_TEST_ENV"),
        PluginConfigField("trigger", "触发阈值", type="number", default=20, pipeline={"group": "budget"}),
        PluginConfigField("link", "链接", type="link", url="https://example.invalid"),
    ])
    registry.register(schema)
    manifest = {"name": name, "version": "1.0", "description": "示例", "display_name": {"zh": "示例"},
                "private_marker": "never in UI catalogue", "capabilities": ["model.config"], "components": {"ui": True}}
    plugin = PluginInfo(name=name, manifest=manifest, path=Path(tmp_path / name), plugin_type="user")
    manager = SimpleNamespace(is_initialized=lambda: True, list_plugins=lambda: [plugin],
                              get_plugin=lambda requested: plugin if requested == name else None,
                              get_enabled_plugins=lambda: [plugin], is_enabled=lambda _: True,
                              runtime_snapshots=lambda plugins: {})
    monkeypatch.setattr(settings_ui, "_manager", lambda: manager)
    monkeypatch.setenv("DFX_SETTINGS_UI_TEST_ENV", "synthetic environment only")
    store = PluginConfigStore()
    assert store.set_values(name, {"token": "synthetic password only", "hidden": "synthetic hidden only"})
    return name, schema, registry, plugin, store


def test_catalogue_projects_status_and_public_manifest_without_manager(settings):
    name, schema, _, plugin, _ = settings
    view = dependencies.ui_settings
    row, = view.catalogue()
    assert row["info"].name == name and row["info"].title == "示例"
    assert row["info"] is not plugin
    assert row["state"] == "missing" and row["missing"] == ["普通设置"]
    assert row["uses_model"] is True
    assert row["schema"].title == schema.title
    assert {field.key for field in row["schema"].form_fields} == {"visible", "token", "source", "trigger", "link"}
    assert all(not hasattr(field, "default") and not hasattr(field, "action") for field in row["schema"].form_fields)
    assert "private_marker" not in row["info"].manifest
    row["info"].manifest["display_name"]["zh"] = "修改快照"
    assert view.catalogue()[0]["info"].title == "示例"
    assert view.plugin_label(name) == "示例"
    for private in ("PluginConfigStore", "reset", "migrate", "stored_values", "_read_raw"):
        with pytest.raises((AttributeError, KeyError, PermissionError)):
            getattr(view, private)(name)


def test_local_form_and_public_value_paths_are_separated(settings):
    name, schema, registry, _, store = settings
    view = settings_ui
    assert view.form_values(name)["token"] == "synthetic password only"
    assert "hidden" not in view.form_values(name)
    for key in ("token", "hidden", "source", "link", "unknown"):
        with pytest.raises(ValueError):
            view.public_value(name, key)
        with pytest.raises(ValueError):
            view.save_public_fields(name, {key: "must not save"})
    assert view.save_public_fields(name, {"visible": "新值"}, expected={"visible": ""}, expected_schema=schema)
    assert view.public_value(name, "visible") == "新值"
    with pytest.raises(ValueError):
        view.save_public_fields(name, {"visible": "overwrite"}, expected={"visible": ""})
    assert view.public_value(name, "visible") == "新值"
    assert view.save_form_field(name, "token", "user edit", expected_field=schema.get_field("token")) == (True, "user edit")
    assert store.get(name, "hidden") == "synthetic hidden only"
    replacement = PluginConfigSchema(name, "新代", list(schema.fields))
    registry.register(replacement)
    assert not view.form_values(name, expected_schema=schema)
    assert not view.save_public_fields(name, {"visible": "stale"}, expected_schema=schema)
    assert view.public_value(name, "visible") == "新值"


def test_pipeline_projection_and_write_only_declared_thresholds(settings):
    name, _, _, _, store = settings
    view = dependencies.ui_settings
    group, = view.pipeline_groups()
    assert group["id"] == f"{name}:budget"
    assert [f.key for f in group["fields"]] == ["trigger"]
    assert view.pipeline_values() == {f"{name}::trigger": 20}
    assert not view.save_pipeline_fields(name, {"visible": "not a threshold"})
    assert not view.save_pipeline_fields(name, {"token": "not a threshold"})
    assert view.save_pipeline_fields(name, {"trigger": "30"})
    assert store.get(name, "trigger") == "30"


def test_monitor_fallback_and_aggregates_are_owned_by_domain(monkeypatch):
    calls = []

    def inspect(action, *, page, limit, **kwargs):
        calls.append((action, page, limit, kwargs))
        return {"summary": {"plugins": 2}, "items": [{"name": "one"}] if page == 1 else [],
                "total": 2, "has_more": False, "tasks": [{"active": 1, "queued": 2}, {"active": 4, "queued": 3}]}

    monkeypatch.setattr("plugins.extension_host.capabilities.inspection.inspect_plugins", inspect)
    view = dependencies.ui_settings
    report = view.runtime_overview(query="foo", issues_only=True, page=2)
    assert report["page"] == 1 and report["pages"] == 1 and report["active"] == 5 and report["queued"] == 5
    assert "tasks" not in report
    assert calls == [("overview", 2, 30, {"query": "foo", "issues_only": True}),
                     ("overview", 1, 30, {"query": "foo", "issues_only": True})]
    view.runtime_detail("one", page=2)
    assert calls[-1] == ("detail", 2, 30, {"plugin": "one"})


def test_schema_replaced_between_validation_and_locked_save(settings, monkeypatch):
    name, schema, registry, _, store = settings
    original = PluginConfigStore.set_values

    def replace_before_lock(self, plugin, values, **kwargs):
        registry.register(PluginConfigSchema(name, "新代", list(schema.fields)))
        return original(self, plugin, values, **kwargs)

    monkeypatch.setattr(PluginConfigStore, "set_values", replace_before_lock)
    with pytest.raises(ValueError):
        settings_ui.save_public_fields(name, {"visible": "stale"})
    registry.register(schema)
    assert settings_ui.save_form_field(
        name, "visible", "stale", expected_field=schema.get_field("visible"),
    ) == (False, None)
    assert not store.get(name, "visible")


def test_local_control_rejects_replaced_fields_and_keeps_secrets_out_of_metadata(settings):
    import json

    name, schema, registry, _, store = settings
    view = dependencies.ui_settings
    description = view.form_description_v1(name)
    metadata = json.dumps(description)
    assert not any(key in metadata for key in ("DFX_SETTINGS_UI_TEST_ENV", "synthetic", "hidden", "default", "args"))
    generation = description["generation"]
    fields = {row["key"]: row["revision"] for row in description["fields"]}
    assert view.save_local_control_v1(name, generation, "visible", fields["visible"], " abc ")["actual"] == "abc"
    assert not view.save_local_control_v1(name, generation, "token", fields["visible"], "invalid")["saved"]
    assert store.get(name, "token") == "synthetic password only"
    registry.register(PluginConfigSchema(name, "新代", list(schema.fields)))
    assert not view.local_form_values_v1(name, generation, list(fields.values()))
    assert not view.save_local_control_v1(name, generation, "visible", fields["visible"], "stale")["saved"]
    assert store.get(name, "visible") == "abc"


def test_desktop_contract_retires_unscoped_config_operations():
    for method in (
        "schema_for", "schemas", "form_values", "save_form_field", "public_value", "save_public_fields",
        "assistant_keys", "assistant_row", "save_assistant", "matches_local_field",
    ):
        with pytest.raises((AttributeError, KeyError, PermissionError)):
            getattr(dependencies.ui_settings, method)()
