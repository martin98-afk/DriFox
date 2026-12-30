# -*- coding: utf-8 -*-
"""ChatAreaModule：对话区模块——属性契约 + compose 端到端"""

import pytest

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry


def test_chat_area_module_contract():
    from plugins.qt_frontend.widgets.modules.chat_area_module import ChatAreaModule

    assert ChatAreaModule.module_id == "chat_area"


def test_compose_builds_chat_area(fresh_registry, qapp):
    from PyQt5.QtWidgets import QVBoxLayout, QWidget
    from plugins.qt_frontend.widgets.modules.chat_area_module import ChatAreaModule
    from plugins.qt_frontend.widgets.ui_composition import compose

    fresh_registry.register_ui_module("chat_area", ChatAreaModule, plugin_name="system")

    class _Host(QWidget):
        pass

    host = _Host()

    def _ensure_layout(h):
        if h.layout() is None:
            QVBoxLayout(h)

    # 预置 _top/_bottom_card_container（主程序 setup_ui 头部在 2849-2850 创建）
    host._top_card_container = QWidget(host)
    host._bottom_card_container = QWidget(host)

    report = compose(host, ["chat_area"], root_layout_factory=_ensure_layout)

    assert report["chat_area"] == "system"
    for attr in ("_top_card_container", "_bottom_card_container", "chat_scroll_area", "chat_container", "chat_layout"):
        assert hasattr(host, attr), f"missing host attribute: {attr}"
    assert host.layout() is not None


def test_session_bar_mounts_above_viewport_and_forwards_wheel(qapp, qtbot):
    from PyQt5.QtCore import QPoint, QPointF, Qt
    from PyQt5.QtGui import QWheelEvent
    from PyQt5.QtWidgets import QVBoxLayout, QWidget

    from plugins.qt_frontend.widgets.modules.chat_area_module import ChatAreaModule
    from plugins.qt_frontend.widgets.modules.title_bar_module import SessionBar, TitleBarModule
    from plugins.qt_frontend.widgets.tab_manager_window import _ThemedPanel

    frame = _ThemedPanel(radius=8)
    frame.setObjectName("chatFrame")
    frame.setStyleSheet("#chatFrame { margin: 4px 4px 4px 0; }")
    frame_layout = QVBoxLayout(frame)
    frame_layout.setContentsMargins(8, 10, 12, 6)
    pane = QWidget()
    frame_layout.addWidget(pane)
    pane.setObjectName("chatWrapper")
    outer = QVBoxLayout(pane)
    outer.setContentsMargins(40, 0, 40, 0)
    host = QWidget()
    outer.addWidget(host)
    root_layout = QVBoxLayout(host)
    root_layout.setContentsMargins(0, 0, 0, 0)
    root_layout.setSpacing(0)
    host._top_card_container = QWidget(host)
    host._top_card_container.setFixedHeight(0)
    host._bottom_card_container = QWidget(host)
    host._bottom_card_container.setFixedHeight(0)

    TitleBarModule().build(host)
    ChatAreaModule().build(host)
    header = host._session_bar
    area = host.chat_scroll_area

    for _ in range(12):
        message = QWidget(host.chat_container)
        message.setFixedHeight(80)
        host.chat_layout.addWidget(message)

    frame.resize(640, 520)
    frame.show()
    qapp.processEvents()

    assert isinstance(header, SessionBar)
    assert header.parentWidget() is host
    # 标题行钉在最顶，卡片容器与滚动区都在它下方
    assert root_layout.indexOf(header) == 0
    assert root_layout.indexOf(host._top_card_container) == root_layout.indexOf(header) + 1
    assert root_layout.indexOf(area) == root_layout.indexOf(host._top_card_container) + 1
    assert header.geometry().bottom() <= host._top_card_container.geometry().top()
    assert header.geometry().bottom() < area.geometry().top()
    assert not header.geometry().intersects(area.viewport().geometry().translated(area.pos()))
    # 顶部 2px 视口留白已并入 chat_layout（6+2），首条消息位置不变。
    assert host.chat_layout.contentsMargins().top() == 8
    assert area.viewportMargins().top() == 0
    assert header.message_overlap == 0

    def assert_stack_order():
        assert root_layout.indexOf(header) == 0
        assert root_layout.indexOf(host._top_card_container) == 1
        assert root_layout.indexOf(area) == 2
        assert header.geometry().bottom() < area.geometry().top()

    frame.resize(800, 560)
    qapp.processEvents()
    assert_stack_order()

    host._top_card_container.setFixedHeight(56)
    qapp.processEvents()
    assert_stack_order()
    # 卡片展开后出现在标题行下方，不把标题行顶上去
    assert header.geometry().top() < host._top_card_container.geometry().top()
    assert host._top_card_container.geometry().bottom() <= area.geometry().top()
    host._top_card_container.setFixedHeight(0)
    qapp.processEvents()
    assert_stack_order()

    scrollbar = area.verticalScrollBar()
    assert scrollbar.maximum() > 0
    scrollbar.setValue(0)

    event = QWheelEvent(
        QPointF(8, 8),
        QPointF(header.mapToGlobal(QPoint(8, 8))),
        QPoint(0, 0),
        QPoint(0, -120),
        Qt.NoButton,
        Qt.NoModifier,
        Qt.ScrollUpdate,
        False,
    )
    qapp.sendEvent(header, event)
    qtbot.waitUntil(lambda: scrollbar.value() > 0, timeout=500)

    header.set_welcome_mode(True)
    qapp.processEvents()
    assert header.isVisible() and header.height() == header.WELCOME_BAND
    assert not header.title_row.isVisible()
    assert area.geometry().top() == header.geometry().bottom() + 1
    header.set_welcome_mode(False)
    qapp.processEvents()
    assert_stack_order()

    frame.close()
    frame.deleteLater()
    qapp.processEvents()


