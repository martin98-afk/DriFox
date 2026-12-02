# -*- coding: utf-8 -*-
"""标题栏透明表面的命中面积回归。

背景（2026-12-03）：`SessionBar.surface` 是 `WA_TranslucentBackground` 的顶层窗口，
Windows 对 layered window 按逐像素 alpha 做 hit-test，alpha=0 的像素把鼠标穿透给
下层窗口。原本 surface 没有 paintEvent，整条标题栏除文字外全是 alpha=0：
实测（Win32 WindowFromPoint 逐像素扫描）「更多」按钮 28x28 里只有图标笔画那 36 个
像素能收到鼠标，命中率 4.6%，其余位置 hover/click 全部落空——这就是「标题栏右上角
三点按钮 hover 不灵敏」的根因。

修法：`_SessionBarSurface.paintEvent` 对整块区域铺 alpha=1 的底（1/255，视觉等价
全透明）。同一实测脚本复测命中率 100%。

这里锁住契约，避免以后有人为了"更干净"删掉 paintEvent 而让整条标题栏重新变成
千疮百孔的命中区。

为什么不断言渲染像素：QWidget.render()/grab() 都会先铺 palette 的不透明背景，
无论 paintEvent 画什么，读回的 alpha 恒为 255（探针实测 5 种写法全部失效）。
所以在 paintEvent 期间替换 QPainter 抓绘制指令，直接校验它铺的色值与范围。
"""

import pytest
from PyQt5.QtCore import QPoint, QRect, Qt
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import QScrollArea, QVBoxLayout, QWidget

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


def _make_header(qapp):
    from app.widgets.modules.title_bar_module import SessionBar

    area = QScrollArea()
    area.resize(600, 320)
    content = QWidget()
    messages = QVBoxLayout(content)
    messages.setContentsMargins(0, 0, 0, 0)
    area.setWidget(content)
    header = SessionBar(area)
    header.setFixedHeight(32)
    header.overlay_on(area, messages)
    header.show()
    area.show()
    qapp.processEvents()
    return area, header


@pytest.fixture()
def header(qapp):
    area, bar = _make_header(qapp)
    try:
        yield bar
    finally:
        bar.hide()
        area.close()
        area.deleteLater()
        qapp.processEvents()


def _capture_paint(monkeypatch, widget):
    """执行 widget.paintEvent，返回录到的 painter（不真正绘制）。"""
    rec = _RecordingPainter(widget)

    def _factory(*args, **kwargs):
        return rec

    monkeypatch.setattr(title_bar_module, "QPainter", _factory)
    widget.paintEvent(None)
    return rec


def test_surface_paints_full_area_with_nonzero_alpha(header, monkeypatch):
    """paintEvent 必须覆盖整块区域，且每个像素 alpha>0。

    alpha=0 的像素在 Windows 上会让鼠标穿透到下层窗口，按钮 hover 直接失效。
    """
    rec = _capture_paint(monkeypatch, header.surface)
    assert rec.fills, "surface.paintEvent 没有铺任何底色，整条标题栏会逐像素穿透"
    area = 0
    for rect, color in rec.fills:
        assert color.alpha() > 0, f"paintEvent 铺了 alpha=0 的颜色 {color.name(QColor.HexArgb)}"
        area += rect.width() * rect.height()
    surface_area = header.surface.width() * header.surface.height()
    assert area >= surface_area, f"只覆盖 {area} px，surface 有 {surface_area} px"
    for rect, _ in rec.fills:
        assert rect.contains(header.surface.rect()), f"填充区 {rect} 未覆盖整个 surface"


def test_surface_paint_is_visually_transparent(header, monkeypatch):
    """alpha 必须极低（≤2/255），否则标题栏会出现可见遮罩底色。"""
    rec = _capture_paint(monkeypatch, header.surface)
    for _, color in rec.fills:
        assert color.alpha() <= 2, (
            f"surface 底色 alpha={color.alpha()}，会形成可见遮罩"
        )


def test_surface_paint_leaves_no_stray_drawing(header, monkeypatch):
    """paintEvent 只该铺底，不应画额外内容（标题栏内容由子控件负责）。"""
    rec = _capture_paint(monkeypatch, header.surface)
    assert rec.other_calls == [], f"paintEvent 有意外的绘制调用: {rec.other_calls}"
    assert rec._ended, "paintEvent 未调用 painter.end()"


def test_more_button_inside_surface_hit_rect(qapp):
    """「更多」按钮 28x28 必须完整落在 surface 内。

    按钮自身 QSS 背景是 transparent，能否 hover 完全取决于 surface 是否在
    不透明像素上，因此几何上先保证按钮不越出 surface 边界。
    """
    from app.widgets.modules.title_bar_module import TitleBarModule

    host = QWidget()
    QVBoxLayout(host)
    host._current_project = ""
    TitleBarModule().build(host)
    host.resize(700, 320)
    host.show()
    qapp.processEvents()
    try:
        btn = host._share_btn
        assert btn is not None
        assert btn.size().width() == 28 and btn.size().height() == 28
        surface_rect = host._session_bar.surface.rect()
        btn_rect = btn.geometry()
        assert surface_rect.contains(QPoint(btn_rect.left(), btn_rect.top()))
        assert surface_rect.right() >= btn_rect.right()
        assert surface_rect.bottom() >= btn_rect.bottom()
    finally:
        host.close()
        host.deleteLater()
        qapp.processEvents()
