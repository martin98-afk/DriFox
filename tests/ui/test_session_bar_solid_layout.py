# -*- coding: utf-8 -*-
"""标题、输入区与全高消息视口的布局契约（真实主窗）。"""

import pytest
from PyQt5.QtCore import QPoint

from tests.ui.test_history_first_paint import _reset_to_empty_session, _seed_history
from tests.ui.test_scroll_stability import _wheel

from plugins.qt_frontend.widgets.modules.title_bar_module import SessionBar


@pytest.mark.ui
def test_session_bar_overlays_full_viewport(ui_session, qtbot):
    window = ui_session
    tm = window.window()
    header = window._session_bar
    assert isinstance(header, SessionBar)
    qtbot.waitUntil(lambda: header.isVisible(), timeout=10000)

    layout = window.layout()
    scroll = window.chat_scroll_area
    top_cards = window._top_card_container
    assert header.parentWidget() is window
    # 标题行和卡片仍在布局中，消息视口延伸到它们的背后。
    assert layout.indexOf(header) == layout.indexOf(top_cards) - 1
    assert layout.indexOf(scroll) == layout.indexOf(top_cards) + 1
    assert scroll.height() == layout.contentsRect().height()
    assert scroll.width() == layout.contentsRect().width() + scroll.verticalScrollBar().width()
    viewport_rect = scroll.viewport().geometry().translated(scroll.pos())
    assert header.geometry().intersects(viewport_rect)
    assert window._bottom_input_container.geometry().intersects(viewport_rect)
    assert window.chat_layout.contentsMargins().top() == header.message_overlap > header.height()
    assert scroll.viewport().graphicsEffect().isEnabled() or window._chat_viewport._solid_fade.isVisible()

    # 会话页 chatFrame 顶边距归零：标题行要贴住面板顶部，图标中线才与右上
    # 窗口按钮同带（18~19）。标题条一行高与 sizeHint 一致，右端恒让开按钮组。
    bar = tm.titleBar
    frame = tm._chat_frame
    assert frame.layout().contentsMargins().top() == 0
    assert header.height() == header.sizeHint().height()
    if not bar._is_mac:
        assert header.title_row.layout().contentsMargins().right() > 0


@pytest.mark.ui
def test_session_bar_follows_window_resize(ui_session, qtbot):
    window = ui_session
    tm = window.window()
    header = window._session_bar
    scroll = window.chat_scroll_area
    qtbot.waitUntil(lambda: header.isVisible(), timeout=10000)

    original = tm.size()
    tm.resize(tm.width() + 160, tm.height())
    qtbot.waitUntil(
        lambda: (
            header.width() + scroll.verticalScrollBar().width() == scroll.width()
            and header.geometry().left() == scroll.geometry().left()
        ),
        timeout=5000,
    )
    assert header.geometry().top() == scroll.geometry().top()
    assert scroll.height() == window.contentsRect().marginsRemoved(window.layout().contentsMargins()).height()
    card = window._input_card
    toolbar = window._bottom_toolbar_strip
    assert card.mapTo(window, QPoint()).x() == toolbar.x()
    assert toolbar.width() == card.width()
    tm.resize(original)


