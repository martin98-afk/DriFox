"""启动确认经 Qt 主线程显示，关闭与迟到的点击只影响对应请求。"""

from tests.mcp_settings_harness import bind_connections
import asyncio

import pytest
from PyQt5.QtWidgets import QWidget
from plugins.qt_frontend.qt import PushButton

from plugins.qt_frontend.widgets import mcp_confirm_bar
from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow


@pytest.mark.asyncio
async def test_retry_after_deny_and_expired_click(qapp, monkeypatch):
    parent = QWidget()
    bridge = mcp_confirm_bar._ConfirmBridge(qapp)
    monkeypatch.setattr(TabManagerWindow, "get_instance", lambda: parent)
    monkeypatch.setattr(mcp_confirm_bar, "_bridge", bridge)

    async def prompt():
        return await mcp_confirm_bar.ask_mcp_launch("demo", ["node", "demo.js"], "demo/.mcp.json")

    async def open_request():
        task = asyncio.create_task(prompt())
        await asyncio.sleep(0)
        qapp.processEvents()
        bar, = bridge._bars.values()
        return task, {btn.text(): btn for btn in bar.findChildren(PushButton)}

    try:
        for label, decision in [("本次拒绝", "deny"), ("仅允许这次", "once"), ("始终允许此命令和参数", "always")]:
            task, buttons = await open_request()
            buttons[label].click()
            assert await asyncio.wait_for(task, timeout=1) == decision
            qapp.processEvents()
            assert not bridge._bars

        stale, old_buttons = await open_request()
        stale.cancel()
        with pytest.raises(asyncio.CancelledError):
            await stale
        fresh, new_buttons = await open_request()
        old_buttons["始终允许此命令和参数"].click()
        assert not fresh.done()
        new_buttons["本次拒绝"].click()
        assert await asyncio.wait_for(fresh, timeout=1) == "deny"
    finally:
        qapp.processEvents()
        parent.close()
        bridge.deleteLater()


def test_failure_notice_opens_server_once_without_launch(qapp, monkeypatch):
    from unittest.mock import Mock

    parent = QWidget()
    bridge = mcp_confirm_bar._ConfirmBridge(qapp)
    monkeypatch.setattr(TabManagerWindow, "get_instance", lambda: parent)
    monkeypatch.setattr(mcp_confirm_bar, "_bridge", bridge)
    registry = Mock()
    monkeypatch.setattr("plugins.qt_frontend.ui_plugin_registry.UIPluginRegistry.get_instance", lambda: registry)
    try:
        for _ in range(2):
            mcp_confirm_bar.notify_connection_failure("wiki", "请检查服务配置。")
        qapp.processEvents()
        assert not bridge._bars and list(bridge._failures) == ["wiki"]
        btn = bridge._failures["wiki"].findChild(PushButton)
        assert btn.text() == "检查设置"
        btn.click()
        registry.reveal_floating_card.assert_called_once_with("capability-manager")
        registry.get_floating_card_widget.return_value.open_mcp_server.assert_called_once_with("wiki")
    finally:
        parent.close()
        bridge.deleteLater()
        qapp.processEvents()


