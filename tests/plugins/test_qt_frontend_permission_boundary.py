"""Qt 提供端权限回归。以 aab12c3 的公开 ID 为下限，允许增量注册。"""

import json
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from drifox_zero.capabilities import catalog
from drifox_zero.capabilities.pool import CapabilityDenied
from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.qt_frontend.capabilities import ui_core
from plugins.qt_frontend.services import register_system

LEGACY_IDS = """
app.restart command.read command.reload conversation.activity file.open host.raw input.attach input.read
input.subscribe input.suggest input.write model.set permission.control plugin.entries plugin.preferences
plugin.trial project.read project.roots project.workspace_dialog project.write question.control session.active
session.approval session.focus session.history session.history.write session.lifecycle session.manage
session.title.commit stream.errors stream.subscribe team.member.open team.session theme.read ui.artifacts.show
ui.card.hide ui.card.show ui.clipboard.write ui.dialog ui.diff.review ui.exclusive ui.icons ui.notify
ui.panels ui.post ui.provider.connect_local ui.session_preview ui.settings.close ui.settings.open ui.slots
ui.surfaces ui.tray.notify ui.url.open ui.welcome.refresh ui.widgets.edge_navigator window.active
window.current window.events window.focus_main window.host window.list window.workbench
""".split()
HIGH = """
app.restart host.raw model.set permission.control plugin.preferences plugin.trial project.write session.active
session.approval session.history.write session.manage session.title.commit team.session ui.panels
ui.provider.connect_local ui.slots ui.surfaces
""".split()


def test_qt_catalog_preserves_ids_and_high_risk_levels(registry):
    assert set(LEGACY_IDS) <= set(pool(registry, None, *LEGACY_IDS).names())
    for cid in LEGACY_IDS:
        spec = catalog.get(cid)
        assert spec is not None and "ui" in spec.surfaces, cid
        if cid in HIGH:
            assert spec.level == "high", cid


@pytest.fixture
def registry(qapp):
    reg = CapabilityRegistry()
    try:

        def register(cid, provider, **options):
            options.setdefault("surface", "ui")
            options.setdefault("owner", "qt_frontend")
            reg.register(cid, provider, **options)

        register_system(SimpleNamespace(surface="ui", register=register))
        yield reg
    finally:
        reg.clear()


def pool(registry, host, *ids):
    return registry.build_pool(plugin="qt-reader", surface="ui", host=host, declared=set(ids))


@pytest.mark.parametrize("key", ["enter_exclusive_ui_mode", "exit_exclusive_ui_mode"])
def test_legacy_and_group_access_follow_the_declared_id(registry, key):
    host = Mock()
    reader = pool(registry, host, "ui.notify")
    allowed = pool(registry, host, "ui.exclusive")
    # A real scope owns its opaque token, not the caller's source string.
    if key == "exit_exclusive_ui_mode":
        allowed.legacy("enter_exclusive_ui_mode", "ui.exclusive")("example")
    allowed.legacy(key, "ui.exclusive")("example")
    host.enter_exclusive_ui_mode.assert_called_once()
    token = host.enter_exclusive_ui_mode.call_args.args[0]
    assert token.startswith("qt-reader:") and token != "example"
    if key == "exit_exclusive_ui_mode":
        host.exit_exclusive_ui_mode.assert_called_once_with(token)
    else:
        host.exit_exclusive_ui_mode.assert_not_called()
    with pytest.raises(CapabilityDenied):
        reader.legacy(key, "ui.notify")
    with pytest.raises(CapabilityDenied):
        reader.legacy(key, "ui.exclusive")
    assert set(reader.group(catalog.get("ui.notify").group)) == {"ui.notify"}
    assert reader.names() == ["ui.notify"]
    for cid in HIGH:
        with pytest.raises(CapabilityDenied) as err:
            reader.require("ui.notify", cid)
        assert err.value.reason == "undeclared"
    assert pool(registry, host, "host.raw")["host.raw"] is host


@pytest.mark.parametrize(
    ("read", "write", "method"),
    [
        ("project.read", "project.write", "create"),
        ("session.history", "session.history.write", "archive"),
    ],
)
def test_desktop_domain_cannot_inherit_write_from_read(read, write, method):
    from plugins.qt_frontend.capabilities.frontend_binding import _Connection

    mutate = Mock(return_value=True)
    ready = {read: {"list": lambda: ["local"]}, write: {method: mutate}}
    action = f"{write}.{method}"
    reader = _Connection(ready, None, False, features=[read])
    writer = _Connection(ready, None, False, features=[write])
    assert reader.desktop(f"{read}.list") == ["local"]
    for forbidden in (action, f"{read}.{method}", "host.raw", "permission.control", "model.set"):
        assert forbidden not in reader.desktop("describe")["actions"]
        with pytest.raises(PermissionError):
            reader.desktop(forbidden)
    mutate.assert_not_called()
    assert writer.desktop(action) is True
    mutate.assert_called_once_with()
    with pytest.raises(PermissionError):
        writer.desktop(f"{read}.list")


