# -*- coding: utf-8 -*-
"""splitter 角点联动 + 延迟高亮：几何检测与双轴拖动

覆盖 ``plugins/qt_frontend/widgets/splitter_corners.py`` 的核心行为：
- 横/纵 splitter 的 handle 在几何上交叉时能双向识别出角点；
- 角点拖动同时改变两个 splitter 的尺寸，且以拖动起点为基准（来回拖不漂移）；
- 窗格最小尺寸约束不被突破；
- handle 悬停延迟到期后置位 splitterHot 属性（样式表据此点亮）。
"""

import sys

from PyQt5.QtCore import QEvent, QPoint, Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QScrollBar, QSplitter, QVBoxLayout, QWidget

_QAPP = QApplication.instance() or QApplication(sys.argv)

from plugins.qt_frontend.widgets.splitter_corners import SplitterCornerController


def test_late_events_after_python_state_is_released():
    controller = SplitterCornerController()
    controller.stop()
    # 父窗口析构尚未完成时，Qt 仍可能持有过滤器，Python 的实例字典已清空。
    controller.__dict__.clear()
    for kind in (QEvent.Type.Hide, QEvent.Type.ChildRemoved, QEvent.Type.DeferredDelete):
        assert controller.eventFilter(_QAPP, QEvent(kind)) is False


def _build_window():
    """左窗格 | (上窗格 / 下窗格) 的嵌套布局：两个 splitter 方向正交"""
    window = QWidget()
    window.resize(600, 400)
    outer = QSplitter(Qt.Horizontal, window)
    left = QWidget()
    left.setMinimumWidth(60)
    vertical = QSplitter(Qt.Vertical, outer)
    vertical.setMinimumWidth(120)
    top = QWidget()
    top.setMinimumHeight(60)
    bottom = QWidget()
    bottom.setMinimumHeight(60)
    vertical.addWidget(top)
    vertical.addWidget(bottom)
    outer.addWidget(left)
    outer.addWidget(vertical)
    layout = QVBoxLayout(window)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(outer)
    window.show()
    QTest.qWait(80)
    outer.setSizes([300, 300])
    QTest.qWait(50)
    return window, outer, vertical


