"""Exercise the actual Qt commands with synthetic accounts and a fake credential store."""

from threading import Event, get_ident
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.foundation.services import provider_usage
from plugins.foundation.utils import config, secret_preferences
from plugins.model_backend.core.modelmeta import editor_settings as backend
from plugins.qt_frontend.dependencies import editor_settings
from plugins.qt_frontend.widgets.cards.settings import llm_settings_card as web, provider_setting_card as native


@pytest.fixture
def accounts(monkeypatch):
    cfg = SimpleNamespace(
        llm_saved_providers=SimpleNamespace(value={
            "one": {"provider_name": "demo", "name": "first", "API_KEY": "synthetic"},
            "two": {"provider_name": "demo"},
        }),
        llm_selected_model=SimpleNamespace(value="two"),
        secrets_locked=False,
        set=Mock(side_effect=lambda item, value, save: setattr(item, "value", value)),
    )
    monkeypatch.setattr(backend, "base_settings", lambda: cfg)
    monkeypatch.setattr(config, "Settings", SimpleNamespace(get_instance=lambda: cfg))
    monkeypatch.setattr(provider_usage, "invalidate", Mock())
    cfg.done = Event()
    cfg.purged = []
    def purge(cid):
        cfg.purged.append((cid, get_ident()))
        cfg.done.set()
    monkeypatch.setattr(secret_preferences, "purge_removed_provider", purge)
    return cfg


def test_rejected_commands_are_inert(accounts):
    cfg = accounts
    cfg.secrets_locked = True
    assert not editor_settings.select_default_v1("one")["ok"]
    assert not editor_settings.remove_provider_v1("one", "demo", "first")["ok"]
    cfg.secrets_locked = False
    assert not editor_settings.select_default_v1("gone")["ok"]
    assert not editor_settings.remove_provider_v1("one", "demo", "stale")["ok"]
    assert not editor_settings.remove_provider_v1("one", "other", "first")["ok"]
    provider_usage.cleanup_removed("one")
    provider_usage.invalidate.assert_not_called()
    cfg.set.assert_not_called()
    assert not cfg.purged


def test_web_confirm_and_default_fallback(qapp, accounts, monkeypatch):
    cfg = accounts
    bridge = SimpleNamespace(
        _providers=lambda: dict(cfg.llm_saved_providers.value), _card=Mock(), _section=Mock(),
        defaultProviderChanged=Mock(), providerChanged=Mock(), _refresh_items=Mock(),
    )
    web._ProviderListBridge._select_provider(bridge, "one")
    web._ProviderListBridge._select_provider(bridge, "one")
    bridge.defaultProviderChanged.emit.assert_called_once_with("one")
    monkeypatch.setattr(web, "_confirm_action", lambda *_: False)
    web._ProviderListBridge._remove_provider(bridge, "one")
    assert "one" in cfg.llm_saved_providers.value
    monkeypatch.setattr(web, "_confirm_action", lambda *_: True)
    web._ProviderListBridge._remove_provider(bridge, "one")
    assert cfg.done.wait(2)
    assert cfg.purged[0][0] == "one" and cfg.purged[0][1] != get_ident()
    provider_usage.invalidate.assert_called_once_with("one")
    assert list(cfg.llm_saved_providers.value) == ["two"]
    bridge.defaultProviderChanged.emit.assert_called_with("two")
    assert not bridge._is_deleting


def test_native_selection_and_legacy_removal(qapp, accounts, monkeypatch):
    cfg = accounts
    item = Mock(config_id="one", provider_name="demo", provider_info={"name": "first"})
    card = SimpleNamespace(
        _row_groups=[], _is_deleting=False, providers=dict(cfg.llm_saved_providers.value),
        configItem=cfg.llm_saved_providers, viewLayout=Mock(), _adjust_view_size=Mock(),
        defaultProviderChanged=Mock(), providerChanged=Mock(), _refresh_items=Mock(),
    )
    monkeypatch.setattr(native, "qconfig", SimpleNamespace(get=lambda item: item.value))
    native.ProviderListSettingCard._select_provider(card, item)
    assert cfg.llm_selected_model.value == "one"
    cfg.llm_selected_model.value = "demo"
    native.ProviderListSettingCard._remove_provider(card, item)
    assert cfg.done.wait(2)
    assert cfg.llm_selected_model.value == card.default_provider == "two"
    assert list(card.providers) == ["two"]
    card.defaultProviderChanged.emit.assert_called_with("two")


def test_last_removal_receipt_is_minimal(accounts):
    cfg = accounts
    cfg.llm_saved_providers.value.pop("two")
    cfg.llm_selected_model.value = "one"
    receipt = editor_settings.remove_provider_v1("one", "demo", "first")
    assert receipt == {"version": 1, "ok": True, "changed": True, "default_id": ""}
    assert cfg.done.wait(2)
    assert cfg.llm_saved_providers.value == {}
