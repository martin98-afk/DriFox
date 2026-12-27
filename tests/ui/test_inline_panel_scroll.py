"""记录真实聊天区的绘制帧，防止下方任务开合时正文与页脚错帧。"""

import pytest
from PyQt5.QtCore import QEvent, QObject, QPoint


@pytest.mark.ui
@pytest.mark.parametrize("lines", [3, 60], ids=["short", "scrollable"])
def test_todo_collapse_keeps_reply_and_footer_in_sync(ui_app, qtbot, monkeypatch, lines):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.utils.design_tokens import Animations
    from tests.ui.test_history_first_paint import _reset_to_empty_session, _seed_history
    from tests.widgets.test_inline_disclosure_card import _load_todo_panel_cls

    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: True))
    mw = ui_app["chat_window"]
    viewport = mw.chat_scroll_area.viewport()
    bar = mw.chat_scroll_area.verticalScrollBar()
    _reset_to_empty_session(mw)
    messages = [
        {"role": "user", "content": "列出任务"},
        {"role": "assistant", "content": "上方回复文字。\n\n" * lines, "model_name": "test"},
    ]
    mw._switch_to_session_by_id(_seed_history(mw, messages, f"todo-fold-{lines}"))
    qtbot.waitUntil(lambda: bool(len(mw._batch_cards) > 1 and mw._batch_cards[1]))
    card = mw._batch_cards[1][0]
    qtbot.waitUntil(lambda: bool(card.viewer and card.is_layout_height_settled()))
    viewer = card.viewer
    with monkeypatch.context() as patch:
        registry = UIPluginRegistry()
        patch.setattr(UIPluginRegistry, "get_instance", lambda: registry)
        registry.register_card_inline_panel("system-core", "todo", _load_todo_panel_cls())
        panel = card.ensure_inline_panel("todo")

    todos = [{"content": f"任务 {i}", "status": "pending"} for i in range(12)]
    panel.update_todos(todos)
    panel._set_collapsed(False)
    qtbot.waitUntil(lambda: panel.height() > 200 and card.height() == card.sizeHint().height())
    bar.setValue(bar.maximum())
    qtbot.waitUntil(lambda: mw._is_view_at_bottom() and card.is_layout_height_settled())

    def y(widget):
        return widget.mapTo(viewport, QPoint()).y()

    def geometry():
        return y(panel) - y(viewer) - viewer.height(), y(card) + card.height(), card.height() - card.sizeHint().height()

    gap, bottom, _ = geometry()
    opened = panel.height()
    frames = []

    class Watch(QObject):
        def eventFilter(self, obj, event):
            if event.type() == QEvent.Paint:
                frames.append((*geometry(), panel.height()))
            return False

    watch = Watch()
    card.installEventFilter(watch)
    try:
        panel._collapse_btn.click()
        # 主动开合应立即接管显示，不能等首屏遮罩自然消失后才绘制终态。
        assert not mw._history_first_paint_gate().cover_visible()
        qtbot.waitUntil(panel._list_wrap.isHidden)
        qtbot.waitUntil(lambda: bool(frames and frames[-1][-1] == panel.height()))
        assert any(panel.height() < h < opened for *_, h in frames)
        for frame_gap, frame_bottom, height_error, _ in frames:
            assert abs(frame_gap - gap) <= 1, frames
            assert abs(frame_bottom - bottom) <= 1, frames
            assert abs(height_error) <= 1, frames
        assert card._inline_panel_height_cache["todo"] == panel.height()
        assert bar.value() == bar.maximum()
    finally:
        card.removeEventFilter(watch)

    if lines == 60:
        assert bar.maximum() > 100
        # 上滚阅读时，开合视口下方的面板不能把正文拖回底部。
        mw._mark_user_scroll_input()
        bar.setValue(bar.maximum() - 80)
        initial = y(viewer)
        panel._collapse_btn.click()
        qtbot.waitUntil(lambda: panel.height() == opened and not panel._motion.toggling)
        assert y(viewer) == initial
        panel.update_todos([dict(todo, status="completed") for todo in todos])
        assert panel.is_collapsed() and card._inline_panel_height_cache["todo"] == panel.height()
        assert y(viewer) == initial
