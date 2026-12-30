# -*- coding: utf-8 -*-
"""几何轮询回归：T-022 不可见即停 + T-041 首轮快速探测。

真实方法绑定到轻量 QWidget 宿主上验证（不构造 WebEngine 页面）；`hideEvent` /
`showEvent` / `_on_js_ready` 含 `super()` 或重依赖无法外绑，用源码断言防回退。

T-022 覆盖：
1. hideEvent 源码含立即停表（防回退）
2. showEvent 源码含按条件重启（防回退）
3. 隐藏期 `_poll_body_geometry` 兜底停表且不派 JS
4. 隐藏期 `_request_body_geometry` 早退（runJavaScript 0 次）
5. 可见时正常递增计数并派 JS
6. 20 次上限 / 几何已有效时停表
7. 20 个 view 全部隐藏后 timer 1s 内归零（兜底路径，远小于 3s 验收线）

T-041 覆盖（首轮 50ms / 前 12 拍 40ms / 就绪即拉）：
8. `__init__` 初始间隔 50ms（source）
9. `_poll_body_geometry` 前 12 拍 40ms、第 13 拍起回退 300ms
10. 空 / 字段不足 / 非数字 payload → 缩短到 50ms 重试；count>20 不再改
11. `resume_geometry_after_reuse` 重置为 50ms 并启动
12. `_restore_zoom` 成功且可见/未有效/有 cycle 时立即拉一次（含三条负路径）
13. `showEvent` 含 50ms 重置 + `_document_loaded` 立即拉（source）
14. `_on_js_ready` 含就绪即拉（source）
"""
import inspect
import sys
from pathlib import Path

import pytest
from PyQt5.QtCore import QTimer
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QWidget

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer


class _FakePage:
    def __init__(self):
        self.js_calls = 0
        self._last_card_reading = False

    def runJavaScript(self, js, callback=None):
        self.js_calls += 1


class _FakeViewer(QWidget):
    """最小宿主：只提供被测方法依赖的属性（T-022 门控 + T-041 快速探测）。"""

    _poll_body_geometry = CodeWebViewer._poll_body_geometry
    _request_body_geometry = CodeWebViewer._request_body_geometry
    _restore_zoom = CodeWebViewer._restore_zoom
    _on_geom_poll_result = CodeWebViewer._on_geom_poll_result
    resume_geometry_after_reuse = CodeWebViewer.resume_geometry_after_reuse

    def __init__(self):
        super().__init__()
        self._geom_cycle = object()
        self._geom_poll_count = 0
        self._body_geom_valid = False
        self._geom_poll_timer = QTimer(self)
        # 默认 300ms（T-041 前的稳态间隔）：新增用例必须显式重置，
        # 否则会把「未改动」误判成「已回退到 300ms」。
        self._geom_poll_timer.setInterval(300)
        self._geom_poll_timer.timeout.connect(self._poll_body_geometry)
        self._fake_page = _FakePage()
        # T-041 桩：_restore_zoom / _on_geom_poll_result 依赖
        self._document_loaded = True
        self._is_js_ready = False
        self._geom_pending = None
        self._zoom = 1
        self.zoomPage = lambda z: None
        self._on_body_geometry_reported = lambda *a: None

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



# ── T-041：首轮快速探测（50ms / 前 12 拍 40ms / 就绪即拉）──


def test_init_interval_is_50ms_source():
    """构造期初始间隔必须是 50ms（T-041 前为 300ms）。"""
    src = inspect.getsource(CodeWebViewer.__init__)
    assert "_geom_poll_timer.setInterval(50)" in src


def test_poll_uses_40ms_then_300ms(viewer):
    """前 12 拍 40ms，第 13 拍起回退 300ms（边界按 count 判定）。"""
    viewer._geom_poll_timer.setInterval(300)

    viewer._poll_body_geometry()
    assert viewer._geom_poll_count == 1
    assert viewer._geom_poll_timer.interval() == 40, "首拍后应进入 40ms 快速网格"

    viewer._geom_poll_count = 11
    viewer._poll_body_geometry()
    assert viewer._geom_poll_count == 12
    assert viewer._geom_poll_timer.interval() == 40, "count=12 仍属前 12 拍"

    viewer._geom_poll_count = 12
    viewer._poll_body_geometry()
    assert viewer._geom_poll_count == 13
    assert viewer._geom_poll_timer.interval() == 300, "第 13 拍起回退 300ms 稳态"


