# -*- coding: utf-8 -*-
"""WorkbenchStartPage 隐藏超时释放 Servo 视图（插件宿主空闲退出）回归测试。"""

import os
import sys

sys.path.insert(0, ".")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtGui import QHideEvent, QShowEvent  # noqa: E402
from PyQt5.QtWidgets import QWidget  # noqa: E402

from plugins.qt_frontend.widgets import workbench_start_page as page_mod  # noqa: E402
from plugins.qt_frontend.widgets.workbench_start_page import WorkbenchStartPage  # noqa: E402


class _FakeView(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.deleted = False

    def deleteLater(self):
        self.deleted = True


class _FakeObject:
    def __init__(self):
        self.deleted = False

    def deleteLater(self):
        self.deleted = True


def _make_page():
    page = WorkbenchStartPage()
    view = _FakeView(page)
    channel = _FakeObject()
    bridge = _FakeObject()
    page._view = view
    page._channel = channel
    page._bridge = bridge
    page._ready = True
    page._push_pending = True
    return page, view, channel, bridge


def test_hide_starts_release_timer_and_release_drops_view(qapp):
    page, view, channel, bridge = _make_page()
    page.hideEvent(QHideEvent())
    assert page._idle_release_timer.isActive()
    assert page._idle_release_timer.interval() == page_mod._IDLE_RELEASE_MS
    page._release_view()
    assert page._view is None
    assert page._channel is None and page._bridge is None
    assert not page._ready and not page._push_pending
    assert view.deleted and channel.deleted and bridge.deleted
    page.deleteLater()


def test_show_stops_timer_and_rebuilds_view(qapp, monkeypatch):
    page, _view, *_ = _make_page()
    rebuilt = []
    monkeypatch.setattr(page, "_ensure_view", lambda: rebuilt.append(1))
    page.hideEvent(QHideEvent())
    assert page._idle_release_timer.isActive()
    page.showEvent(QShowEvent())
    assert not page._idle_release_timer.isActive()
    assert rebuilt == [1]
    page.deleteLater()


def test_release_without_view_is_noop(qapp):
    page = WorkbenchStartPage()
    page.hideEvent(QHideEvent())
    assert not page._idle_release_timer.isActive()
    page._release_view()
    assert page._view is None
    page.deleteLater()
