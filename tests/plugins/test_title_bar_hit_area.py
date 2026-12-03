# -*- coding: utf-8 -*-
"""会话标题条的几何与命中契约（布局内实心控件）。

背景（2026-12-03）：标题条从两层独立顶层窗（渐变 backdrop + 透明 surface）
改成对话页布局里的普通控件。旧版在 Windows 上按逐像素 alpha 做 hit-test，
surface 必须铺 alpha=1 的底才能让按钮命中；新版不存在逐像素穿透，但必须锁住：

1. 它占据滚动区上方一行，不与消息视口重叠（标题不再盖住内容）；
2. 「更多」按钮完整落在标题条内，且是可点击的实体控件；
3. 背景铺满整条且不透明（实心，不是旧版的 1/255 占位底）。

paintEvent 的断言沿用旧做法：QWidget.grab()/render() 会先铺 palette 底，
读回像素测不出真实绘制，只能在 paintEvent 里替换 QPainter 抓绘制指令。
"""

import pytest
from PyQt5.QtCore import QPoint, QRect
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import QVBoxLayout, QWidget

from app.widgets.modules import title_bar_module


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
    from app.widgets.modules.chat_area_module import ChatAreaModule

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


def test_more_button_inside_session_bar(host_widget):
    bar = host_widget._session_bar
    button = host_widget._share_btn
    bar_rect = QRect(bar.mapToGlobal(QPoint(0, 0)), bar.size())
    btn_rect = QRect(button.mapToGlobal(QPoint(0, 0)), button.size())
    assert bar_rect.contains(btn_rect), "更多按钮越出标题条"
    assert button.isVisible() and button.isVisibleTo(host_widget)
    assert button.isEnabled()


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


def test_welcome_mode_hides_row_and_releases_space(host_widget):
    bar = host_widget._session_bar
    scroll = host_widget.chat_scroll_area
    top_before = scroll.geometry().top()
    bar.set_welcome_mode(True)
    host_widget.layout().activate()
    assert not bar.isVisible()
    assert scroll.geometry().top() < top_before, "欢迎页隐藏标题后，滚动区应上移收回空间"
    bar.set_welcome_mode(False)
    host_widget.layout().activate()
    assert bar.isVisible()
    assert scroll.geometry().top() == top_before
