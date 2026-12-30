"""用实际完整主窗口验证长回答的搜索落点。"""

import sys

import pytest
from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtGui import QImage

from tests.perf.conftest import compact_output_plugin  # noqa: F401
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


@pytest.mark.ui
@pytest.mark.usefixtures("compact_output_plugin")
def test_search_buttons_reach_first_message_and_collapsed_results(ui_app, qtbot, ui_capture):
    """单行工具、截短预览和远端正文共用五处命中。检查最终合成的高亮位置。"""
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(chat)
    viewport = chat.chat_scroll_area.viewport()
    scroll = chat.chat_scroll_area.verticalScrollBar()
    try:
        messages = _make_messages(1, False)
        messages[0]["content"] = "搜索这些操作"
        for i in range(8):
            result = "搜索文件" if i == 1 else "完成"
            if i == 3:
                result = "\n".join(f"{'搜索' if j in (2, 77) else '普通行'} {j}" for j in range(90))
            messages.insert(
                -1,
                {
                    "role": "tool",
                    "name": "read" if i == 1 else "shell",
                    "tool_call_id": f"step-{i}",
                    "content": result,
                },
            )
        messages[-1]["content"] = "回答正文\n\n" * 80 + "搜索完成"
        sid = _seed_history(chat, messages, "搜索折叠结果")
        chat._switch_to_session_by_id(sid)
        qtbot.waitUntil(lambda: chat._displayed_session_id == sid and not chat._loading_session, timeout=10000)
        qtbot.waitUntil(lambda: scroll.maximum() > 1500)
        original = chat.chat_layout.contentsMargins()
        chat._toggle_message_search()
        bar = chat._message_search_bar
        bar.input.setText("搜索")
        qtbot.waitUntil(lambda: bar.result_label.text() == "1/5" and scroll.value() == 0)
        search_bottom = viewport.mapFromGlobal(bar.mapToGlobal(QPoint(0, bar.height()))).y()
        assert search_bottom > chat._session_bar.height() + bar.height()
        qtbot.waitUntil(lambda: _active_match_y(viewport) > search_bottom)

        def step(button, number):
            qtbot.mouseClick(button, Qt.LeftButton)
            assert bar.result_label.text() == f"{number}/5"

        step(bar.next_button, 2)
        qtbot.waitUntil(lambda: _active_match_y(viewport) > 110)
        step(bar.next_button, 3)
        qtbot.waitUntil(lambda: _active_match_y(viewport) > 260)
        ui_capture(bar, "search-step", delay=150)
        step(bar.next_button, 4)
        qtbot.waitUntil(lambda: scroll.value() > 500 and 50 < _active_match_y(viewport) < 150)
        ui_capture(chat, "search-tool-excerpt", delay=1)
        step(bar.next_button, 5)
        qtbot.waitUntil(lambda: scroll.value() > 2000 and _active_match_y(viewport) > 400)
        step(bar.previous_button, 4)
        qtbot.waitUntil(lambda: scroll.value() < 1500 and 50 < _active_match_y(viewport) < 150)
        step(bar.next_button, 5)
        step(bar.next_button, 1)
        qtbot.waitUntil(lambda: scroll.value() == 0 and search_bottom < _active_match_y(viewport) < search_bottom + 52)
        qtbot.mouseClick(bar.close_button, Qt.LeftButton)
        assert chat.chat_layout.contentsMargins() == original
        qtbot.waitUntil(lambda: _active_match_y(viewport) < 0)
    finally:
        chat._close_message_search()
        _reset_to_empty_session(chat)
