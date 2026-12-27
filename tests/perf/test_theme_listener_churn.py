"""用真实按钮模拟反复打开设置和滚动后的一次换肤通知。"""

from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtWidgets import QWidget

from plugins.foundation.infra.dispatch import Channel
from plugins.qt_frontend.qt import controls


@pytest.mark.perf
def test_theme_listener_churn(qapp, qtbot, monkeypatch):
    bus = Channel()
    monkeypatch.setattr(controls.qconfig, "themeChanged", bus)
    host = QWidget()
    qtbot.addWidget(host)
    live = [controls.TransparentToolButton(host) for _ in range(120)]
    samples = []
    for _ in range(3):
        start = perf_counter()
        for _ in range(50):
            page = QWidget()
            for _ in range(100):
                controls.TransparentToolButton(page)
            page.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        built = perf_counter()
        size = len(bus._listeners)
        bus.emit(controls.qconfig.theme)
        samples.append(((built - start) * 1000, size, (perf_counter() - built) * 1000))
        assert len(bus._listeners) == len(live)
    print("五千按钮创建释放 ms / 通知前订阅数 / 通知 ms", [round(median(v), 3) for v in zip(*samples)])
