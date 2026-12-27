"""离屏测量设置卡片往返与共享帧换代，不把事件循环等待算进同步耗时。"""

import mmap
import sys
import time
from statistics import median

import pytest
from PyQt5.QtCore import QProcess
from PyQt5.QtWidgets import QLabel

from plugins.qt_frontend.qt import ExpandSettingCard
from plugins.qt_frontend.widgets.cards.settings.expand_height_mixin import DynamicHeightExpandCardMixin

pytestmark = pytest.mark.perf


def _measure(action):
    samples = []
    for _ in range(24):
        start = time.perf_counter_ns()
        action()
        samples.append((time.perf_counter_ns() - start) / 1e6)
    return median(samples[4:]), sorted(samples[4:])[-2]


def test_expand_many_settings(qtbot, qapp, monkeypatch):
    from plugins.qt_frontend.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)

    class Card(DynamicHeightExpandCardMixin, ExpandSettingCard):
        pass

    card = Card(None, "插件设置", "可用工具")
    qtbot.addWidget(card)
    card.resize(680, card.height())
    for i in range(120):
        card.viewLayout.addWidget(QLabel(f"工具 {i}"))
    card.show()
    qapp.processEvents()

    def cycle():
        for state in (True, False):
            card.setExpand(state)
            animation = card._expand_height_ani
            animation.setCurrentTime(animation.duration())

    print("120 行设置展开收起 P50/P95 ms", _measure(cycle))
    assert card.view.isHidden() and card.height() == card.card.height()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS 共享帧")
def test_frame_map_churn(qtbot, monkeypatch):
    from plugins.qt_frontend.widgets import servo_view

    view = servo_view.ServoView()
    qtbot.addWidget(view)
    monkeypatch.setattr(view._process, "state", lambda: QProcess.Running)
    monkeypatch.setattr(view, "_send", lambda *args, **kwargs: None)

    def cycle():
        for kb in (15, 140, 4425, 0):
            view._resize_frame_mapping(kb * 1024)

    with monkeypatch.context() as legacy:
        legacy.setattr(servo_view, "_map_frame_file", lambda fd, size: mmap.mmap(fd, size, access=mmap.ACCESS_READ))
        print("Python 映射连续换代 P50/P95 ms", _measure(cycle))
    print("Qt 映射连续换代 P50/P95 ms", _measure(cycle))
    assert not view._frame_capacity and view._frame_mapping is None
