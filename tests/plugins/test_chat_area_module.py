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

    host = QWidget()
    root_layout = QVBoxLayout(host)
    root_layout.setContentsMargins(0, 0, 0, 0)
    root_layout.setSpacing(0)
    host._top_card_container = QWidget(host)
    host._top_card_container.setFixedHeight(0)
    host._bottom_card_container = QWidget(host)
    host._bottom_card_container.setFixedHeight(0)

    TitleBarModule().build(host)
    ChatAreaModule().build(host)
    for _ in range(12):
        message = QWidget(host.chat_container)
        message.setFixedHeight(80)
        host.chat_layout.addWidget(message)

    host.resize(640, 520)
    host.show()
    qapp.processEvents()

    area = host.chat_scroll_area
    header = host._session_bar
    assert isinstance(header, SessionBar)
    assert header.parentWidget() is area
    assert root_layout.indexOf(header) == -1
    assert area.height() == host.height()
    assert header.geometry().top() == area.rect().top()
    assert host.chat_layout.contentsMargins().top() == 6 + header.message_overlap

    scrollbar = area.verticalScrollBar()
    assert scrollbar.maximum() > 0
    scrollbar.setValue(min(100, scrollbar.maximum()))
    qapp.processEvents()
    assert header.geometry().top() == area.rect().top()

    viewport_size = area.viewport().size()
    header.hide()
    qapp.processEvents()
    assert host.chat_layout.contentsMargins().top() == 6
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

    host.close()
    host.deleteLater()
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
            frame = header.surface.grab().toImage()
            x, y = frame.width() // 2, frame.height() // 2
            middle = frame.pixelColor(x, y)
            # 半透明像素预乘和逆变换允许 1 级舍入误差。
            assert all(abs(a - b) <= 1 for a, b in zip(middle.getRgb()[:3], expected))
            assert all(frame.pixelColor(col, y) == middle for col in (0, x // 2, frame.width() - 1))
            rows = [round((frame.height() - 1) * fraction) for fraction in (0, 0.125, 0.25, 0.375, 0.5)]
            alphas = [frame.pixelColor(x, row).alpha() for row in rows]
            assert alphas[0] < 15 and 175 < alphas[-1] < 205
            assert all(b - a > 5 for a, b in zip(alphas, alphas[1:]))
            for row, alpha in zip(rows, alphas):
                assert abs(alpha - frame.pixelColor(x, frame.height() - 1 - row).alpha()) <= 2
    finally:
        monkeypatch.undo()
        Colors.refresh()
        area.close()
