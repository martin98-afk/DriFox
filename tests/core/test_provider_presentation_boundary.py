"""Only synthetic provider definitions and account placeholders are used."""

from types import SimpleNamespace

from plugins.model_backend.core.modelmeta import provider_presentation as display, selection


def test_template_has_no_live_callbacks_or_account_values(monkeypatch):
    provider = SimpleNamespace(
        name="demo", capabilities={"login_hook": lambda: None, "unknown": "private"},
        preset_urls=["https://demo.invalid?key=private", "https://demo.invalid"], api_key="private",
    )
    monkeypatch.setattr(display, "_provider", lambda _: provider)
    template = display.provider_template("demo")
    assert template.has_login and not hasattr(template, "capabilities")
    assert "private" not in repr(template)
    assert display.provider_info("demo")["urls"] == ["https://demo.invalid"]


def test_parameter_snapshot_allowlists_only_model_keys(monkeypatch):
    monkeypatch.setattr(selection.model_capabilities, "apply_model_defaults", lambda config, *a, **kw: config)
    monkeypatch.setattr(selection.model_capabilities, "resolve_context_limit", lambda config: 8192)
    configs = {"cid": {"provider_name": "demo", "API_KEY": "private", "new_plugin_secret": "private"}}
    values = {"demo||m": {"温度": 0.4, "声明_支持思考": True, "unknown": "private"}}
    title, data, model = selection.parameter_snapshot(configs, values, "cid", "m")
    assert (title, model) == ("demo", "m")
    assert data == {"温度": 0.4, "声明_支持思考": True, "最大Token": 8192}
    assert configs["cid"]["API_KEY"] == "private"



def test_model_editor_cannot_write_connection_or_switch_config(monkeypatch):
    from plugins.model_backend.core.modelmeta import editor_settings

    saved = {"cid": {"provider_name": "demo", "API_KEY": "synthetic"}}
    cfg = SimpleNamespace(llm_saved_providers=SimpleNamespace(value=saved),
                          llm_model_overrides=SimpleNamespace(value={}),
                          set=lambda item, value, save: setattr(item, "value", value))
    monkeypatch.setattr(editor_settings, "base_settings", lambda: cfg)
    assert not editor_settings.save_parameters("cid", "old", "m", {"温度": 0.2})
    assert editor_settings.save_parameters("cid", "demo", "m", {"温度": 0.2, "API_KEY": "unexpected"})
    assert cfg.llm_model_overrides.value == {"demo||m": {"温度": 0.2}}
    assert saved["cid"]["API_KEY"] == "synthetic"



def test_provider_login_resolves_only_named_hook_once(monkeypatch):
    from threading import Event
    from plugins.qt_frontend.dependencies import editor_settings

    seen = []
    cancel = Event()

    def login(*, cancel_event):
        seen.append(cancel_event)
        return {"api_key": "synthetic", "private": "drop"}

    provider = SimpleNamespace(capabilities={"login_hook": login})
    monkeypatch.setattr(display, "_provider", lambda name: provider if name == "demo" else None)
    assert not editor_settings.provider_login("unknown", cancel_event=cancel)
    assert editor_settings.provider_login("demo", cancel_event=cancel) == {"api_key": "synthetic", "info": ""}
    cancel.set()
    assert not editor_settings.provider_login("demo", cancel_event=cancel)
    assert seen == [cancel]



def test_public_catalog_never_returns_live_provider(monkeypatch):
    from plugins.qt_frontend.dependencies import provider_catalog

    raw = SimpleNamespace(name="demo", api_key="private", capabilities={"login_hook": lambda: None})
    registry = SimpleNamespace(get=lambda name: raw, all=lambda: [raw])
    monkeypatch.setattr(display.ProviderRegistry, "get_instance", lambda: registry)
    row = provider_catalog.get("demo")
    assert row == provider_catalog.all()[0] and row.has_login
    assert not hasattr(row, "api_key") and not hasattr(row, "capabilities")