@pytest.mark.ui
def test_fade_preserves_the_background_at_both_edges(ui_session, qtbot):
    """在消息层下放一条双色背景，空白处逐像素透出原色，经过的消息才淡出。"""
    from PyQt5.QtGui import QColor
    from PyQt5.QtWidgets import QFrame

    chat = ui_session
    root = chat.window()
    area = chat.chat_scroll_area
    viewport = area.viewport()
    bar = area.verticalScrollBar()
    _wheel(chat, 180)
    qtbot.waitUntil(lambda: 0 < bar.value() < bar.maximum())
    qtbot.wait(150)
    previous = chat.chat_container.autoFillBackground()
    palette = chat.chat_container.palette()
    chat.chat_container.setAutoFillBackground(False)
    chat._session_bar.refresh_theme()
    origin = viewport.mapTo(chat, QPoint(2, 0))
    wallpaper = QFrame(chat)
    wallpaper.setGeometry(origin.x(), origin.y(), 5, viewport.height())
    wallpaper.setStyleSheet("background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #fefefe, stop:1 #14162f);")
    wallpaper.stackUnder(area)
    wallpaper.show()
    marker = QFrame(viewport)
    marker.setGeometry(2, 0, 5, viewport.height())
    marker.setStyleSheet("background: #e64725;")
    heights = (6, chat._chat_viewport.top + 60, viewport.height() - 34)

    def pixels():
        # 必须抓整窗。单独抓会话控件会丢失父级绘制的面板和主题背景。
        image = root.grab().toImage()
        point = viewport.mapTo(root, QPoint(4, 0))
        scale = image.devicePixelRatio()
        return [image.pixelColor(round(point.x() * scale), round((point.y() + y) * scale)) for y in heights]

    try:
        # 沿用相同的窗口坐标取得底色基准，避免隐藏/重排消息列表。
        wallpaper.raise_()
        background = pixels()
        wallpaper.stackUnder(area)
        assert background[0].lightness() > 225 and background[-1].lightness() < 65
        assert pixels() == background
        marker.show()
        faded = pixels()
        assert faded[1] == QColor("#e64725")
        assert 0 < background[0].green() - faded[0].green() < 35
        assert 0 < faded[-1].red() - background[-1].red() < 45

        # 实底切换时移除透明遮罩，避免消息层一起淡向窗口底色。
        marker.hide()
        wallpaper.hide()
        dark = QColor("#0c0c0c")
        solid = chat.chat_container.palette()
        solid.setColor(chat.chat_container.backgroundRole(), dark)
        chat.chat_container.setPalette(solid)
        chat.chat_container.setAutoFillBackground(True)
        chat._session_bar.refresh_theme()
        assert not viewport.graphicsEffect().isEnabled()
        assert all(abs(color.lightness() - dark.lightness()) <= 1 for color in pixels())
        marker.show()
        top, middle, bottom = pixels()
        assert middle == QColor("#e64725")
        assert 0 < top.red() - dark.red() < 35
        assert 0 < bottom.red() - dark.red() < 45
    finally:
        for widget in (marker, wallpaper):
            widget.hide()
            widget.deleteLater()
        chat.chat_container.setPalette(palette)
        chat.chat_container.setAutoFillBackground(previous)
        chat._session_bar.refresh_theme()


