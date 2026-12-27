"""手动显示历史时间轴时，检查长会话离屏绘制与指针定位。"""

from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import QEvent, QPoint, Qt
from PyQt5.QtGui import QMouseEvent

from plugins.qt_frontend.widgets.conversation_node_preview import ConversationNodePreview

pytestmark = pytest.mark.perf


def test_long_timeline(qapp, qtbot):
    preview = ConversationNodePreview()
    qtbot.addWidget(preview)
    preview.resize(768, 8)
    preview.update_nodes([("问题", "")] * 20000)
    preview.show()
    qapp.processEvents()
    event = QMouseEvent(QEvent.MouseMove, QPoint(760, 4), Qt.NoButton, Qt.NoButton, Qt.NoModifier)
    preview.mouseMoveEvent(event)
    paint, move = [], []
    for _ in range(12):
        start = perf_counter()
        assert not preview.grab().isNull()
        mid = perf_counter()
        preview.mouseMoveEvent(event)
        end = perf_counter()
        assert preview._hovered_index == 19999
        paint.append((mid - start) * 1000)
        move.append((end - mid) * 1000)
    print(f"2 万节点绘制中位 {median(paint):.3f} ms  同一节点内移动 {median(move):.3f} ms")
    preview._hide_preview_tip()
