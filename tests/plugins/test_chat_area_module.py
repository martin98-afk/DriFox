# -*- coding: utf-8 -*-
"""ChatAreaModule：对话区模块——属性契约 + compose 端到端"""

import pytest

from app.plugins.registries.ui_plugin_registry import UIPluginRegistry


def test_chat_area_module_contract():
    from app.widgets.modules.chat_area_module import ChatAreaModule

    assert ChatAreaModule.module_id == "chat_area"


def test_compose_builds_chat_area(fresh_registry, qapp):
    from PyQt5.QtWidgets import QVBoxLayout, QWidget
    from app.widgets.modules.chat_area_module import ChatAreaModule
    from app.widgets.ui_composition import compose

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


def test_session_bar_overlays_chat_viewport_and_forwards_wheel(qapp):
    from PyQt5.QtCore import QPoint, QPointF, Qt
    from PyQt5.QtGui import QWheelEvent
    from PyQt5.QtWidgets import QVBoxLayout, QWidget

    from app.widgets.modules.chat_area_module import ChatAreaModule
    from app.widgets.modules.title_bar_module import SessionBar, TitleBarModule
    from app.widgets.tab_manager_window import _ThemedPanel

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
    # 首次显示前就切到欢迎页，也要释放标题栏已经预留的高度。
    header = host._session_bar
    area = host.chat_scroll_area
    header.set_welcome_mode(True)
    assert host.chat_layout.contentsMargins().top() == area.viewportMargins().top() == 0
    header.set_welcome_mode(False)
    assert area.viewportMargins().top() == 2

    for _ in range(12):
        message = QWidget(host.chat_container)
        message.setFixedHeight(80)
        host.chat_layout.addWidget(message)

    frame.resize(640, 520)
    frame.show()
    qapp.processEvents()

    assert isinstance(header, SessionBar)
    assert header.parentWidget() is area
    assert root_layout.indexOf(header) == -1
    assert area.height() == host.height()
    assert header.y() < 0
    assert host.chat_layout.contentsMargins().top() == 6 + header.message_overlap

    scrollbar = area.verticalScrollBar()

    def check_panel_fill():
        panel, row = header._backdrop.geometry(), header.surface.geometry()
        assert row.top() - panel.top() == row.left() - panel.left() == panel.right() - row.right()
        assert header.message_overlap == row.bottom() + 1 - area.viewport().mapToGlobal(QPoint()).y()
        assert header._backdrop.pos() == frame.mapToGlobal(QPoint(1, 1))
        assert header._backdrop.width() == frame.width() - 2
        button = host._share_btn
        assert row.right() - button.mapToGlobal(button.rect().topRight()).x() == 4
        if scrollbar.isVisible():
            assert scrollbar.mapToGlobal(QPoint()).y() > panel.bottom()
            track = QPoint(scrollbar.mapToGlobal(scrollbar.rect().center()).x(), row.center().y())
            mask = header._backdrop.mask()
            assert mask.isEmpty() or mask.contains(header._backdrop.mapFromGlobal(track))
        assert header._backdrop.geometry().bottom() == header.surface.geometry().bottom() + 12

    check_panel_fill()
    frame.resize(800, 560)
    qapp.processEvents()
    check_panel_fill()
    image = header._backdrop.grab().toImage()
    assert image.pixelColor(0, 0).alpha() == image.pixelColor(image.width() - 1, 0).alpha() == 0
    assert image.pixelColor(image.width() // 2, 0).alpha() >= 225
    host._top_card_container.setFixedHeight(56)
    qapp.processEvents()
    assert header._backdrop.y() == header.surface.y()
    host._top_card_container.setFixedHeight(0)
    qapp.processEvents()
    check_panel_fill()
    assert header._backdrop.windowFlags() & Qt.WindowTransparentForInput
    assert scrollbar.maximum() > 0
    scrollbar.setValue(min(100, scrollbar.maximum()))
    qapp.processEvents()
    assert header.y() < 0

    viewport_size = area.viewport().size()
    header.hide()
    qapp.processEvents()
    assert host.chat_layout.contentsMargins().top() == 6
    assert scrollbar.y() == 0
    assert area.viewport().size() == viewport_size

    header.show()
    qapp.processEvents()
    assert host.chat_layout.contentsMargins().top() == 6 + header.message_overlap
    assert area.viewport().size() == viewport_size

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
    qapp.sendEvent(header.surface, event)
    assert scrollbar.value() > 0

    frame.close()
    frame.deleteLater()
    qapp.processEvents()


def test_session_bar_surface_fades_in_both_themes(qapp, monkeypatch):
    from PyQt5.QtWidgets import QScrollArea, QVBoxLayout, QWidget

    from app.utils.design_tokens import Colors
    from app.utils.theme_manager import theme_manager
    from app.widgets.modules.title_bar_module import SessionBar

    area = QScrollArea()
    area.resize(500, 240)
    content = QWidget()
    messages = QVBoxLayout(content)
    area.setWidget(content)
    header = SessionBar(area)
    header.setFixedHeight(32)
    header.overlay_on(area, messages)
    header.show()
    area.show()
    try:
        qapp.processEvents()
        from app.utils import design_tokens

        for light, base, accent, expected in (
            (True, "#d4e8da", "#059669", (191, 224, 206)),
            (False, "#0d1a08", "#35f78a", (17, 49, 21)),
        ):
            palette = {"content_bg": base, "accent": accent}
            monkeypatch.setattr(design_tokens, "current_theme", lambda palette=palette: palette)
            monkeypatch.setattr(theme_manager, "is_light_theme", lambda light=light: light)
            header.refresh_theme()
            frame = header._backdrop.grab().toImage()
            x, y = frame.width() // 2, frame.height() // 2
            middle = frame.pixelColor(x, y)
            # 半透明像素预乘和逆变换允许 1 级舍入误差。
            assert all(abs(a - b) <= 1 for a, b in zip(frame.pixelColor(x, 0).getRgb()[:3], expected))
            for col in (0, x // 2, frame.width() - 1):
                assert frame.pixelColor(col, y) == middle
            rows = [round((frame.height() - 1) * fraction) for fraction in (0, 0.25, 0.5, 0.75, 1)]
            alphas = [frame.pixelColor(x, row).alpha() for row in rows]
            assert alphas[0] >= 225 and alphas[2] >= 180 and alphas[-1] <= 2
            assert all(a >= b for a, b in zip(alphas, alphas[1:]))
            tail_start = round(header.height() * frame.devicePixelRatio())
            assert middle.alpha() > frame.pixelColor(x, tail_start).alpha() > alphas[-1]
    finally:
        monkeypatch.undo()
        Colors.refresh()
        area.close()
