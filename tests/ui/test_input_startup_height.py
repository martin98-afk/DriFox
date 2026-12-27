"""欢迎页首次采用用户字号时，输入首字不能改变输入框高度。"""

import pytest


@pytest.mark.ui
def test_input_startup_height(ui_app, qtbot, monkeypatch):
    from plugins.qt_frontend.widgets import bottom_input_area

    window = ui_app["chat_window"]
    editor = window.input_area
    qtbot.waitUntil(lambda: not window._initialization_in_progress and editor.isVisible(), timeout=30000)
    assert editor.document().isEmpty()

    # 模拟启动后才应用较大字号，不修改用户的字体配置。
    try:
        with monkeypatch.context() as patch:
            patch.setattr(bottom_input_area, "font_size_css", lambda size: f"font-size: {size + 8}px;")
            editor.refresh_style()
            qtbot.waitUntil(lambda: editor.font().pixelSize() == 23 and editor.verticalScrollBar().maximum() == 0)
            qtbot.waitUntil(lambda: window._input_card.height() == window._input_card.sizeHint().height())

            def heights():
                return editor.height(), window._input_card.height()

            initial = heights()
            assert editor.viewport().height() >= editor.document().size().height()
            editor.setFocus()
            editor.insertPlainText("字")
            assert heights() == initial
            editor.clear()
            assert heights() == initial
    finally:
        editor.clear()
        editor.refresh_style()


@pytest.mark.ui
@pytest.mark.parametrize("size", [22, 23])
def test_first_show_during_window_restore(qtbot, monkeypatch, size):
    """启动定位窗口时，拖动节流不能使空输入框一直停在默认高度。"""
    from plugins.qt_frontend.utils import window_drag_state
    from plugins.qt_frontend.widgets import bottom_input_area

    monkeypatch.setattr(window_drag_state, "any_window_dragging", True)
    monkeypatch.setattr(bottom_input_area, "get_font_family_css", lambda: "font-family: '楷体';")
    monkeypatch.setattr(bottom_input_area, "font_size_css", lambda base: f"font-size: {size}px;")
    editor = bottom_input_area.SendableTextEdit()
    qtbot.addWidget(editor)
    editor.resize(680, 44)
    editor.show()
    qtbot.waitUntil(lambda: not editor._initializing)
    initial = editor.height()
    assert editor.verticalScrollBar().maximum() == 0
    assert editor.viewport().height() >= editor.document().size().height()

    monkeypatch.setattr(window_drag_state, "any_window_dragging", False)
    editor.insertPlainText("字")
    assert editor.height() == initial
    editor.clear()
    assert editor.height() == initial


@pytest.mark.ui
def test_input_scrollbar_and_wheel_after_style_refresh(ui_app, qtbot):
    """真实输入卡片刷新样式后，溢出时滚动条应有可见宽度，滚轮与触控板都能移动正文。"""
    from PyQt5.QtCore import QPoint, QPointF, Qt
    from PyQt5.QtGui import QWheelEvent
    from PyQt5.QtWidgets import QApplication

    window = ui_app["chat_window"]
    editor = window.input_area
    qtbot.waitUntil(lambda: not window._initialization_in_progress and editor.isVisible(), timeout=30000)
    bar = editor.verticalScrollBar()
    viewport = editor.viewport()

    def scroll(pixels, angle):
        pos = viewport.rect().center()
        event = QWheelEvent(
            QPointF(pos),
            QPointF(viewport.mapToGlobal(pos)),
            QPoint(0, pixels),
            QPoint(0, angle),
            Qt.NoButton,
            Qt.NoModifier,
            Qt.NoScrollPhase,
            False,
        )
        QApplication.sendEvent(viewport, event)
        assert event.isAccepted()

    try:
        editor.setPlainText("\n".join(f"第 {i} 行" for i in range(60)))
        editor.refresh_style()
        qtbot.waitUntil(lambda: bar.isVisible() and bar.maximum() > 0)
        assert not bar.visibleRegion().isEmpty()
        bar.setValue(0)
        scroll(0, -120)
        assert bar.value() > 0
        start = bar.value()
        scroll(12, 0)
        assert bar.value() == max(0, start - 12)
    finally:
        editor.clear()
    qtbot.waitUntil(lambda: not bar.isVisible() and bar.maximum() == 0)

@pytest.mark.ui
def test_compact_input_tips_restore_on_resize(qtbot, ui_capture):
    from plugins.qt_frontend.widgets.bottom_input_area import PLACEHOLDER_TIPS, SendableTextEdit

    editor = SendableTextEdit()
    qtbot.addWidget(editor)
    editor.resize(680, 44)
    editor.show()
    qtbot.waitUntil(lambda: not editor._initializing)
    full = editor.placeholderText()
    editor.resize(180, editor.height())

    def fits():
        width = editor.viewport().width() - 2 * editor.document().documentMargin()
        return editor.fontMetrics().horizontalAdvance(editor.placeholderText()) <= width

    assert editor.placeholderText() != full
    assert fits()
    ui_capture(editor, "compact-input")
    editor.resize(680, editor.height())
    assert editor.placeholderText() == full
    editor.resize(180, editor.height())
    for tip in PLACEHOLDER_TIPS:
        editor._input_tip = tip
        editor._fit_input_tip()
        assert fits()
    recipient = "正在整理会议记录的项目助手"
    editor.set_team_recipient(recipient)
    assert editor.placeholderText().startswith("发给")
    assert fits()
    editor.resize(680, editor.height())
    assert recipient in editor.placeholderText()
    assert editor.document().isEmpty()
