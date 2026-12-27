# -*- coding: utf-8 -*-
"""会话标题行与右上窗口按钮必须在同一视觉带。

背景（2026-12-03）：会话条改成布局内实心一行后与右上窗口按钮错位，反复
返工两次：
1. 先按几何中线把按钮缩到 24px 底对齐 —— 尺寸就不对了（截图反馈「三个系统
   按钮大小不太对」）；
2. 再给按钮组加上浮 —— 「更多」按钮没跟着动，仍差 4px。
最终方案反过来：按钮保持 36×38 原尺寸（hover 底色贴满标题栏），把会话标题
行压到 28px 并让 chatFrame 顶边距归零，标题行图标中线落到 18~19，与按钮
（min/max/close 18、工作台开关 19）同带。

契约：四只按钮图标中线彼此一致（≤1px），且与标题行内容中线一致（≤2px）。
2026-12-12 后标题行不再有「更多」按钮与彩色缩写块：对齐样本改成
「项目名文字 + 标题文字」（两者都是文字基线，可靠可测）。
"""

import pytest

from plugins.qt_frontend.widgets.modules.title_bar_module import SessionBar

_TOLERANCE = 2


def _icon_center_y(widget, window):
    """图标可见像素的垂直中心（window 坐标）。

    用 grab 后的深色像素包围盒，避免依赖按钮几何 —— QSS 留白让几何中心与
    图标中心不一致，且实测给按钮加 padding 对图标位置完全无效。
    """
    image = widget.grab().toImage()
    scale = widget.devicePixelRatioF()
    ys = []
    for y in range(image.height()):
        for x in range(image.width()):
            if image.pixelColor(x, y).lightness() < 150:
                ys.append(y)
    if not ys:
        return None
    local = (min(ys) + max(ys)) / 2 / scale
    from PyQt5.QtCore import QPoint

    point = widget.mapToGlobal(QPoint(int(widget.width() // 2), int(round(local))))
    return window.mapFromGlobal(point).y()


@pytest.mark.ui
def test_window_buttons_share_band_with_session_title_row(ui_session, qtbot):
    window = ui_session
    tm = window.window()
    bar = tm.titleBar
    if bar._is_mac:
        pytest.skip("macOS 使用原生交通灯，按钮组只含工作台开关")

    header = window._session_bar
    assert isinstance(header, SessionBar)
    qtbot.waitUntil(lambda: header.isVisible(), timeout=10000)

    centers = {}
    for name, widget in (
        ("title", window.title_edit._label),
        ("project", window._project_label),
        ("workbench", bar._workbench_btn),
        ("min", bar.minBtn),
        ("max", bar.maxBtn),
        ("close", bar.closeBtn),
    ):
        assert widget.isVisible(), name
        center = _icon_center_y(widget, tm)
        assert center is not None, f"{name} 未绘制出来"
        centers[name] = center

    row = [centers[k] for k in ("title", "project")]
    buttons = [centers[k] for k in ("workbench", "min", "max", "close")]

    assert max(row) - min(row) <= 1, f"标题行内部未对齐: {centers}"
    assert max(buttons) - min(buttons) <= 1, f"按钮组内部未对齐: {centers}"

    row_y = sum(row) / len(row)
    group_y = sum(buttons) / len(buttons)
    assert abs(row_y - group_y) <= _TOLERANCE, (
        f"标题行中线 {row_y:.1f} 与窗口按钮 {group_y:.1f} 不在同一带（容差 {_TOLERANCE}px）: {centers}"
    )


@pytest.mark.ui
def test_window_buttons_keep_native_size(ui_session, qtbot):
    """窗口按钮必须保持 36×38 贴满标题栏。

    曾为了对齐把按钮缩到 24px 高，用户直接反馈「三个系统按钮大小不太对」。
    对齐要动标题行，不能动按钮尺寸。
    """
    window = ui_session
    tm = window.window()
    bar = tm.titleBar
    if bar._is_mac:
        pytest.skip("macOS 使用原生交通灯")

    assert bar.height() == 38
    for name in ("minBtn", "maxBtn", "closeBtn"):
        button = getattr(bar, name)
        assert button.size().width() == 36, f"{name} 宽度 {button.size().width()}"
        assert button.size().height() == 38, f"{name} 高度 {button.size().height()}，应贴满标题栏"
        rect = button.geometry()
        assert rect.top() == 0 and rect.bottom() == bar.height() - 1, (
            f"{name} 未贴满标题栏上下边: {rect}"
        )
    assert bar._workbench_btn.size().width() == 30
    assert bar._workbench_btn.size().height() == 28
