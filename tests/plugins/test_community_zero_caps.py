from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.contracts.capabilities import PoolContext

from plugins.foundation import dependencies
from plugins.foundation.capabilities import ui_core as config
from plugins.foundation.infra.ui_event_bus import UIEventBus
from plugins.integrations.capabilities import platform
from plugins.qt_frontend.capabilities import tool_core, ui_bridge, ui_core
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry


@pytest.fixture
def reg():
    registry = CapabilityRegistry()
    yield registry
    registry.clear()


def pool(reg, cap, provider, surface="ui", host=None):
    reg.register(cap, provider, surface=surface)
    return reg.build_pool(plugin="demo", host=host, surface=surface, declared={cap})


@pytest.mark.parametrize("release", ["unload", "replace"])
def test_ui_post_revokes_pending_callback(reg, monkeypatch, release):
    pending = []
    monkeypatch.setattr(ui_bridge, "_dispatch", lambda fn, wait: pending.append(fn))
    post = pool(reg, "ui.post", ui_core._ui_post)["ui.post"]
    callback = Mock()
    post(callback)
    pending.pop()()
    callback.assert_called_once()
    post(callback)
    if release == "unload":
        reg.release_plugin("demo")
    else:
        reg.unregister("ui.post", surface="ui")
        reg.register("ui.post", ui_core._ui_post, surface="ui")
    pending.pop()()
    callback.assert_called_once()
    with pytest.raises(PermissionError):
        post(callback)


def test_card_reveal_window_ownership_and_revocation(reg, monkeypatch):
    ui = Mock()
    window = object()
    ui._window_main_widgets = {"win": window}
    ui.get_floating_cards.return_value = {"card": SimpleNamespace(plugin_name="demo")}
    monkeypatch.setattr(UIPluginRegistry, "get_instance", lambda: ui)
    pending = []
    monkeypatch.setattr(ui_bridge, "_dispatch", lambda fn, wait: pending.append(fn) if not wait else pytest.fail())
    caps = pool(reg, "ui.card.show", tool_core._card_show, "tool", SimpleNamespace(_window_id="win"))
    reveal = caps["ui.card.show"]
    data = {"path": "report.docx"}
    assert reveal("card", payload=data) == {"submitted": True}
    data.clear()
    assert pending.pop()()
    ui.reveal_floating_card.assert_called_once_with("card", main_widget=window)
    ui.get_floating_card_widget.return_value.on_card_revealed.assert_called_once_with({"path": "report.docx"})
    ui.toggle_floating_card.assert_not_called()
    reveal("other")
    assert not pending.pop()()
    reveal("card")
    reg.release_plugin("demo")
    assert not pending.pop()()
    ui.reveal_floating_card.assert_called_once()
    hide = pool(reg, "ui.card.hide", ui_core._ui_card_hide)["ui.card.hide"]
    assert not hide("other", global_scope=True)
    assert hide("card", global_scope=True)
    ui.hide_floating_card_globally.assert_called_once_with("card")


def test_project_roots_and_refresh_only_active_owned_tabs(reg, monkeypatch):
    ui = Mock()
    ui._resolve_active_window_provider.return_value = lambda: {"project_root": "/active"}
    ui._context_providers = {"a": lambda: {"project_root": "/other"}, "b": Mock(side_effect=RuntimeError)}
    ui._context_provider = lambda: {"project_root": "/active"}
    ui.get_welcome_tabs.return_value = {"dashboard": SimpleNamespace(plugin_name="demo")}
    card = Mock(_welcome_mode="dashboard")
    other = Mock(_welcome_mode="other")
    ui._window_main_widgets = {
        wid: SimpleNamespace(_window_id=wid, _welcome_card_cache={wid: widget})
        for wid, widget in (("a", card), ("b", other))
    }
    monkeypatch.setattr(UIPluginRegistry, "get_instance", lambda: ui)
    assert ui_core._project_roots(None)() == ("/active", "/other")
    refresh = pool(reg, "ui.welcome.refresh", ui_core._welcome_refresh)["ui.welcome.refresh"]
    assert refresh("other") == 0
    assert refresh("dashboard") == 1
    card.set_welcome_mode.assert_called_once_with("dashboard")
    other.set_welcome_mode.assert_not_called()


def test_platform_changes_and_own_status(reg, monkeypatch):
    from im_services import gateway

    manager = Mock()
    manager.get_status.return_value = {
        "running": True,
        "platforms": {"demo": {"connected": True, "error": "details"}, "other": {"connected": False}},
    }
    service = object.__new__(gateway.GatewayService)
    service._manager = manager
    ctx = PoolContext("demo", "ui", reg)
    config_store = Mock()
    values = {"enabled": True, "id": "", "secret": ""}
    config_store.effective_values.return_value = values
    config_store.set_values.side_effect = lambda name, updates: values.update(updates) or True
    monkeypatch.setattr(dependencies, "plugin_config_store", SimpleNamespace(PluginConfigStore=lambda: config_store))
    bus = Mock()
    bus.publish.side_effect = lambda event, **payload: service.on_config_changed(payload)
    monkeypatch.setattr(UIEventBus, "get_instance", lambda: bus)
    write = config._plugin_config_write(None, ctx)
    definition = SimpleNamespace(
        source="plugin:demo",
        platform_id="demo",
        is_enabled=lambda: values["enabled"],
        set_enabled=lambda enabled: write("enabled", enabled),
    )
    monkeypatch.setattr(gateway.catalog, "list_platforms", lambda: [definition])
    monkeypatch.setattr(gateway.catalog, "get", lambda pid: definition)
    monkeypatch.setattr(platform, "im_action", lambda name: service.control)
    status = platform._platform_status(None, ctx)
    assert status() == {"running": True, "connected": True}
    assert platform._platform_status(None, PoolContext("other", "ui", reg))() is None
    assert write({"id": "test", "secret": "example"})
    manager.rebuild_plugin_platforms.assert_called_once_with("demo", restart_if_running=True)
    assert service.set_platform_enabled("demo", False)
    manager.stop_platform.assert_called_once_with("demo")
    assert write("enabled", True)
    manager.start_platform_async.assert_called_once_with("demo")
    assert config._plugin_config_reset(None, ctx)()
    config_store.reset.assert_called_once_with("demo")
    assert bus.publish.call_args == call("plugin.config.changed", plugin_name="demo", key="")