@pytest.mark.parametrize("flow", ["oauth", "key", "cancelled", "changed", "off"])
def test_recovery_button_authorizes_or_opens_configured_page(qapp, qtbot, monkeypatch, flow):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from plugins.tool_backend.toolkit.mcp_tools import _connection_feedback
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import _McpListBridge

    config = {"name": "docs", "_source": "/plugins/demo/.mcp.json", "type": "http",
              "enabled": False, "onDemand": True, "url": "https://service.example/mcp"}
    if flow == "key":
        config["credential"] = {"label": "Key", "getUrl": "https://keys.example/apply"}
    else:
        config["auth"] = {"type": "oauth"}
    settings = SimpleNamespace(ai_capability_management=SimpleNamespace(value=True), mcp_enabled=SimpleNamespace(value=True))
    parent = QWidget()
    qtbot.addWidget(parent)
    monkeypatch.setattr(mcp_confirm_bar, "_bridge", mcp_confirm_bar._ConfirmBridge(qapp))
    monkeypatch.setattr(TabManagerWindow, "get_instance", lambda: parent)
    card = _McpListBridge(parent)
    card.cfg = settings
    manager = Mock()
    manager.enable_ephemeral.return_value = (True, [])
    card._get_servers = lambda: [config]
    sources = Mock()
    sources.get_mcp_servers = card._get_servers
    monkeypatch.setattr("plugins.extension_host.services.settings_ui._manager", lambda: sources)
    card._get_mcp_manager = lambda: manager
    bind_connections(card, manager)
    page = Mock()
    page.start_mcp_recovery = card.start_recovery
    registry = Mock()
    registry.get_floating_card_widget.return_value = page
    monkeypatch.setattr("plugins.qt_frontend.ui_plugin_registry.UIPluginRegistry.get_instance", lambda: registry)
    monkeypatch.setattr("plugins.foundation.utils.config.Settings.get_instance", lambda: settings)
    from plugins.qt_frontend import links

    opened = Mock(return_value=True)
    handler = Mock(return_value=opened)
    monkeypatch.setattr(links, "caps_for", handler)
    saved = Mock(return_value=True)
    monkeypatch.setattr("plugins.tool_backend.toolkit.mcp_tools.set_credential", saved)
    oauth = Mock()
    oauth.authorize.return_value = SimpleNamespace(status="cancelled" if flow=="cancelled" else "done", error="")
    monkeypatch.setattr("plugins.integrations.mcp_oauth.McpOAuthManager.get_instance", lambda: oauth)
    monkeypatch.setattr("plugins.qt_frontend.qt.InfoBar.success", Mock())
    monkeypatch.setattr("plugins.qt_frontend.qt.InfoBar.info", Mock())
    bridge = mcp_confirm_bar._bridge
    try:
        msg = _connection_feedback("docs", "HTTP 401 private-token", on_demand=True, config=config)
        assert "private-token" not in msg and "https://" not in msg
        qapp.processEvents()
        button = bridge._failures["docs"].findChild(PushButton)
        assert button.text() == ("获取 API Key" if flow=="key" else "去授权")
        opened.assert_not_called()
        oauth.authorize.assert_not_called()
        if flow=="changed":
            config["url"]="https://other.example"
        elif flow=="off":
            settings.ai_capability_management.value=False
        button.click()
        page.open_mcp_server.assert_called_once_with("docs")
        if flow in ("changed","off"):
            oauth.authorize.assert_not_called()
            manager.enable_ephemeral.assert_not_called()
            return
        if flow=="key":
            handler.assert_called_once_with("browser.open", surface="ui")
            opened.assert_called_once_with("https://keys.example/apply")
            manager.enable_ephemeral.assert_not_called()
            card._write_credential("docs","test-only")
            saved.assert_called_once_with("demo","docs","test-only")
        else:
            qtbot.waitUntil(lambda: oauth.authorize.called, timeout=1500)
            qtbot.waitUntil(lambda: not card._recoveries, timeout=1500)
        if flow=="cancelled":
            manager.enable_ephemeral.assert_not_called()
        else:
            qtbot.waitUntil(lambda: manager.enable_ephemeral.called, timeout=1500)
            manager.enable_ephemeral.assert_called_once()
            assert manager.enable_ephemeral.call_args.kwargs["recovery"].valid(config)
        assert config["enabled"] is False
        manager.call_tool_sync.assert_not_called()
    finally:
        qapp.processEvents()
        bridge.deleteLater()


def test_parent_deletion_cancels_pending_prompt(qapp, monkeypatch):
    """销毁窗口时，仍在等待选择的启动请求应结束，不得默认授权。"""
    from concurrent.futures import Future

    from PyQt5 import sip

    parent = QWidget()
    bridge = mcp_confirm_bar._ConfirmBridge(qapp)
    monkeypatch.setattr(TabManagerWindow, "get_instance", lambda: parent)
    reply = Future()
    try:
        bridge._show("demo", ["node"], "demo/.mcp.json", reply)
        assert not reply.done()
        sip.delete(parent)
        assert reply.done() and reply.result() is None
        assert not bridge._bars
    finally:
        bridge.deleteLater()


def test_launch_in_narrow_panel_keeps_workbench_accessible(qapp, qtbot, monkeypatch):
    from concurrent.futures import Future

    from PyQt5.QtCore import QRect, Qt

    parent = QWidget()
    parent.resize(600, 450)
    area = QRect(319, 25, 270, 169)
    parent.notification_area = lambda: area
    parent.show()
    bridge = mcp_confirm_bar._ConfirmBridge(qapp)
    qtbot.addWidget(parent)
    monkeypatch.setattr(TabManagerWindow, "get_instance", lambda: parent)
    reply = Future()
    bridge._show("本机验证" * 10, ["example", "--help"], "本地", reply)
    bar = bridge._bars[reply]
    qtbot.waitUntil(lambda: area.contains(bar.geometry()))
    buttons = bar.findChildren(PushButton)
    assert len(buttons) == 3
    for button in buttons:
        assert parent.childAt(button.mapTo(parent, button.rect().center())) is button
    qtbot.mouseClick(next(b for b in buttons if b.text() == "本次拒绝"), Qt.LeftButton)
    assert reply.result(timeout=1) == "deny"
    bridge._close(reply)
    bridge.deleteLater()


