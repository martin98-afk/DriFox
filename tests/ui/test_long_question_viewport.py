"""用真实聊天视口验证超长提问的独立滚动和末项定位。"""

import pytest
from PyQt5.QtCore import QEvent, QPoint, Qt
from PyQt5.QtGui import QWheelEvent
from PyQt5.QtWidgets import QApplication

from plugins.qt_frontend.widgets.long_message import LongMessageEdit
from plugins.qt_frontend.widgets.message_search import highlight_user_text
from tests.ui.test_history_first_paint import _reset_to_empty_session


@pytest.mark.ui
def test_long_question_uses_inner_viewport(ui_app, qtbot, ui_capture):
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(chat)
    sections = [
        "在会话列表里打开昨天的讨论，找到上一次保存的草稿。",
        "打开工作台，在右侧选择需要引用的项目文件。",
        "把图片拖进输入框，调换顺序后再预览原图。",
        "收窄侧栏，检查正文换行和光标位置。",
        "返回上一条会话，确认草稿和阅读位置都还在。",
    ]
    text = "请根据下面的操作记录整理测试结果。\n\n" + "\n".join(
        f"{i + 1:04}    {sections[i % len(sections)]}" for i in range(2500)
    )
    card = chat._append_user_message(text)
    try:
        qtbot.waitUntil(card.isVisible)
        qtbot.wait(300)
        edit = card.viewer.text_edit
        assert isinstance(edit, LongMessageEdit)
        viewport = edit.viewport()
        bar = edit.verticalScrollBar()
        assert viewport is not None and bar is not None and bar.value() == 0
        pos = viewport.rect().center()
        wheel = QWheelEvent(
            pos,
            viewport.mapToGlobal(pos),
            QPoint(0, -72),
            QPoint(),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.ScrollUpdate,
            False,
        )
        QApplication.sendEvent(viewport, wheel)
        qtbot.waitUntil(lambda: bar.value() > 0)
        assert bar.value() < 12
        bottom = edit.cursorRect(edit.cursorForPosition(viewport.rect().bottomLeft()))
        assert bottom.bottom() <= viewport.height() + 1
        assert highlight_user_text(edit, "工作台", 2) == 500
        QApplication.sendEvent(bar, QEvent(QEvent.Type.Enter))
        ui_capture(chat.window(), "question-reading", 180)
        assert highlight_user_text(edit, "2500", 0) == 1
        assert edit.cursorRect().intersects(viewport.rect())
        assert edit.extraSelections()[0].cursor.selectedText() == "2500"
        assert card.viewer.get_plain_text() == text
    finally:
        _reset_to_empty_session(chat)
