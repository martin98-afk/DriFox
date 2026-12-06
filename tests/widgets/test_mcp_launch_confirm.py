"""启动确认经 Qt 主线程显示，关闭与迟到的点击只影响对应请求。"""

import asyncio

import pytest
from PySide6.QtWidgets import QWidget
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
