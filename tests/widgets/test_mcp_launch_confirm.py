"""启动确认经 Qt 主线程显示，关闭与迟到的点击只影响对应请求。"""

import asyncio

import pytest
from PyQt5.QtWidgets import QWidget
from qfluentwidgets import PushButton

from app.widgets import mcp_confirm_bar
from app.widgets.tab_manager_window import TabManagerWindow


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
    monkeypatch.setattr("app.plugins.registries.ui_plugin_registry.UIPluginRegistry.get_instance", lambda: registry)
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
