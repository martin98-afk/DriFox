"""通过插件使用的能力池和真实 Qt 控件检查挂载边界。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5 import sip
from PyQt5.QtWidgets import QWidget

from drifox_zero.capabilities.bootstrap import ensure_registered
from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.capabilities.scope import PluginScope
from plugins.qt_frontend.capabilities.mounts import mount


def test_reentrant_and_queued_rollback():
    for queued in (False, True):
        scope = PluginScope("demo", "ui")
        pending = []
        events = []
        dispatch = pending.append if queued else lambda fn: fn()
        with pytest.raises(RuntimeError, match="注册期间"):
            with mount(scope, dispatch, lambda: events.append("detach")):
                scope.close()
                events.append("constructed")
        for fn in pending:
            fn()
        assert events == ["constructed", "detach"]


@pytest.fixture
def caps(qapp, fresh_registry, monkeypatch):
    reg = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", reg)
    ensure_registered("ui")
    yield reg
    reg.clear()


def pool(caps, plugin, cap, host=None):
    return caps.build_pool(plugin=plugin, host=host, surface="ui", declared={cap})


def test_exclusive_aliases_and_generation(caps):
    locks = set()
    host = SimpleNamespace(enter_exclusive_ui_mode=locks.add, exit_exclusive_ui_mode=locks.remove)
    cap = "ui.exclusive"
    a = pool(caps, "a", cap, host)
    b = pool(caps, "b", cap, host)
    a[cap]("same")
    a.legacy("enter_exclusive_ui_mode", cap)("same")
    b[cap]("same", False)
    assert len(locks) == 1
    b[cap]("same")
    assert len(locks) == 2
    a.legacy("exit_exclusive_ui_mode", cap)("same")
    assert len(locks) == 1
    caps.release_plugin("b")
    assert not locks
    with pytest.raises(PermissionError):
        b[cap]("same")


@pytest.mark.parametrize("release", ["caller", "provider", "parent"])
def test_panel_follows_both_scopes_and_parent(caps, qtbot, release):
    slots = pool(caps, "provider", "ui.slots")["ui.slots"]
    slots("register", slot="card:floating", entry_id="test", title="测试", widget_class=QWidget, container="right")
    panels = pool(caps, "caller", "ui.panels")["ui.panels"]
    parent = QWidget()
    qtbot.addWidget(parent)
    parent.show()
    assert any(row["id"] == "card:test" for row in panels("list"))
    frame = panels("create", panel="card:test", parent=parent)
    frame.show()
    assert frame.isVisible()
    if release == "parent":
        parent.deleteLater()
    else:
        caps.release_plugin(release)
    qtbot.waitUntil(lambda: sip.isdeleted(frame), timeout=2000)
    caps.release_plugin("caller")


def test_reveal_does_not_deliver_to_replacement(caps, fresh_registry, monkeypatch):
    slots = pool(caps, "demo", "ui.slots")["ui.slots"]
    key = dict(slot="card:floating", entry_id="test")

    def register():
        slots("register", **key, title="测试", widget_class=QWidget, container="right")

    def replace(*args, **kwargs):
        slots("unregister", **key)
        register()

    register()
    widget = Mock()
    monkeypatch.setattr(fresh_registry, "reveal_floating_card", replace)
    monkeypatch.setattr(fresh_registry, "get_floating_card_widget", lambda *a, **kw: widget)
    show = pool(caps, "demo", "ui.card.show")["ui.card.show"]
    assert not show("test", reveal=True, payload={"local": True})
    widget.on_card_revealed.assert_not_called()


def test_welcome_stops_after_provider_replacement(caps, fresh_registry, monkeypatch):
    tab = SimpleNamespace(plugin_name="demo")
    tabs = {"page": tab}
    monkeypatch.setattr(fresh_registry, "get_welcome_tabs", lambda: tabs)
    first, second = Mock(_welcome_mode="page"), Mock(_welcome_mode="page")
    first.set_welcome_mode.side_effect = lambda _: tabs.update(page=SimpleNamespace(plugin_name="demo"))
    for name, card in (("one", first), ("two", second)):
        fresh_registry._window_main_widgets[name] = SimpleNamespace(_window_id=name, _welcome_card_cache={name: card})
    refresh = pool(caps, "demo", "ui.welcome.refresh")["ui.welcome.refresh"]
    assert refresh("page") == 1
    second.set_welcome_mode.assert_not_called()


def test_slot_refresh_failure_rolls_back(caps, fresh_registry, monkeypatch):
    from plugins.qt_frontend.capabilities import slots

    add = pool(caps, "demo", "ui.slots")["ui.slots"]
    monkeypatch.setattr(slots, "_refresh", Mock(side_effect=[RuntimeError("refresh"), None]))
    with pytest.raises(RuntimeError, match="refresh"):
        add("register", slot="toolbar:input", entry_id="launch", on_click=lambda _: None)
    assert not fresh_registry._slot_handles
    assert not fresh_registry.get_input_buttons()
    assert "launch" not in fresh_registry._ui_commands
