# -*- coding: utf-8 -*-
"""会话标题条的几何与命中契约（布局内实心控件）。

背景（2026-12-03）：标题条从两层独立顶层窗（渐变 backdrop + 透明 surface）
改成对话页布局里的普通控件。旧版在 Windows 上按逐像素 alpha 做 hit-test，
surface 必须铺 alpha=1 的底才能让按钮命中；新版不存在逐像素穿透，但必须锁住：

1. 它占据滚动区上方一行，不与消息视口重叠（标题不再盖住内容）；
2. 会话下拉（标题文字 + 箭头）完整落在标题条内，且可点击；
3. 背景铺满整条且不透明（实心，不是旧版的 1/255 占位底）。

paintEvent 的断言沿用旧做法：QWidget.grab()/render() 会先铺 palette 底，
读回像素测不出真实绘制，只能在 paintEvent 里替换 QPainter 抓绘制指令。
"""

import pytest
from PyQt5.QtCore import QPoint, QRect
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import QVBoxLayout, QWidget

from plugins.qt_frontend.widgets.modules import title_bar_module


class _RecordingPainter:
    """替换 QPainter，记录 paintEvent 里的填充调用。"""

    def __init__(self, widget):
        self.widget = widget
        self.fills = []
        self.other_calls = []
        self._ended = False

    def fillRect(self, rect, color):
        self.fills.append((QRect(rect), QColor(color)))

    def end(self):
        self._ended = True

    def __getattr__(self, name):
        def _record(*args, **kwargs):
            self.other_calls.append(name)

        return _record


def _make_host(qapp):
    host = QWidget()
    layout = QVBoxLayout(host)
    layout.setContentsMargins(1, 1, 1, 1)
    layout.setSpacing(0)
    host._current_project = ""
    title_bar_module.TitleBarModule().build(host)
    from plugins.qt_frontend.widgets.modules.chat_area_module import ChatAreaModule

    ChatAreaModule().build(host)
    host.resize(700, 320)
    host.show()
    qapp.processEvents()
    return host


@pytest.fixture()
def host_widget(qapp):
    host = _make_host(qapp)
    try:
        yield host
    finally:
        host.close()
        host.deleteLater()
        qapp.processEvents()


def test_session_bar_sits_above_scroll_area(host_widget):
    bar = host_widget._session_bar
    layout = host_widget.layout()
    scroll = host_widget.chat_scroll_area
    assert layout.indexOf(bar) == layout.indexOf(scroll) - 1, "标题条必须紧邻滚动区上方"
    assert bar.isVisible()
    assert bar.geometry().bottom() < scroll.geometry().top(), "标题条与滚动区不得重叠"


def test_session_title_dropdown_inside_session_bar(host_widget):
    """会话操作菜单的入口（标题 + 下拉箭头）必须落在标题条内。"""
    bar = host_widget._session_bar
    bar_rect = QRect(bar.mapToGlobal(QPoint(0, 0)), bar.size())
    for name, widget in (("标题", host_widget.title_edit), ("箭头", host_widget.title_edit._menu_btn)):
        widget_rect = QRect(widget.mapToGlobal(QPoint(0, 0)), widget.size())
        assert bar_rect.contains(widget_rect), f"{name}越出标题条"
        assert widget.isVisible() and widget.isVisibleTo(host_widget), name
        assert widget.isEnabled(), name
    # 右上三点「更多」按钮已退场
    assert not hasattr(host_widget, "_share_btn")


def test_paint_matches_message_container_surface(host_widget, monkeypatch):
    from PyQt5.QtGui import QPalette

    bar = host_widget._session_bar
    container = host_widget.chat_container
    color = QColor("#ececec")
    palette = container.palette()
    palette.setColor(container.backgroundRole(), color)
    container.setPalette(palette)
    container.setAutoFillBackground(True)
    bar.refresh_theme()

    rec = _RecordingPainter(bar)

    def _factory(*args, **kwargs):
        return rec

    monkeypatch.setattr(title_bar_module, "QPainter", _factory)
    bar.paintEvent(None)
    assert rec.fills, "容器是实底时，SessionBar.paintEvent 必须刷同色实底"
    for rect, fill in rec.fills:
        assert fill.alpha() == 255
        assert fill.name() == color.name()
        assert rect.contains(bar.rect()), f"填充区 {rect} 未覆盖整个标题条"
    assert rec.other_calls == [], f"paintEvent 有意外的绘制调用: {rec.other_calls}"
    assert rec._ended, "paintEvent 未调用 painter.end()"

    # 容器透明（壁纸主题）时不铺底，背景保持连续。
    container.setAutoFillBackground(False)
    bar.refresh_theme()
    rec = _RecordingPainter(bar)
    monkeypatch.setattr(title_bar_module, "QPainter", lambda *args, **kwargs: rec)
    bar.paintEvent(None)
    assert rec.fills == []


def test_welcome_band_drags_window_and_double_click_max(host_widget, monkeypatch):
    """欢迎态空白带：按住拖动发起系统移动，双击最大化；会话态不接管。"""
    from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt
    from PyQt5.QtGui import QMouseEvent
    from PyQt5.QtWidgets import QApplication

    bar = host_widget._session_bar
    calls = []

    class _FakeBar:
        def _start_system_move(self, pos):
            calls.append("move")

        def _toggle_max_state(self):
            calls.append("max")

    monkeypatch.setattr(bar, "_owner_title_bar", lambda: _FakeBar())
    bar.set_welcome_mode(True)
    host_widget.layout().activate()

    center = bar.rect().center()

    def _send(kind, pos, buttons):
        QApplication.sendEvent(
            bar,
            QMouseEvent(kind, QPointF(pos), QPointF(bar.mapToGlobal(pos)), Qt.LeftButton, buttons, Qt.NoModifier),
        )

    _send(QEvent.MouseButtonPress, center, Qt.LeftButton)
    _send(QEvent.MouseMove, center + QPoint(40, 0), Qt.LeftButton)
    assert calls == ["move"], "欢迎态空白带按住拖动必须发起窗口移动"

    _send(QEvent.MouseButtonDblClick, center, Qt.LeftButton)
    assert calls[-1] == "max", "欢迎态空白带双击必须最大化/还原"

    bar.set_welcome_mode(False)
    host_widget.layout().activate()
    assert bar._welcome_band_drag() is None, "会话态标题条已有自身拖拽，不再由整条接管"


def test_welcome_mode_shrinks_to_drag_band(host_widget):
    bar = host_widget._session_bar
    scroll = host_widget.chat_scroll_area
    top_before = scroll.geometry().top()
    bar.set_welcome_mode(True)
    host_widget.layout().activate()
    assert bar.isVisible(), "欢迎态不能再整条隐藏：顶部空白拖拽带要能接住鼠标"
    assert bar.height() == bar.WELCOME_BAND
    assert not bar.title_row.isVisible()
    assert scroll.geometry().top() < top_before, "欢迎页收起标题行后，滚动区应上移收回空间"
    bar.set_welcome_mode(False)
    host_widget.layout().activate()
    assert bar.isVisible() and bar.title_row.isVisible()
    assert scroll.geometry().top() == top_before