def _corner_pos(outer, vertical):
    """两条 handle 的交点（outer.handle(1) 与 vertical.handle(1) 相接处）"""
    handle = outer.handle(1)
    rect = handle.geometry()
    return handle.mapToGlobal(QPoint(rect.width() // 2, rect.height() // 2 + 0))


def test_corner_detected_from_both_handles():
    window, outer, vertical = _build_window()
    controller = SplitterCornerController()
    try:
        h_outer = outer.handle(1)
        h_vertical = vertical.handle(1)
        # 交点取 outer handle 的中间高度
        gpos = h_outer.mapToGlobal(QPoint(2, h_outer.height() // 2))
        # 纵 handle 的水平中线与交点一致
        gpos.setY(h_vertical.mapToGlobal(QPoint(0, h_vertical.height() // 2)).y())
        window_ref = window
        assert controller._find_corner(window_ref, gpos) is not None
        # 交点两侧的留白也在命中方块内（用户不必精确压在 handle 上）
        assert controller._find_corner(window_ref, gpos + QPoint(6, 0)) is not None
    finally:
        controller.stop()
        window.deleteLater()


def test_corner_drag_moves_both_splitters():
    window, outer, vertical = _build_window()
    controller = SplitterCornerController()
    try:
        h_outer = outer.handle(1)
        h_vertical = vertical.handle(1)
        gpos = QPoint(
            h_outer.mapToGlobal(QPoint(2, 0)).x(),
            h_vertical.mapToGlobal(QPoint(0, h_vertical.height() // 2)).y(),
        )
        before_outer = list(outer.sizes())
        before_vertical = list(vertical.sizes())
        assert controller._begin_drag(h_outer, gpos) is True
        controller._drag_to(gpos + QPoint(80, 60))
        assert outer.sizes()[0] == before_outer[0] + 80
        assert vertical.sizes()[0] == before_vertical[0] + 60
        # 回拖以起点为基准：不累积漂移
        controller._drag_to(gpos + QPoint(10, 10))
        assert outer.sizes()[0] == before_outer[0] + 10
        assert vertical.sizes()[0] == before_vertical[0] + 10
        controller._end_drag()
    finally:
        controller.stop()
        window.deleteLater()


def test_shift_pair_respects_minimum_sizes():
    window, outer, vertical = _build_window()
    controller = SplitterCornerController()
    try:
        sizes = list(outer.sizes())
        # 向左狠拖：左窗格不会小于 minimumWidth(60)
        controller._shift_pair(outer, 1, sizes, -100000)
        assert outer.sizes()[0] >= 60
        assert outer.sizes()[0] + outer.sizes()[1] == sizes[0] + sizes[1]
        # 向右狠拖：右窗格不会小于 minimumWidth(120)
        controller._shift_pair(outer, 1, sizes, 100000)
        assert outer.sizes()[1] >= 120
    finally:
        controller.stop()
        window.deleteLater()


def test_corner_zone_covers_container_padding():
    """左右分栏与上下分栏之间隔着容器留白时，交点附近的留白仍应命中角点"""
    from PyQt5.QtWidgets import QHBoxLayout

    window = QWidget()
    window.resize(600, 400)
    outer = QSplitter(Qt.Horizontal, window)
    left = QWidget()
    left.setMinimumWidth(60)
    wrapper = QWidget()
    wrapper_layout = QHBoxLayout(wrapper)
    wrapper_layout.setContentsMargins(14, 0, 0, 0)  # 模拟 frame padding / 卡片留白
    vertical = QSplitter(Qt.Vertical, wrapper)
    top = QWidget()
    top.setMinimumHeight(60)
    bottom = QWidget()
    bottom.setMinimumHeight(60)
    vertical.addWidget(top)
    vertical.addWidget(bottom)
    wrapper_layout.addWidget(vertical)
    outer.addWidget(left)
    outer.addWidget(wrapper)
    layout = QVBoxLayout(window)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(outer)
    window.show()
    QTest.qWait(80)
    outer.setSizes([300, 300])
    QTest.qWait(50)

    controller = SplitterCornerController()
    try:
        h_vertical = vertical.handle(1)
        anchor = h_vertical.mapToGlobal(QPoint(0, h_vertical.height() // 2))
        # 鼠标放在留白中间（距上下分栏左端 7px，不是 handle 本体）
        assert controller._find_corner(window, anchor + QPoint(-7, 0)) is not None
        # 超出容差（留白 + HIT_PAD 之外）不命中
        assert controller._find_corner(window, anchor + QPoint(-60, 0)) is None
    finally:
        controller.stop()
        window.deleteLater()


def test_hover_hot_property_toggles():
    window, outer, vertical = _build_window()
    controller = SplitterCornerController()
    try:
        handle = outer.handle(1)
        assert bool(handle.property("splitterHot")) is False
        controller._set_hot(handle, True)
        assert bool(handle.property("splitterHot")) is True
        controller._on_leave(handle)
        # 未进过 pending 队列的 handle 由 _set_hot 直接熄灭
        controller._set_hot(handle, False)
        assert bool(handle.property("splitterHot")) is False
    finally:
        controller.stop()
        window.deleteLater()


def test_scrollbar_thumb_wins_at_splitter_corner(qtbot):
    window, outer, vertical = _build_window()
    qtbot.addWidget(window)
    controller = SplitterCornerController()
    try:
        corner = QPoint(
            outer.handle(1).mapToGlobal(QPoint(2, 0)).x(),
            vertical.handle(1).mapToGlobal(QPoint(0, vertical.handle(1).height() // 2)).y(),
        )
        assert controller._find_corner(window, corner) is not None
        bar = QScrollBar(Qt.Vertical, window)
        bar.setRange(0, 1000)
        bar.setValue(500)
        bar.resize(18, 160)
        bar.move(window.mapFromGlobal(corner) - bar.rect().center())
        bar.show()
        sizes = (outer.sizes(), vertical.sizes())
        center = bar.rect().center()
        QTest.mousePress(bar, Qt.LeftButton, pos=center)
        assert bar.isSliderDown() and controller._drag is None
        QTest.mouseRelease(bar, Qt.LeftButton, pos=center)
        assert sizes == (outer.sizes(), vertical.sizes())
    finally:
        controller.stop()


def test_scrollbar_track_at_corner_still_resizes_both_panes(qtbot):
    from PyQt5.QtWidgets import QScrollArea

    window, outer, vertical = _build_window()
    qtbot.addWidget(window)
    controller = SplitterCornerController()
    try:
        corner = QPoint(
            outer.handle(1).mapToGlobal(QPoint(2, 0)).x(),
            vertical.handle(1).mapToGlobal(QPoint(0, vertical.handle(1).height() // 2)).y(),
        )
        area = QScrollArea(window)
        area.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        area.resize(180, 180)
        area.show()
        bar = area.verticalScrollBar()
        bar.setRange(0, 1000)
        bar.setPageStep(50)
        center = bar.rect().center()
        area.move(area.pos() + (corner - bar.mapToGlobal(center)))
        QTest.mousePress(bar, Qt.LeftButton, pos=center)
        assert controller._drag is not None and not bar.isSliderDown()
        QTest.mouseRelease(bar, Qt.LeftButton, pos=center)
        assert controller._drag is None
        bar.setValue(500)
        QTest.mousePress(bar, Qt.LeftButton, pos=center)
        assert controller._drag is None and bar.isSliderDown()
        QTest.mouseRelease(bar, Qt.LeftButton, pos=center)
    finally:
        controller.stop()


def test_corner_cache_follows_layout_and_restores_control_cursor(qtbot, monkeypatch):
    from PyQt5.QtCore import QEvent

    from plugins.qt_frontend.widgets import splitter_corners

    window, outer, vertical = _build_window()
    qtbot.addWidget(window)
    controller = SplitterCornerController(window)
    seen = []
    rect = splitter_corners._handle_rect
    monkeypatch.setattr(splitter_corners, "_handle_rect", lambda handle: seen.append(handle) or rect(handle))

    def point():
        return QPoint(rect(outer.handle(1)).center().x(), rect(vertical.handle(1)).center().y())

    try:
        original = point()
        for dx in range(-4, 5):
            assert controller._find_corner(window, original + QPoint(dx, 0))
        assert len(seen) == 2
        outer.setSizes([140, 460])
        assert controller._find_corner(window, original) is None
        assert controller._find_corner(window, point())
        vertical.hide()
        assert controller._find_corner(window, point()) is None
        vertical.show()
        assert controller._find_corner(window, point())
        widget = outer.widget(0)
        widget.setCursor(Qt.IBeamCursor)
        controller._sync_cursor(widget, point())
        assert widget.cursor().shape() in (Qt.SizeFDiagCursor, Qt.SizeBDiagCursor)
        QApplication.sendEvent(widget, QEvent(QEvent.Leave))
        assert widget.cursor().shape() == Qt.IBeamCursor
        controller._sync_cursor(widget, point())
        widget.setCursor(Qt.PointingHandCursor)
        QApplication.sendEvent(widget, QEvent(QEvent.Leave))
        assert widget.cursor().shape() == Qt.PointingHandCursor
        previous = point()
        window.move(window.x() + 100, window.y() + 100)
        assert controller._find_corner(window, previous) is None
        assert controller._find_corner(window, point())
        here = point()
        vertical.setParent(None)
        try:
            assert controller._find_corner(window, here) is None
        finally:
            vertical.deleteLater()
    finally:
        controller.stop()


def test_corner_release_tracks_hover_on_second_handle(qtbot):
    from PyQt5.QtCore import QEvent

    window, outer, vertical = _build_window()
    qtbot.addWidget(window)
    controller = SplitterCornerController(window)
    try:
        first, second = outer.handle(1), vertical.handle(1)
        point = QPoint(first.mapToGlobal(first.rect().center()).x(), second.mapToGlobal(second.rect().center()).y())
        controller._ensure_pending(second)
        assert controller._begin_drag(second, point)
        assert not controller._timer.isActive()
        QApplication.sendEvent(first, QEvent(QEvent.Leave))
        assert first.property("splitterHot") and second.property("splitterHot")
        first.setAttribute(Qt.WA_UnderMouse, False)
        second.setAttribute(Qt.WA_UnderMouse, True)
        controller._end_drag(keep_hover=True)
        assert not first.property("splitterHot") and second.property("splitterHot")
        QApplication.sendEvent(second, QEvent(QEvent.Leave))
        assert not second.property("splitterHot")
    finally:
        controller.stop()
