"""从完整窗口的 Bot 页签进入，使用宿主已有模型，隔离窗口内验证发送、切换活动与悬浮返回。"""

import sys

import pytest
from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt5.QtGui import QInputMethodEvent, QMouseEvent

from plugins.model_backend.contracts.stream_sink import StreamEvent
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from tests.plugins.test_system_bot import ROOT, evaluate, wait_web


@pytest.mark.ui
def test_bot_main_entry_and_companion(ui_app, qtbot, monkeypatch, ui_capture):
    tm, app = ui_app["tm"], ui_app["app"]
    qtbot.waitUntil(lambda: not ui_app["chat_window"]._initialization_in_progress, timeout=30000)
    reg = UIPluginRegistry.get_instance()
    assert reg.ensure_plugin_loaded("system-bot", ROOT)
    tm._sync_plugin_titlebar_tabs()
    bot = sys.modules["ui_plugin_system_bot"]
    responses = []
    original = bot.model.capability

    def available(name):
        if name == "model.config":
            return lambda: {"模型名称": "default", "API_URL": "http://localhost"}
        return original(name)

    def stream(cfg, messages, *rest):
        assert cfg["模型名称"] == "default"
        responses.append(messages[-1]["content"])
        yield StreamEvent("content_delta", text="收到了，今天先整理目录，再核对每份资料的日期。")

    monkeypatch.setattr(bot.model, "capability", available)
    monkeypatch.setattr(bot.model, "stream", stream)
    panel = tm._tab_panel
    initial_sidebar = panel._collapsed
    tm.activate_registered_titlebar_tab("system-bot")
    chat = reg.get_floating_card_widget("system-bot")
    assert chat is not None
    qtbot.waitUntil(lambda: chat.isVisible() and chat.width() > 0 and not tm._content_stack.slide_in_progress())
    wait_web(qtbot, chat)
    controller = chat.c

    def read(code):
        return evaluate(qtbot, chat, "const $=s=>root.querySelector(s);" + code)

    def locate(selector):
        x, y = read(f"const r=$('{selector}').getBoundingClientRect();return [r.left+r.width/2,r.top+r.height/2]")
        pos = QPoint(round(x), round(y))
        child = chat.view.childAt(pos) or chat.view
        return child, child.mapFrom(chat.view, pos)

    def click(selector):
        child, pos = locate(selector)
        qtbot.mouseClick(child, Qt.MouseButton.LeftButton, pos=pos)

    try:
        assert controller.current is controller.primary
        assert read("return !!$('[data-main-chat]') && $('#dri-activity').hidden")
        qtbot.waitUntil(
            lambda: panel._collapsed and not panel._animating and panel.width() == panel._collapsed_min_width
        )
        ui_capture(tm, "bot-main-window")
        click("#content")
        qtbot.waitUntil(lambda: read("return root.activeElement.id==='content'"))
        event = QInputMethodEvent()
        event.setCommitString("帮我整理工作资料")
        app.sendEvent(tm.focusWidget(), event)
        qtbot.waitUntil(lambda: read("return $('#content').value==='帮我整理工作资料'"))
        qtbot.keyClick(tm.focusWidget(), Qt.Key.Key_Return)
        qtbot.waitUntil(lambda: bool(responses) and not controller.active)
        qtbot.waitUntil(lambda: read("return !!$('.dri-activity-link')"))
        assert responses == ["帮我整理工作资料"]
        assert read(
            "return $('#dri-main-mic').getBoundingClientRect().left >= $('#content').getBoundingClientRect().right-1"
        )
        click(".dri-portrait")
        qtbot.waitUntil(lambda: read("return !$('#dri-activity').hidden"))
        ui_capture(tm, "bot-activity-window")
        click(".dri-activity-top button:last-child")
        qtbot.waitUntil(lambda: read("return $('#dri-activity').hidden"))
        child, pos = locate(".dri-portrait")
        moves = []
        monkeypatch.setattr(tm.titleBar, "_start_system_move", moves.append)
        qtbot.mousePress(child, Qt.MouseButton.LeftButton, pos=pos)
        end = pos + QPoint(15, 9)
        move = QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(end),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        app.sendEvent(child, move)
        qtbot.mouseRelease(child, Qt.MouseButton.LeftButton, pos=end)
        assert not moves
        qtbot.waitUntil(lambda: bool(chat.companion and chat.companion.isVisible()))
        assert read("return $('#dri-activity').hidden")
        tm._show_conversation_view()
        qtbot.waitUntil(lambda: not chat.isVisible() and panel._collapsed == initial_sidebar and not panel._animating)
        assert chat.companion.isVisible() and not chat.companion.visibleRegion().isEmpty()
        assert chat.companion.timer.isActive()
        qtbot.mouseClick(chat.companion, Qt.MouseButton.LeftButton, pos=QPoint(39, 39))
        qtbot.waitUntil(lambda: chat.isVisible() and tm._tab_panel.active_titlebar_list_id == "system-bot")
        qtbot.waitUntil(lambda: panel._collapsed and not panel._animating)
        assert read("return $('#transcript').textContent.includes('整理目录')")
        assert responses == ["帮我整理工作资料"]
        qtbot.waitUntil(lambda: read("return window.driCompact && !$('#sidebar-show').offsetWidth"))
        click("#dri-main-more")
        qtbot.waitUntil(lambda: read("return !!$('#dri-expand-sidebar').offsetWidth"))
        click("#dri-expand-sidebar")
        qtbot.waitUntil(lambda: not panel._collapsed and not panel._animating)
        tm._show_conversation_view()
        qtbot.waitUntil(lambda: not chat.isVisible())
        tm.activate_registered_titlebar_tab("system-bot")
        qtbot.waitUntil(lambda: chat.isVisible() and not tm._content_stack.slide_in_progress())
        assert not panel._collapsed
    finally:
        if chat.companion:
            chat.companion.hide()
        tm._show_conversation_view()