def test_same_call_id_cannot_cross_windows_or_follow_a_session_switch(registry, monkeypatch):
    from PyQt5.QtWidgets import QWidget
    from plugins.qt_frontend.capabilities import active_session

    confirm = Mock(return_value=True)  # simulate explicit human decision in synthetic test only
    monkeypatch.setattr(active_session, "confirm_allow", confirm)

    def window(name, sid):
        win = QWidget()
        win._window_id = name
        win._current_session_id = sid
        win.backend = SimpleNamespace(
            owns_session=lambda value: value == sid,
            selected_session_id=sid,
            pending_interaction=lambda *, session_id: pending if session_id == sid and win._pending_permission_id else {},
            respond_interaction=Mock(side_effect=lambda **kw: (setattr(win, "_pending_permission_id", None) or {"accepted": True})),
        )
        pending = {"type": "permission_requested", "session_id": sid, "request_id": "r-" + name,
                   "call_id": "same", "title": name, "interaction_seq": 1}
        win.session_manager = SimpleNamespace(
            get_current_session=lambda: SimpleNamespace(session_id=win._current_session_id)
        )
        win._pending_permission_id = win._manual_permission_id = "same"
        win._pending_permission_tool = {"title": name}
        win._permission_floating_widget = Mock()
        return win

    windows = {"left": window("left", "a"), "right": window("right", "b")}
    monkeypatch.setattr(ui_core, "_resolve_window_by_id", windows.get)
    monkeypatch.setattr(
        ui_core, "_resolve_tab_window", lambda: SimpleNamespace(get_current_window=lambda: windows["right"])
    )
    for label, sid, other in (("left", "a", "b"), ("right", "b", "a")):
        win = windows[label]
        caps = pool(registry, win, "window.current", "permission.control")
        current = caps["window.current"]()
        assert (current["window_id"], current["session_id"]) == (label, sid)
        control = caps["permission.control"]
        assert control["snapshot"](label, sid, "same")["title"] == label
        assert control["snapshot"](label, other, "same") == {}
        assert not control["answer"](label, other, "same", "allow")
        win._current_session_id = "new"
        assert control["snapshot"](label, sid, "same") == {}
        assert not control["answer"](label, sid, "same", "deny")
        win._permission_floating_widget._decide.assert_not_called()
        win._current_session_id = sid
        decision = "allow" if label == "left" else "deny"
        assert control["answer"](label, sid, "same", decision)
        assert not control["answer"](label, sid, "same", decision)
        win.backend.respond_interaction.assert_called_once_with(session_id=sid, request_id="r-"+label,
            call_id="same", decision=decision, text="", interaction_seq=1)
        win.close()
    confirm.assert_called_once()


def test_gateway_rejects_qt_objects_in_results_and_event_replay(qapp, monkeypatch):
    from PyQt5.QtCore import QObject
    from plugins.session_backend.capabilities.session import public_data

    protocol = import_module("plugins.frontend-gateway.services.protocol")

    def dispatch(fn):
        fn()
        return True

    monkeypatch.setattr(protocol, "post_to_main", dispatch)
    payload = {"items": [{"value": "local"}]}
    bridge = protocol.Bridge(
        {"session.state": lambda **kw: payload, "session.command": Mock(), "session.events": Mock()}
    )

    def call(method):
        return json.loads(bridge.exchange(json.dumps({"id": 7, "method": method})))

    try:
        assert call("session.state") == {"id": 7, "result": payload}
        payload["items"][0]["value"] = QObject()
        assert public_data(payload) == {"items": [{"value": None}]}
        assert call("session.state") == {"id": 7, "error": {"code": "invalid_request"}}
        events = protocol.Events()
        with pytest.raises(TypeError):
            events.append({"seq": 1, "body": payload})
        payload.clear()
        for method in ("host.raw", "window.active", "permission.control"):
            assert call(method) == {"id": 7, "error": {"code": "invalid_request"}}
        assert events.read(0) == {"events": [], "resync": False}
        events.append({"seq": 1, "body": "ok"})
        assert events.read(0)["events"] == [{"seq": 1, "body": "ok"}]
    finally:
        bridge.close()
