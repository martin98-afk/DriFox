"""首次发消息时，模型设置应能沿原路返回，不应留下失败消息或自动重发。"""

import sys

import pytest
from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtGui import QInputMethodEvent

from plugins.model_backend.contracts.stream_sink import StreamEvent
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from tests.plugins.test_system_bot import ROOT, evaluate, wait_web


@pytest.mark.ui
def test_bot_setup_preserves_draft_until_explicit_send(ui_app, qtbot, monkeypatch, ui_capture):
    tm = ui_app["tm"]
    qtbot.waitUntil(lambda: not ui_app["chat_window"]._initialization_in_progress, timeout=30000)
    reg = UIPluginRegistry.get_instance()
    assert reg.ensure_plugin_loaded("system-bot", ROOT)
    tm._sync_plugin_titlebar_tabs()
    bot = sys.modules["ui_plugin_system_bot"]
    model_list = []
    calls = []

    def resolve(member):
        if member.get("modelKey") != "Demo:one":
            raise ValueError("缺少聊天模型")
        return {"模型名称": "Test"}

    def stream(cfg, messages, *args):
        calls.append(messages[-1]["content"])
        yield StreamEvent("content_delta", text="已收到")

    monkeypatch.setattr(bot.model, "resolve", resolve)
    monkeypatch.setattr(bot.model, "stream", stream)
    tm.activate_registered_titlebar_tab("system-bot")
    chat = reg.get_floating_card_widget("system-bot")
    assert chat is not None
    qtbot.waitUntil(lambda: chat.isVisible() and chat.width() > 0)
    wait_web(qtbot, chat)
    controller = chat.c
    monkeypatch.setattr(controller.api, "models", lambda: model_list)
    initial = len(controller.data["jobs"])
    history = list(controller.current["chat"])

    def read(code):
        return evaluate(qtbot, chat, code)

    def click(selector):
        x, y = read(
            f"""const r = root.querySelector('{selector}').getBoundingClientRect();
            return [r.left + r.width / 2, r.top + r.height / 2]"""
        )
        assert x > 0 and y > 0
        pos = QPoint(round(x), round(y))
        child = chat.view.childAt(pos) or chat.view
        qtbot.mouseClick(child, Qt.MouseButton.LeftButton, pos=child.mapFrom(chat.view, pos))

    try:
        hint = "root.querySelector('.dri-model-setup')"
        draft = "return root.getElementById('content').value"
        qtbot.waitUntil(lambda: not tm._content_stack.slide_in_progress())
        click("#content")
        qtbot.waitUntil(lambda: read("return root.activeElement?.id === 'content'"))
        event = QInputMethodEvent()
        event.setCommitString("hello")
        ui_app["app"].sendEvent(tm.focusWidget(), event)
        qtbot.waitUntil(lambda: read(draft) == "hello")
        qtbot.keyClick(tm.focusWidget(), Qt.Key.Key_Return)
        qtbot.waitUntil(lambda: read(f"return {hint}.offsetWidth > 0"))
        assert read(draft) == "hello"
        assert controller.current["chat"] == history and len(controller.data["jobs"]) == initial
        ui_capture(tm, "bot-setup")
        # 热重开不能让上一次关闭的清理逻辑把新请求退回空列表。
        for attempt in range(2):
            if attempt:
                click("#submit")
                qtbot.waitUntil(lambda: read(f"return {hint}.offsetWidth > 0"))
            click(".dri-model-setup button")
            qtbot.waitUntil(lambda: tm._settings_fullwindow_active)
            card = tm._settings_fullwindow_card
            page = card.providerWebSection
            qtbot.waitUntil(lambda: page.isVisible() and page._committed_height > 0 and not page._waiting_for_content)
            assert card._provider_view_request == "wall"
            ui_capture(tm, f"bot-provider-{attempt}")
            qtbot.mouseClick(card._nav_back_btn, Qt.MouseButton.LeftButton)
            qtbot.waitUntil(
                lambda: (
                    not tm._settings_fullwindow_active
                    and tm._tab_panel.active_titlebar_list_id == "system-bot"
                    and tm._content_stack.currentIndex() == 1
                    # 返回动画开始时页面已可见，尚未处于按钮对应的最终坐标。
                    and not tm._content_stack.slide_in_progress()
                    and chat.visibleRegion().boundingRect().width() > 0
                )
            )
            assert read(draft) == "hello"
        model_list.append(dict(key="Demo:one", alias="Test", providerName="Demo", label="Test", thinkingLevels=[]))
        click("#submit")
        qtbot.waitUntil(lambda: read(f"return {hint}.querySelectorAll('button').length === 2"))
        click(".dri-model-setup button")
        option = "[role=menuitemradio][aria-checked=false]"
        qtbot.waitUntil(lambda: read(f"return !!root.querySelector('{option}')?.offsetWidth"))
        assert read("return root.getElementById('details-drawer').hidden")
        ui_capture(tm, "bot-choose")
        click(option)
        qtbot.waitUntil(
            lambda: (
                controller.current.get("modelKey") == "Demo:one"
                and read("return root.getElementById('details-drawer').hidden && root.activeElement?.id === 'content'")
            )
        )
        assert read(draft) == "hello"
        assert not calls and len(controller.data["jobs"]) == initial
        click("#submit")
        qtbot.waitUntil(lambda: bool(calls) and not controller.active)
        assert calls == ["hello"]
        assert len(controller.data["jobs"]) == initial + 1 and read(draft) == ""
    finally:
        tm._show_conversation_view()
