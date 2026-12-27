"""验证工作台开合和拖拽期间聊天视口持续存在且可见。"""
import pytest

from tests.ui._chat_pixels import count_body_pixels
from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt5.QtGui import QMouseEvent
from PyQt5.QtWidgets import QApplication

@pytest.mark.ui
@pytest.mark.parametrize("action", ["open", "close", "drag"])
def test_workbench_keeps_painted_text(ui_app, qtbot, action):
    from plugins.qt_frontend.widgets.message_card import MessageCard
    from tests.ui.test_history_first_paint import _reset_to_empty_session

    tm, mw = ui_app['tm'], ui_app['chat_window']
    # 窗口由整组测试共用。历史虚拟列表可能把第一张卡挤到视口外并暂停分帧。
    _reset_to_empty_session(mw)
    viewport = mw.chat_scroll_area.viewport()
    original_size = tm.size()
    was_open = tm.is_workbench_visible()
    width = tm._wb_width_memory
    session_width = getattr(mw, "_workbench_width_memory", 0)
    tm.resize(1200, 700)
    tm.set_workbench_visible(action != 'open', animate=False)
    qtbot.wait(500)
    card = MessageCard(role='assistant')
    mw.chat_layout.insertWidget(0, card)
    card.set_content('\n\n'.join(["<span style='color:#f00883'>█████████████████████████████████</span>"] * 6))
    card.ensure_rendered()
    qtbot.waitUntil(lambda: card.viewer._is_js_ready and card.viewer.isVisible(), timeout=10000)
    mw.chat_scroll_area.verticalScrollBar().setValue(0)
    mw._do_debounced_resize()
    qtbot.wait(400)
    widths = []
    pixel_counts = []
    frames = []
    handle = tm._splitter_right_handle
    try:
        qtbot.waitUntil(lambda: count_body_pixels(card) > 20, timeout=5000)
        before = count_body_pixels(card)
        start_width = mw.chat_scroll_area.width()
        if action == "drag":
            qtbot.mousePress(handle, Qt.LeftButton)
        else:
            tm.toggle_workbench()
        origin = handle.mapToGlobal(handle.rect().center())
        for i in range(32):
            if action == 'drag' and i < 12:
                dest = origin - QPoint(8 * (i if i < 8 else 16 - i), 0)
                move = QMouseEvent(QEvent.MouseMove, QPointF(handle.mapFromGlobal(dest)), QPointF(dest),
                                   Qt.NoButton, Qt.LeftButton, Qt.NoModifier)
                QApplication.sendEvent(handle, move)
            elif action == 'drag' and i == 12:
                qtbot.mouseRelease(handle, Qt.LeftButton)
            qtbot.wait(8)
            widths.append(mw.chat_scroll_area.width())
            pixel_counts.append(count_body_pixels(card))
            frames.append(
                (
                    card.viewer.isVisible()
                    and viewport.rect().intersects(card.viewer.rect().translated(card.viewer.mapTo(viewport, QPoint()))),
                    not card.resize_placeholder.isVisible(),
                    tm._content_area.updatesEnabled(),
                )
            )
    finally:
        if action == 'drag' and mw._sidebar_drag_live:
            qtbot.mouseRelease(handle, Qt.LeftButton)
        mw.chat_layout.removeWidget(card)
        card.hide()
        card.deleteLater()
        # 不让共享窗口在下一条长文换行用例里沿用本次拖动后的窄窗宽度。
        tm.set_workbench_visible(False, animate=False, persist=False)
        tm._wb_width_memory = width
        mw._workbench_width_memory = session_width
        tm.resize(original_size)
        tm.set_workbench_visible(was_open, animate=False, persist=False)
    assert min(pixel_counts) > before * 0.12, f"正文像素基线={before}，逐帧={pixel_counts}"
    assert all(visible and no_placeholder and updates for visible, no_placeholder, updates in frames), (
        f"{action}: 对话区绘制中断：{frames}"
    )
    assert abs(widths[-1] - start_width) > 20, f"{action}: 工作台布局没有变化：{widths}"