def test_callback_confirmation_only_follows_native_button(qapp, monkeypatch):
    from plugins.qt_frontend.qt import PushButton

    parent = QWidget()
    bridge = mcp_confirm_bar._ConfirmBridge(qapp)
    monkeypatch.setattr(TabManagerWindow, "get_instance", lambda: parent)
    monkeypatch.setattr(mcp_confirm_bar, "_bridge", bridge)
    choices = []
    try:
        cancel = mcp_confirm_bar.begin_mcp_launch("fixture", ["python", "test.py"], "fixture", choices.append)
        assert callable(cancel)
        qapp.processEvents()
        assert choices == []
        bar, = bridge._bars.values()
        buttons = {btn.text(): btn for btn in bar.findChildren(PushButton)}
        buttons["仅允许这次"].click()
        qapp.processEvents()
        assert choices == ["once"] and not bridge._bars
        assert not cancel()
        cancel = mcp_confirm_bar.begin_mcp_launch("fixture", ["python", "test.py"], "fixture", choices.append)
        qapp.processEvents()
        assert cancel()
        qapp.processEvents()
        assert choices == ["once", None] and not bridge._bars
    finally:
        parent.close()
        bridge.deleteLater()
        qapp.processEvents()


@pytest.mark.asyncio
async def test_worker_consent_uses_remote_callback_without_local_frontend(monkeypatch):
    from types import SimpleNamespace
    from plugins.tool_backend import dependencies
    from plugins.tool_backend.toolkit.mcp_tools import MCPClientManager

    receipts = []
    cancelled = []

    def request(name, argv, source, done):
        receipts.append((name, argv, source))
        asyncio.get_running_loop().call_soon(done, "deny")
        return lambda: cancelled.append(True)

    monkeypatch.setattr(dependencies, "mcp_launch_consent", request)
    monkeypatch.setattr(dependencies, "dispatch", SimpleNamespace(frontend_attached=lambda: False))
    assert await MCPClientManager._ask_launch_consent("fixture", ["python", "test.py"], "fixture") == "deny"
    assert receipts == [("fixture", ["python", "test.py"], "fixture")] and cancelled == [True]


def test_neutral_consent_route_preserves_user_callback_and_cancellation(monkeypatch):
    from plugins.interaction_service import consent

    seen = []
    closed = []

    def frontend(name, argv, source, done):
        seen.append((name, argv, source))
        done("deny")
        return lambda: closed.append(True)

    choices = []
    monkeypatch.setattr(consent, "_frontend_consent", frontend)
    cancel = consent.mcp_launch_consent("fixture", ["node", "fixture.js"], "fixture", choices.append)
    assert seen == [("fixture", ["node", "fixture.js"], "fixture")]
    assert choices == ["deny"]
    cancel()
    assert closed == [True]


@pytest.mark.asyncio
async def test_neutral_consent_missing_frontend_denies_launch(monkeypatch):
    from types import SimpleNamespace
    from plugins.interaction_service import consent
    from plugins.tool_backend import dependencies
    from plugins.tool_backend.toolkit.mcp_tools import MCPClientManager

    monkeypatch.setattr(consent, "_frontend_consent", None)
    monkeypatch.setattr(dependencies, "mcp_launch_consent", consent.mcp_launch_consent)
    monkeypatch.setattr(dependencies, "dispatch", SimpleNamespace(frontend_attached=lambda: False))
    with pytest.raises(PermissionError, match="未提供 MCP 启动确认能力"):
        await MCPClientManager._ask_launch_consent("fixture", ["node", "fixture.js"], "fixture")


def test_neutral_route_resolves_desktop_provider_and_requires_button(qapp, monkeypatch):
    from plugins.interaction_service import consent
    from plugins.qt_frontend import frontend

    parent = QWidget()
    bridge = mcp_confirm_bar._ConfirmBridge(qapp)
    monkeypatch.setattr(TabManagerWindow, "get_instance", lambda: parent)
    monkeypatch.setattr(mcp_confirm_bar, "_bridge", bridge)
    monkeypatch.setattr(frontend, "available", lambda: True)
    choices = []
    try:
        cancel = consent.mcp_launch_consent("fixture", ["node", "fixture.js"], "fixture", choices.append)
        assert callable(cancel)
        qapp.processEvents()
        bar, = bridge._bars.values()
        assert choices == []
        deny = next(button for button in bar.findChildren(PushButton) if button.text() == "本次拒绝")
        deny.click()
        qapp.processEvents()
        assert choices == ["deny"] and not bridge._bars
        assert not cancel()
    finally:
        parent.close()
        bridge.deleteLater()
        qapp.processEvents()
