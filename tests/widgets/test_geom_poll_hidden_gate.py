# -*- coding: utf-8 -*-
"""T-022 回归：几何轮询在卡片不可见时立即停。

真实方法 `_poll_body_geometry` / `_request_body_geometry` 绑定到轻量 QWidget 宿主上
验证（不构造 WebEngine 页面）；`hideEvent` / `showEvent` 的停/启因含 `super()` 无法
外绑，用源码断言防回退 + 兜底路径实测。

覆盖：
1. hideEvent 源码含立即停表（防回退）
2. showEvent 源码含按条件重启（防回退）
3. 隐藏期 `_poll_body_geometry` 兜底停表且不派 JS
4. 隐藏期 `_request_body_geometry` 早退（runJavaScript 0 次）
5. 可见时正常递增计数并派 JS
6. 20 次上限 / 几何已有效时停表
7. 20 个 view 全部隐藏后 timer 1s 内归零（兜底路径，远小于 3s 验收线）
"""
import inspect
import sys
from pathlib import Path

import pytest
from PyQt5.QtCore import QTimer
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QWidget

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.widgets.card_viewers import CodeWebViewer


class _FakePage:
    def __init__(self):
        self.js_calls = 0

    def runJavaScript(self, js, callback=None):
        self.js_calls += 1


class _FakeViewer(QWidget):
    """最小宿主：只提供两个被测方法依赖的属性。"""

    _poll_body_geometry = CodeWebViewer._poll_body_geometry
    _request_body_geometry = CodeWebViewer._request_body_geometry

    def __init__(self):
        super().__init__()
        self._geom_cycle = object()
        self._geom_poll_count = 0
        self._body_geom_valid = False
        self._geom_poll_timer = QTimer(self)
        self._geom_poll_timer.setInterval(300)
        self._geom_poll_timer.timeout.connect(self._poll_body_geometry)
        self._fake_page = _FakePage()

    def page(self):
        return self._fake_page


@pytest.fixture(scope="module")
def _qapp():
    return QApplication.instance() or QApplication(sys.argv)


@pytest.fixture
def viewer(_qapp):
    v = _FakeViewer()
    v.show()
    _qapp.processEvents()
    yield v
    v.close()


def test_hide_event_stops_timer_source():
    src = inspect.getsource(CodeWebViewer.hideEvent)
    assert "_geom_poll_timer.stop()" in src, "hideEvent 必须立即停几何轮询"


def test_show_event_restarts_condition_source():
    src = inspect.getsource(CodeWebViewer.showEvent)
    assert "_geom_poll_timer.start()" in src, "showEvent 必须按条件重启几何轮询"
    assert "not self._body_geom_valid" in src
    assert "self._geom_poll_count <= 20" in src


def test_poll_while_hidden_stops_and_skips_js(viewer):
    viewer.hide()
    viewer._geom_poll_timer.start()

    viewer._poll_body_geometry()

    assert not viewer._geom_poll_timer.isActive()
    assert viewer._fake_page.js_calls == 0, "隐藏期不得派几何 JS"


def test_request_skips_when_hidden(viewer):
    viewer.hide()

    viewer._request_body_geometry()

    assert viewer._fake_page.js_calls == 0


def test_poll_increments_count_when_visible(viewer):
    viewer._geom_poll_timer.start()

    viewer._poll_body_geometry()

    assert viewer._geom_poll_count == 1
    assert viewer._fake_page.js_calls == 1


def test_poll_stops_at_limit(viewer):
    viewer._geom_poll_count = 20
    viewer._geom_poll_timer.start()

    viewer._poll_body_geometry()

    assert viewer._geom_poll_count == 21
    assert not viewer._geom_poll_timer.isActive()
    assert viewer._fake_page.js_calls == 0


def test_poll_stops_when_geom_valid(viewer):
    viewer._body_geom_valid = True
    viewer._geom_poll_timer.start()

    viewer._poll_body_geometry()

    assert not viewer._geom_poll_timer.isActive()
    assert viewer._fake_page.js_calls == 0


def test_twenty_viewers_timers_stop_within_1s(_qapp):
    host = QWidget()
    host.show()
    viewers = []
    for _ in range(20):
        v = _FakeViewer()
        v.setParent(host)
        v.show()
        v._geom_poll_timer.start()
        viewers.append(v)
    _qapp.processEvents()
    assert sum(1 for v in viewers if v._geom_poll_timer.isActive()) == 20

    for v in viewers:
        v.hide()
    _qapp.processEvents()
    QTest.qWait(1000)  # 300ms 一拍，1s 足够触发兜底停表

    active = sum(1 for v in viewers if v._geom_poll_timer.isActive())
    assert active == 0, f"隐藏 1s 后仍有 {active} 个 timer active"
    assert sum(v._geom_poll_count for v in viewers) <= 20, "隐藏期不应持续递增计数"
    host.close()