@pytest.mark.ui
def test_overlay_tracks_drafts_and_history(ui_app, qtbot, ui_capture):
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(chat)
    area = chat.chat_scroll_area
    bar = area.verticalScrollBar()
    editor = chat.input_area
    composer = chat._bottom_input_container
    view = chat._chat_viewport
    button = chat._scroll_to_bottom_button
    messages = [
        {"role": role, "content": text}
        for role, text in (
            ("user", "对话区能不能看起来更轻一些？保留现在的项目和分支入口。"),
            ("assistant", "可以。让消息列表铺满会话区，标题和输入框固定在上下两端。滚动时，文字会在边缘逐渐淡出。"),
            ("user", "输入框展开的时候，最后一行会被挡住吗？"),
            (
                "assistant",
                "输入框的高度会计入末尾留白。无论写一行还是写一段，最新回复的末尾都会留在输入框上方。"
                "\n\n### 输入时的两种情况\n\n"
                "- **正在看最新回复**，最后一行跟着输入框向上移动。\n"
                "- **正在翻历史记录**，已经读到的那句话保持原位。\n\n"
                "如果你正在回看一段代码，可以边看边写草稿。写完后，点右下角的箭头就能回到最新回复。",
            ),
            ("user", "搜索和历史问题跳转也能一起保留吗？"),
            (
                "assistant",
                "可以。点击左边的提问刻度，目标问题会停在标题下方。搜索时还会给搜索栏留出空间。"
                "\n\n### 阅读与定位\n\n"
                "1. 滚动消息，观察标题下方的文字。\n"
                "2. 展开输入框，检查当前段落的位置。\n"
                "3. 回到最新回复，确认可以看到最后一行和复制按钮。",
            ),
            ("user", "长会话里，补全卡片出现时会怎么样？"),
            (
                "assistant",
                "补全卡片仍紧贴输入框。展开时，消息末尾的留白会跟着增加。\n\n关闭补全后，原来的阅读空间会自动恢复。",
            ),
        )
    ]
    try:
        sid = _seed_history(chat, messages, "调整对话区布局")
        chat._switch_to_session_by_id(sid)
        qtbot.waitUntil(lambda: chat._displayed_session_id == sid and not chat._loading_session, timeout=10000)
        qtbot.waitUntil(lambda: bar.value() == bar.maximum() > 200 and not chat._history_first_paint_gate().is_waiting)
        qtbot.wait(350)
        viewport = area.viewport()
        original = viewport.geometry()
        last = chat.chat_layout.message_widgets()[-1]

        def gap():
            return chat._input_card.mapTo(chat, QPoint()).y() - last.mapTo(chat, QPoint(0, last.height())).y()

        assert 18 <= gap() <= 32
        assert bar.pageStep() == viewport.height() - view.top - view.bottom
        assert bar.mapTo(chat, QPoint(0, bar.height())).y() >= viewport.height()
        assert bar.mapTo(chat, QPoint()).x() > composer.geometry().right()
        initial = composer.height()
        editor.setPlainText("先保留原来的标题菜单和工具栏。\n" * 5)
        qtbot.waitUntil(lambda: composer.height() > initial + 50 and bar.value() == bar.maximum())
        assert 18 <= gap() <= 32 and viewport.geometry() == original
        assert bar.pageStep() == viewport.height() - view.top - view.bottom
        editor.clear()
        qtbot.waitUntil(lambda: composer.height() == initial and bar.value() == bar.maximum())
        assert 18 <= gap() <= 32
        ui_capture(chat, "session-bottom", delay=60)

        _wheel(chat, 318)
        qtbot.waitUntil(lambda: button.isVisible() and 0 < bar.value() < bar.maximum())
        assert button.geometry().bottom() < composer.y()
        qtbot.wait(150)

        # 上沿的半张估高卡可能被实卡替换并缩短。跟踪阅读区内完整显示的第一条
        # 提问，用同一个气泡在视口里的实际坐标检查补偿，避免把估高差算成位移。
        def visible_question():
            for widget in chat.chat_layout.message_widgets():
                if getattr(widget, "role", None) == "user" and widget.isVisible():
                    y = widget.mapTo(viewport, QPoint()).y()
                    if view.top <= y and y + widget.height() <= viewport.height() - view.bottom:
                        return widget
            return None

        qtbot.waitUntil(lambda: visible_question() is not None)
        question = visible_question()
        position = question.mapTo(viewport, QPoint()).y()
        ui_capture(chat, "session-reading", delay=1)
        editor.setPlainText("再补上一行草稿。\n" * 5)
        qtbot.waitUntil(lambda: composer.height() > initial + 50)
        qtbot.wait(100)
        assert viewport.geometry() == original
        assert question.isVisible() and question.mapTo(viewport, QPoint()).y() == position
        assert button.geometry().bottom() < composer.y()
        assert viewport.graphicsEffect().isEnabled() or view._solid_fade.isVisible()
        ui_capture(chat, "session-draft", delay=1)

        editor.clear()
        chat._jump_to_history_question(1)
        qtbot.waitUntil(lambda: chat._jump_reading_card is not None and chat._jump_target_card is None)
        target = chat._jump_reading_card
        assert target.mapTo(viewport, QPoint()).y() == chat._session_bar.message_overlap
        button.click()
        qtbot.waitUntil(lambda: bar.value() == bar.maximum() and button.isHidden())
        assert 18 <= gap() <= 32
    finally:
        editor.clear()
        _reset_to_empty_session(chat)


