"""同一设置卡的订阅一起释放，保留其余窗口的变更通知。"""

from types import SimpleNamespace

from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtWidgets import QWidget

from plugins.foundation.infra.dispatch import Channel
from plugins.qt_frontend.dispatch import watch_setting


class _Panel(QWidget):
    def __init__(self):
        super().__init__()
        self.changes = []

    def changed(self, item):
        self.changes.append(item)


def test_close_panel_cleans_all_channels_once(qtbot):
    items = [SimpleNamespace(valueChanged=Channel()) for _ in range(64)]
    panel, other = _Panel(), _Panel()
    qtbot.addWidget(other)
    baseline = panel.receivers(panel.destroyed)
    for item in items:
        watch_setting(item, panel.changed)
        item.valueChanged.emit("new")
    connections = panel.receivers(panel.destroyed) - baseline
    assert panel.changes == items
    watch_setting(items[0], other.changed)
    panel.deleteLater()
    QCoreApplication.sendPostedEvents(panel, QEvent.DeferredDelete)
    assert not any(item.valueChanged.has_listeners() for item in items[1:])
    items[0].valueChanged.emit("next")
    assert other.changes == [items[0]]
    assert connections == 1
