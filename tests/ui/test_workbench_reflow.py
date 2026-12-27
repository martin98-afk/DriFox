"""收起工作台导致长回复重新换行时，检查整个聊天视口的合成帧。"""

import pytest
from PyQt5.QtCore import QPoint, QRect
from PyQt5.QtGui import QImage

from plugins.qt_frontend.utils.design_tokens import Animations
from tests.ui.test_history_first_paint import _reset_to_empty_session


@pytest.mark.ui
@pytest.mark.parametrize(
    ("repetitions", "mode"), [(64, "history"), (200, "history"), (200, "streaming"), (200, "delayed")]
)
def test_close_workbench_keeps_wrapped_reply_visible(ui_app, qtbot, monkeypatch, repetitions, mode):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    window, chat = ui_app["tm"], ui_app["chat_window"]
    area = chat.chat_scroll_area
    viewport, bar = area.viewport(), area.verticalScrollBar()
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    original_size = window.size()
    was_open = window.is_workbench_visible()
    # 共享窗口可能沿用上一例的折叠侧栏。固定初始栏宽，确保短样本也超过两屏。
    was_collapsed = window._tab_panel._collapsed
    window.resize(1400, 760)
    if was_collapsed:
        window._tab_panel.set_collapsed(False)
        window._on_sidebar_toggled(False, animate=False, auto=True)
    qtbot.waitUntil(lambda: not chat._resize_complete_timer.isActive())
    _reset_to_empty_session(chat)
    # 短卡不会暴露旧高度指向空白的问题。分别覆盖整张图和需要移动绘制带的长文。
    body = "这里是回答的内容，验证折叠时列表是否正常显示。" * repetitions
    text = f"<span style='color:#f00883'>{body}</span>"

    def body_pixels(rect=None):
        # 只读离屏窗口已合成的像素，避免 QWidget.grab 额外触发一次布局或绘制。
        pos = viewport.mapTo(window, QPoint())
        if rect is None:
            frame = window.screen().grabWindow(window.winId(), pos.x(), pos.y(), viewport.width(), viewport.height())
        else:
            frame = viewport.grab(rect)
        image = frame.toImage().convertToFormat(QImage.Format_RGB32)
        assert not image.isNull()
        return image.constBits().asstring(image.byteCount()).count(b"\x83\x08\xf0\xff")

    try:
        if mode == "streaming":
            window.set_workbench_visible(True, animate=False)
            card = chat._append_assistant_message()
            card.start_streaming_anim()
            card.append_text(text)
        else:
            messages = chat.session_manager.get_current_session().messages
            messages.append({"role": "user", "content": "请说明这段程序的实现。"})
            messages.append({"role": "assistant", "content": text})
            chat._display_current_session()
            qtbot.waitUntil(lambda: chat.chat_layout.count() == 2 and bar.maximum() > 0, timeout=10000)
            window.set_workbench_visible(True, animate=False)
            card = chat.chat_layout.itemAt(1).widget()
        qtbot.waitUntil(
            lambda: (
                bar.maximum() > viewport.height()
                and not chat._resize_complete_timer.isActive()
                and card.is_layout_height_settled()
                and not card.viewer._resize_locked
            ),
            timeout=10000,
        )
        bar.setValue(bar.maximum())
        qtbot.waitUntil(lambda: card.viewer._band_pending is None and body_pixels() > 100)
        width, height = card.viewer.width(), card.viewer.height()
        counts = [body_pixels()]
        if mode == "delayed":
            # 暂存已通过宽度校验的回报，让画面先于高度到达，跨过 resize 解锁点。
            reports = []
            report_height = card.viewer._on_height_reported
            monkeypatch.setattr(card.viewer, "_on_height_reported", reports.append)
        window.set_workbench_visible(False, animate=True)

        if mode == "delayed":

            def unlocked():
                counts.append(body_pixels())
                return bool(reports) and card.viewer.width() > width and not card.viewer._resize_locked

            qtbot.waitUntil(unlocked)
            monkeypatch.setattr(card.viewer, "_on_height_reported", report_height)
            report_height(reports[-1])

        def settled():
            counts.append(body_pixels())
            view = card.viewer
            return (
                view.width() > width
                and view.height() < height
                and abs(view.height() - view.__dict__.get("_last_reported_target", 0)) <= 2
                and not view._resize_locked
                and view._band_pending is None
                and view._reflow_frame is None
                and view._image.width() == round(view.width() * view.devicePixelRatioF())
            )

        qtbot.waitUntil(settled, timeout=5000)
        assert min(counts) > counts[0] * 0.1, (counts[0], min(counts), counts[-1])
        # 高分屏离屏后备缓冲区的可采样范围可能受限，单独检查变宽后新增的正文区域。
        right = QRect(width + 40, 0, viewport.width() - width - 40, viewport.height())
        assert body_pixels(right) > 20, "新宽度的正文应已实际绘出"
        assert bar.maximum() - bar.value() <= 2
    finally:
        _reset_to_empty_session(chat)
        window.set_workbench_visible(was_open, animate=False)
        if window._tab_panel._collapsed != was_collapsed:
            window._tab_panel.set_collapsed(was_collapsed)
            window._on_sidebar_toggled(was_collapsed, animate=False, auto=True)
        window.resize(original_size)
