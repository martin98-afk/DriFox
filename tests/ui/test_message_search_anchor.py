"""用实际完整主窗口验证长回答的搜索落点。"""

import sys

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QImage

from tests.ui.test_history_first_paint import _make_messages, _reset_to_empty_session, _seed_history


def _active_match_y(viewport):
    """直接检查当前命中的橙色底，避免仅凭滚动值判定正文可见。"""
    image = viewport.grab().toImage().convertToFormat(QImage.Format_RGB32)
    pixels = image.constBits().asstring(image.byteCount())
    index = pixels.find((0xFFFFAD42).to_bytes(4, sys.byteorder) * 3)
    return index // image.bytesPerLine() / image.devicePixelRatioF()


@pytest.mark.ui
def test_find_in_tall_answer_keeps_match_visible(ui_app, qtbot, ui_capture):
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(chat)
    area = chat.chat_scroll_area
    viewport = area.viewport()
    scroll = area.verticalScrollBar()
    movement = []
    scroll.valueChanged.connect(movement.append)
    try:
        messages = _make_messages(1, False)
        messages[1]["content"] = "\n\n".join(
            ("定位目标" if i in (27, 32, 55) else "普通段落") + str(i) for i in range(70)
        )
        sid = _seed_history(chat, messages, "长回答连续定位")
        chat._switch_to_session_by_id(sid)
        qtbot.waitUntil(lambda: chat._displayed_session_id == sid and not chat._loading_session, timeout=10000)
        qtbot.waitUntil(lambda: scroll.maximum() > 900)
        chat._toggle_message_search()
        bar = chat._message_search_bar
        bar.input.setText("定位目标")
        qtbot.keyClick(bar.input, Qt.Key_Return)
        qtbot.waitUntil(lambda: bar.result_label.text() == "1/3" and _active_match_y(viewport) > 40)
        qtbot.waitUntil(lambda: chat._jump_target_card is None)
        first_y = _active_match_y(viewport)

        # 下一项已经在视口内，只移动高亮，不应先回到这条长回答的开头。
        movement.clear()
        qtbot.keyClick(bar.input, Qt.Key_Down)
        qtbot.waitUntil(lambda: _active_match_y(viewport) > first_y + 60)
        qtbot.wait(80)
        assert not movement
        ui_capture(chat, "message-search-visible", delay=1)

        # 下一项超出视口，前进和返回各需一次移动。等跳转复核后再比对画面。
        for key in (Qt.Key_Down, Qt.Key_Up):
            movement.clear()
            qtbot.keyClick(bar.input, key)
            qtbot.waitUntil(lambda: bool(movement))
            qtbot.wait(80)
            assert len(movement) == 1
            qtbot.waitUntil(lambda: 40 < _active_match_y(viewport) < viewport.height() - 40)

        # 提交下一项后立刻关闭，未返回的高亮及定位均应作废。
        movement.clear()
        qtbot.keyClick(bar.input, Qt.Key_Down)
        qtbot.keyClick(bar.input, Qt.Key_Escape)
        qtbot.waitUntil(lambda: bar.isHidden() and _active_match_y(viewport) < 0)
        assert not movement
        chat._toggle_message_search()
        bar.input.setText("定位目标")
        qtbot.keyClick(bar.input, Qt.Key_Return, Qt.ShiftModifier)
        qtbot.waitUntil(lambda: bar.result_label.text() == "3/3" and _active_match_y(viewport) > 40)

        # 手动滚动接管后，迟到的正文位置回调应失效。
        chat._mark_user_scroll_input()
        scroll.setValue(100)
        chat._position_search_match(chat._message_search_active_card, 1200)
        assert scroll.value() == 100
    finally:
        scroll.valueChanged.disconnect(movement.append)
        chat._close_message_search()
        _reset_to_empty_session(chat)