@pytest.mark.ui
@pytest.mark.parametrize("long_reply", (False, True), ids=("fits", "overflows"))
def test_wheel_over_long_question_reaches_reply_footer(ui_app, qtbot, ui_capture, long_reply, monkeypatch):
    """窄窗里长提问独立滚动，向下滚到尽头后，短回复和跨屏回复都能露出最后一行。"""
    from PyQt5.QtCore import Qt
    from PyQt5.QtGui import QWheelEvent
    from PyQt5.QtWidgets import QApplication

    from plugins.qt_frontend.utils.motion import Animations

    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: True))
    chat = ui_app["chat_window"]
    win = chat.window()
    original = win.size()
    area = chat.chat_scroll_area
    outer = area.verticalScrollBar()
    composer = chat._bottom_input_container
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(chat)
    question = (
        "请根据下面的场景整理一份简短的设计说明。\n\n" + "石材墙、木构架和红陶坡屋顶，悬挑的木梯和往来的飞艇。\n\n" * 24
    )
    reply = (
        "### 场景设计\n\n沿着木栈桥走到主站，透过窗户能看到往来的飞艇。\n\n" * 6 if long_reply else ""
    ) + "最后一行回复应当完整显示。"

    def wheel(target, delta, pos=None, *, notch=False):
        pos = pos or target.rect().center()
        pixels, angle = (QPoint(), QPoint(0, delta)) if notch else (QPoint(0, delta), QPoint())
        event = QWheelEvent(
            pos,
            target.mapToGlobal(pos),
            pixels,
            angle,
            Qt.NoButton,
            Qt.NoModifier,
            Qt.NoScrollPhase if notch else Qt.ScrollUpdate if delta else Qt.ScrollEnd,
            False,
        )
        QApplication.sendEvent(target, event)

    def verify_end():
        assert outer.value() == outer.maximum()
        y = last.mapTo(chat, QPoint(0, last.height())).y()
        assert 18 <= chat._input_card.mapTo(chat, QPoint()).y() - y <= 32
        assert last._footer_bar.mapTo(chat, QPoint()).y() < composer.y()

    try:
        win.resize(win.width() + 540 - chat.width(), 814)
        qtbot.wait(150)
        messages = [{"role": "user", "content": question}, {"role": "assistant", "content": reply}]
        sid = _seed_history(chat, messages, "长提问与回复" if long_reply else "长提问与短回复")
        chat._switch_to_session_by_id(sid)
        qtbot.waitUntil(
            lambda: (
                chat._displayed_session_id == sid
                and not chat._loading_session
                and not chat._history_first_paint_gate().is_waiting
            ),
            timeout=10000,
        )
        first, last = chat.chat_layout.message_widgets()
        qtbot.waitUntil(lambda: last.is_layout_height_settled() and outer.value() == outer.maximum())
        edit = first.viewer.text_edit
        inner = edit.verticalScrollBar()
        assert inner.maximum() > 0
        assert (outer.maximum() > 0) == long_reply
        _wheel(chat, outer.maximum() + 1)
        qtbot.wait(80)
        wheel(edit.viewport(), -inner.maximum())
        assert inner.value() == inner.maximum() and outer.value() == 0
        if long_reply:
            wheel(edit.viewport(), -5000)
        verify_end()

        # 底部再下拉时只有消息移动，检查手势中的中间帧和松手后的准确落点。
        end = outer.maximum()
        y = last.mapTo(chat, QPoint()).y()
        fixed = chat._session_bar.geometry(), chat._input_card.mapTo(chat, QPoint())
        wheel(edit.viewport(), -80)
        lifted = last.mapTo(chat, QPoint()).y()
        assert 0 < y - lifted < 80
        assert outer.value() == outer.maximum() == end
        assert fixed == (chat._session_bar.geometry(), chat._input_card.mapTo(chat, QPoint()))
        wheel(edit.viewport(), 0)
        qtbot.waitUntil(lambda: lifted < last.mapTo(chat, QPoint()).y() < y)
        qtbot.waitUntil(lambda: last.mapTo(chat, QPoint()).y() == y)
        assert chat._is_view_at_bottom() and chat._should_follow_bottom()
        verify_end()
        if long_reply:
            assert outer._opacity > 0
            assert win.childAt(outer.mapTo(win, QPoint(4, outer.height() - 4))) is outer
            # 传统滚轮按格滚动，向上和向下都要能从气泡接续到外层。
            inner.setValue(0)
            wheel(edit.viewport(), 120, notch=True)
            qtbot.waitUntil(lambda: outer.value() < outer.maximum())
            _wheel(chat, outer.maximum())
            inner.setValue(inner.maximum())
            wheel(edit.viewport(), -120, notch=True)
            qtbot.waitUntil(lambda: outer.value() > 0)
            _wheel(chat, outer.maximum())
            assert outer.value() == 0
            wheel(composer, -5000, QPoint(4, 20))
            qtbot.waitUntil(lambda: outer._opacity == 0)
            verify_end()
        ui_capture(win, "reply-end-long" if long_reply else "reply-end-short", delay=10)
    finally:
        _reset_to_empty_session(chat)
        win.resize(original)