@pytest.mark.parametrize("payload", ["", "1|2", "a|b|c"])
def test_geom_poll_result_retries_fast_on_bad_payload(viewer, payload):
    """空 / 字段不足 / 非数字三种 payload 都要缩短到 50ms 重试。"""
    viewer._geom_poll_count = 5
    viewer._geom_poll_timer.setInterval(300)

    viewer._on_geom_poll_result(payload)

    assert viewer._geom_poll_timer.interval() == 50


def test_geom_poll_result_no_retry_after_limit(viewer):
    """count>20 时不再改间隔（避免超上限后仍高频重试）。"""
    viewer._geom_poll_count = 21
    viewer._geom_poll_timer.setInterval(300)

    viewer._on_geom_poll_result("")

    assert viewer._geom_poll_timer.interval() == 300


def test_resume_geometry_after_reuse_sets_50ms(viewer):
    """复用后首轮仍走 50ms 快速探测并启动。"""
    viewer._geom_poll_timer.setInterval(300)

    viewer.resume_geometry_after_reuse()

    assert viewer._geom_poll_timer.interval() == 50
    assert viewer._geom_poll_timer.isActive()


def test_restore_zoom_immediate_read(viewer):
    """loadFinished 成功且可见/未有效/有 cycle → 立即拉一次几何。"""
    viewer._restore_zoom(True)
    assert viewer._fake_page.js_calls == 1
    assert viewer._document_loaded is True


def test_restore_zoom_skips_when_not_ok(viewer):
    viewer._restore_zoom(False)
    assert viewer._fake_page.js_calls == 0


def test_restore_zoom_skips_when_hidden(viewer):
    viewer.hide()
    viewer._restore_zoom(True)
    assert viewer._fake_page.js_calls == 0


def test_restore_zoom_skips_when_valid(viewer):
    viewer._body_geom_valid = True
    viewer._restore_zoom(True)
    assert viewer._fake_page.js_calls == 0


def test_show_event_interval_and_immediate_read_source():
    """showEvent 必须重置 50ms，并在文档已加载时立即拉一次。"""
    src = inspect.getsource(CodeWebViewer.showEvent)
    assert "_geom_poll_timer.setInterval(50)" in src
    assert "if self._document_loaded:" in src
    assert "_request_body_geometry()" in src


def test_js_ready_requests_geometry_source():
    """页面就绪（_on_js_ready）时也要就绪即拉，不等 50ms 首拍。"""
    src = inspect.getsource(CodeWebViewer._on_js_ready)
    assert "not self._body_geom_valid" in src
    assert "_request_body_geometry()" in src


@pytest.mark.parametrize("signal", ["loadFinished", "contentReady"])
def test_cold_host_waits_for_document_then_resumes_polling(viewer, signal):
    viewer._document_loaded = False
    viewer._geom_poll_timer.start()
    viewer._poll_body_geometry()
    viewer._request_body_geometry()
    assert viewer._fake_page.js_calls == viewer._geom_poll_count == 0
    assert not viewer._geom_poll_timer.isActive()

    if signal == "loadFinished":
        viewer._restore_zoom(True)
    else:
        viewer._is_js_ready = True
        viewer._request_body_geometry()
    assert viewer._fake_page.js_calls == 1
    assert viewer._geom_poll_timer.isActive()


def test_geometry_coalesces_until_reply_or_timeout(viewer, monkeypatch):
    callbacks = []
    viewer._fake_page.runJavaScript = lambda js, cb: callbacks.append(cb)
    results = []
    viewer._on_geom_poll_result = results.append
    clock = [1.0]
    monkeypatch.setattr("plugins.qt_frontend.widgets.card_viewers.time.monotonic", lambda: clock[0])
    viewer._restore_zoom(True)
    viewer._request_body_geometry()
    viewer._poll_body_geometry()
    assert len(callbacks) == 1
    clock[0] += 2.01
    viewer._poll_body_geometry()
    assert len(callbacks) == 2
    callbacks[0]("40|0|40|0")
    viewer._request_body_geometry()
    assert len(callbacks) == 2
    callbacks[1]("900|50|400|0")
    assert results == ["900|50|400|0"]
    viewer._request_body_geometry()
    assert len(callbacks) == 3
