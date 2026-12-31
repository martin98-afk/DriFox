"""同一主窗口短时间连续收到通知时，测量发布与无关事件的同步成本。"""

import pytest
from PyQt5.QtCore import QEvent
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.qt.info_bar import InfoBar
from tests.perf.test_ui_interactions import _sample

pytestmark = pytest.mark.perf


def test_repeated_feedback(qapp, qtbot):
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(900, 600)
    host.notification_area = host.rect
    host.show()

    def create():
        return InfoBar.success("已保存", "设置已更新", parent=host, duration=10000)

    saved = create()

    def repeat():
        for _ in range(100):
            assert create() is saved

    _sample("同一提示连续发布 100 次", repeat, qapp, rounds=12)
    bars = [InfoBar.info("导入", f"文件 {i}", parent=host, duration=10000) for i in range(40)]
    event = QEvent(QEvent.User)

    def send():
        for _ in range(200):
            qapp.sendEvent(host, event)

    _sample("41 条临时通知在队时派发 200 个无关事件", send, qapp, rounds=12)
    for bar in [saved, *bars]:
        bar.close()