def test_session_bar_tracks_message_container_surface(qapp, monkeypatch):
    from PyQt5.QtCore import QRect
    from PyQt5.QtGui import QColor, QPalette
    from PyQt5.QtWidgets import QScrollArea, QVBoxLayout, QWidget

    from plugins.qt_frontend.widgets.modules import title_bar_module
    from plugins.qt_frontend.widgets.modules.title_bar_module import SessionBar

    area = QScrollArea()
    area.resize(500, 240)
    content = QWidget()
    messages = QVBoxLayout(content)
    area.setWidget(content)
    header = SessionBar(area)
    header.setFixedHeight(32)
    header.mount_on(area, messages)
    header.show()
    area.show()

    class _Painter:
        def __init__(self):
            self.fills = []
            self.ended = False

        def fillRect(self, rect, color):
            self.fills.append((QRect(rect), QColor(color)))

        def end(self):
            self.ended = True

    try:
        qapp.processEvents()
        # 容器是实底（纯色主题快路径）：标题条刷同色，与消息区无缝。
        color = QColor("#ececec")
        palette = content.palette()
        palette.setColor(content.backgroundRole(), color)
        content.setPalette(palette)
        content.setAutoFillBackground(True)
        header.refresh_theme()
        assert header._base_color is not None and header._base_color.name() == color.name()

        rec = _Painter()
        monkeypatch.setattr(title_bar_module, "QPainter", lambda *args, **kwargs: rec)
        header.paintEvent(None)
        assert rec.ended and len(rec.fills) == 1
        rect, fill = rec.fills[0]
        assert rect.contains(header.rect())
        assert fill.name() == color.name() and fill.alpha() == 255

        # 容器透明（壁纸/场景主题）：标题条也不铺底，避免盖住背景。
        content.setAutoFillBackground(False)
        header.refresh_theme()
        assert header._base_color is None
        rec = _Painter()
        monkeypatch.setattr(title_bar_module, "QPainter", lambda *args, **kwargs: rec)
        header.paintEvent(None)
        assert rec.fills == []
    finally:
        monkeypatch.undo()
        area.close()
