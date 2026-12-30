"""滚到边界时，异步更新布局不能中断拉伸，也不能干扰随后主动定位。"""

import pytest
from PyQt5.QtCore import QEvent, QPoint, Qt
from PyQt5.QtGui import QWheelEvent
from PyQt5.QtWidgets import QApplication, QScrollArea, QWidget

from plugins.qt_frontend.utils.motion import Animations
from plugins.qt_frontend.utils.scroll_tuning import cancel_wheel_animation, install_fast_wheel


def _pull(area, dy):
    viewport = area.viewport()
    pos = viewport.rect().center()
    phase = Qt.ScrollPhase.ScrollUpdate if dy else Qt.ScrollPhase.ScrollEnd
    event = QWheelEvent(
        pos,
        viewport.mapToGlobal(pos),
        QPoint(0, dy),
        QPoint(),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        phase,
        False,
    )
    QApplication.sendEvent(viewport, event)


@pytest.mark.parametrize("dy", [96, -96], ids=("top", "bottom"))
def test_layout_preserves_edge_pull_until_release(qapp, qtbot, monkeypatch, dy):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    area = QScrollArea()
    qtbot.addWidget(area)
    body = QWidget()
    body.setFixedSize(200, 3000)
    area.setWidget(body)
    area.resize(360, 800)
    install_fast_wheel(area)
    area.show()
    qapp.processEvents()
    bar = area.verticalScrollBar()
    assert bar is not None
    bar.setValue(0 if dy > 0 else bar.maximum())
    origin = body.y()
    for _ in range(8):
        _pull(area, dy)
        position = body.y()
        assert (position - origin) * dy > 0
        # 模拟补建卡片时滚动区反复按未变的滚动值对齐消息列。
        QApplication.sendEvent(area, QEvent(QEvent.Type.LayoutRequest))
        assert body.y() == position
        assert bar.value() == -origin

    _pull(area, 0)
    qtbot.waitUntil(lambda: body.y() == origin, timeout=1000)
    _pull(area, dy)
    cancel_wheel_animation(area)
    assert body.y() == origin
    _pull(area, dy)
    bar.setValue(111)
    QApplication.sendEvent(area, QEvent(QEvent.Type.LayoutRequest))
    assert body.y() == -111
