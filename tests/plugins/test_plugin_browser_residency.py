"""插件扩展和市场在重复挂起、恢复及热更新时不得保留旧页面资源。"""

import sys
import weakref
from importlib import import_module
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QCoreApplication, QEvent, pyqtSignal
from PyQt5.QtWidgets import QWidget

from tools.eol_guard import write_text_keep_eol as write

hub = import_module("plugins.plugin-hub.ui.page")


class _View(QWidget):
    loadFinished = pyqtSignal(bool)

    def page(self):
        return self

    def setWebChannel(self, channel):
        self.channel = channel


@pytest.mark.parametrize("name", ["plugin-hub", "plugin-marketplace"])
def test_suspend_releases_channel_bridge_and_queued_data(name, qtbot, monkeypatch):
    module = import_module(f"plugins.{name}.ui.webui.page")
    monkeypatch.setattr(module, "WebView", _View)
    monkeypatch.setattr(module.WebUIPage, "load", lambda self: None)
    page = module.WebUIPage()
    qtbot.addWidget(page)
    for _ in range(3):
        bridge, channel = page._bridge, page._channel
        payload = QWidget()
        ref = weakref.ref(payload)
        page.emit("data", payload)
        del payload
        page._suspend_view()
        page._resume_view()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert sip.isdeleted(bridge) and sip.isdeleted(channel)
        del bridge
        assert ref() is None


def test_registration_respects_unrelated_module_with_legacy_prefix(monkeypatch):
    ui = import_module("plugins.plugin-hub.ui")
    name = "ui_plugin_plugin_hub.third_party"
    mod = ModuleType(name)
    monkeypatch.setitem(sys.modules, name, mod)
    ui.register_ui({"ui.slots": Mock()})
    assert sys.modules.get(name) is mod


def test_hub_resolves_icons_once_per_plugin_and_drops_retired_entries(tmp_path, qapp):
    icon = tmp_path / "icon.svg"
    write(icon, "<svg/>")
    entries = [{"kind": "card", "key": str(i), "plugin_name": "demo"} for i in range(6)]
    resolve = Mock(return_value=icon)
    api = {"grouped": lambda: {"custom": entries}, "icon_path": resolve}

    class Page(hub.PluginHubPage):
        def __init__(self):
            QWidget.__init__(self)
            self._icons = {}
            self._track = None

        def _api(self):
            return api

        def _targets(self, api, grouped=None):
            return []

    page = Page()
    result = page._payload()
    assert all(row["icon"].startswith("data:image/svg+xml") for row in result["entries"])
    resolve.assert_called_once_with("demo")
    write(icon, "<svg width='10'/>")
    assert result["entries"][0]["icon"] != page._payload()["entries"][0]["icon"]
    entries.clear()
    assert not page._payload()["entries"] and not page._icons


def test_hub_missing_icon_does_not_stat_working_directory(monkeypatch):
    stat = Mock(wraps=hub.Path().lstat)
    monkeypatch.setattr(hub.Path, "lstat", stat)
    page = SimpleNamespace(_icons={})
    assert hub.PluginHubPage._icon_for(page, {"icon_path": lambda _: ""}, "demo") == ""
    stat.assert_not_called()


def test_hub_skips_oversize_icon_before_read(monkeypatch, tmp_path):
    icon = tmp_path / "huge.svg"
    write(icon, " " * (257 * 1024))
    read = Mock(wraps=icon.open)
    monkeypatch.setattr(type(icon), "open", read)
    page = SimpleNamespace(_icons={})
    assert hub.PluginHubPage._icon_for(page, {"icon_path": lambda _: icon}, "demo") == ""
    read.assert_not_called()


def test_subscription_does_not_hold_closed_page(monkeypatch, qapp):
    from drifox_zero.capabilities.registry import CapabilityRegistry
    from plugins.foundation.capabilities.ui_core import _ui_events
    from plugins.foundation.infra.ui_event_bus import UIEventBus

    bus = UIEventBus()
    monkeypatch.setattr(UIEventBus, "_instance", bus)
    registry = CapabilityRegistry()
    registry.register("ui.events", _ui_events)
    pool = registry.build_pool(surface="ui", plugin="plugin-hub", host=None, declared={"ui.events"})
    monkeypatch.setattr(hub, "pool_for", lambda *args, **kwargs: pool)

    class Page(hub.PluginHubPage):
        def __init__(self):
            QWidget.__init__(self)
            self._events = None
            self.refresh = Mock()

    try:
        page = Page()
        page._subscribe_events()
        bus.publish(hub.EV_PLUGIN_ENTRIES_CHANGED)
        page.refresh.assert_called_once_with()
        assert len(bus._subs) == 3
        ref = weakref.ref(page)
        page.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert not bus._subs and not registry._effects
        del page
        assert ref() is None
        assert "ui.events" in pool
    finally:
        registry.clear()


def test_hub_build_reads_one_sidebar_snapshot_and_rechecks_at_action_time(monkeypatch, qapp):
    def entry(plugin, key):
        return {"kind": "card", "key": key, "plugin_name": plugin, "title": plugin.title()}

    grouped = Mock(
        return_value={"custom": [entry("core", "one"), entry("core", "two")], "system": [entry("mine", "pinned")]}
    )
    fresh = Mock(return_value=[])
    lookup = Mock(side_effect=lambda plugin: SimpleNamespace(is_system=plugin == "core"))
    monkeypatch.setattr(hub, "caps_for", lambda *args, **kwargs: lambda: {"get": lookup})

    class Page(hub.PluginHubPage):
        def __init__(self):
            QWidget.__init__(self)
            self._icons = {}
            self._track = None

        def _api(self):
            return {"grouped": grouped, "entries": fresh}

    page = Page()
    assert page._payload()["targets"] == [{"plugin": "mine", "title": "Mine"}]
    grouped.assert_called_once_with()
    fresh.assert_not_called()
    assert lookup.call_count == 2
    assert page._targets(page._api()) == []
    fresh.assert_called_once_with()
