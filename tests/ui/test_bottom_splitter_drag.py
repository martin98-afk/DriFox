"""下槽位的分隔条与交点拖动都应实时跟手，布局落定后不得回弹。"""

import pytest
from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt, pyqtSignal
from PyQt5.QtGui import QMouseEvent
from PyQt5.QtWidgets import QApplication, QWidget

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.utils.design_tokens import Animations


class _Panel(QWidget):
    heightChanged = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.heights = []
        self.report_height = False

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.heights.append(self.height())
        if self.report_height:
            self.heightChanged.emit()


def _send(handle, kind, pos):
    button = Qt.NoButton if kind == QEvent.MouseMove else Qt.LeftButton
    buttons = Qt.NoButton if kind == QEvent.MouseButtonRelease else Qt.LeftButton
    event = QMouseEvent(kind, QPointF(handle.mapFromGlobal(pos)), QPointF(pos), button, buttons, Qt.NoModifier)
    QApplication.sendEvent(handle, event)


@pytest.mark.ui
@pytest.mark.parametrize("corner", [False, True], ids=["handle", "corner"])
@pytest.mark.parametrize("opening", [False, True], ids=["after-open", "during-open"])
def test_bottom_drag_tracks_pointer(ui_app, qtbot, monkeypatch, corner, opening):
    tm = ui_app["tm"]
    qtbot.waitUntil(lambda: not ui_app["chat_window"]._initialization_in_progress, timeout=30000)
    registry = UIPluginRegistry.get_instance()
    owner = "test-bottom-drag"
    cid = f"bottom-drag-{corner}-{opening}"
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    original = tm.size()
    dock = tm._global_bottom_container
    splitter = tm._chat_vsplitter
    try:
        tm.resize(1200, 850)
        registry.register_floating_card(owner, cid, _Panel, "bottom", title="下槽位")
        registry.toggle_floating_card(cid)
        card = registry.get_floating_card_widget(cid)
        handle = splitter.handle(1)
        if opening:
            # 展开时把手已经在目标位置，卡片的最大高度仍是动画中间值。
            anim = dock._expand_animation
            assert anim is not None and anim.state() == anim.Running
            anim.setDuration(3000)  # 留足事件循环时间，固定在动画前段抓取手柄
            anim.setCurrentTime(anim.duration() // 4)
            qtbot.waitUntil(lambda: handle.isVisible() and 0 < dock.height() < splitter.sizes()[1], timeout=1000)
            assert dock.maximumHeight() < splitter.sizes()[1]
            # 底栏滑入时按钮和网页保持终高，不跟随外框逐帧重排。
            assert card.height() == anim.endValue()
            card.heights.clear()
            for step in (3, 5, 6):
                anim.setCurrentTime(anim.duration() * step // 8)
                QApplication.processEvents()
                assert card.height() == anim.endValue() and dock.height() < card.height()
            assert not card.heights
        else:
            qtbot.waitUntil(lambda: card.isVisible() and dock._is_expanded() and dock.height() > 120)
            # 先用普通拖动留下记忆，再从原位置往两个方向拖，包含回到按下位置。
            pos = handle.mapToGlobal(handle.rect().center())
            _send(handle, QEvent.MouseButtonPress, pos)
            pos -= QPoint(0, 16)
            _send(handle, QEvent.MouseMove, pos)
            _send(handle, QEvent.MouseButtonRelease, pos)
            qtbot.waitUntil(lambda: dock._dock_card_sizes.get(cid) == card.height())

        card.report_height = not corner
        start = handle.mapToGlobal(handle.rect().center())
        if corner:
            left = tm._splitter.handle(1)
            start.setX(left.mapToGlobal(left.rect().center()).x())
            handle = left
        initial = splitter.sizes()[1]
        initial_y = splitter.handle(1).y()
        pos = start
        _send(handle, QEvent.MouseButtonPress, start)
        try:
            assert dock._is_expanded()
            if corner:
                assert ui_app["chat_window"]._sidebar_drag_live, "交点会接管鼠标，仍需实时同步聊天区宽度"
            for dy in (-8, -24, 0, 12, 36, -40):
                card.heights.clear()
                pos = start + QPoint(0, dy)
                _send(handle, QEvent.MouseMove, pos)
                qtbot.wait(16)
                expected = initial - dy
                assert splitter.handle(1).y() == initial_y + dy
                assert card.heights == [expected]
                assert splitter.sizes()[1] == dock.height() == dock._dock_card_sizes[cid] == expected
        finally:
            _send(handle, QEvent.MouseButtonRelease, pos)
        assert not ui_app["chat_window"]._sidebar_drag_live
        qtbot.wait(180)
        assert dock.height() == card.height() == initial + 40
    finally:
        registry.unload_plugin(owner)
        tm.resize(original)
        qtbot.waitUntil(dock.isHidden)
