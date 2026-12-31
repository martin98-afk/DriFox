"""Servo 消息卡滚轮归属与几何回报。"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PyQt5.QtCore import QPoint, QPointF, Qt
from PyQt5.QtGui import QWheelEvent
from PyQt5.QtWidgets import QApplication, QWidget

from tests.widgets.card_skeleton_source import skeleton_source

QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)


@pytest.fixture()
def viewer(qtbot):
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

    try:
        v = CodeWebViewer()
    except Exception as e:  # noqa: BLE001 - 无 WebEngine 环境直接跳过
        pytest.skip(f"CodeWebViewer 不可用: {e}")
    qtbot.addWidget(v)
    return v


def _wheel(dy: int) -> QWheelEvent:
    return QWheelEvent(
        QPointF(20, 20),
        QPointF(20, 20),
        QPoint(0, 0),
        QPoint(0, dy),
        Qt.NoButton,
        Qt.NoModifier,
        Qt.NoScrollPhase,
        False,
    )


@pytest.mark.parametrize(("armed", "inner", "outer_receives"), [(False, True, True), (True, False, True), (True, True, False)])
def test_servo_widget_routes_wheel_once(viewer, monkeypatch, armed, inner, outer_receives):
    from plugins.qt_frontend.widgets.servo_view import ServoView
    calls = []
    monkeypatch.setattr(viewer, "_route_wheel_to_chat_area", lambda event: calls.append("outer") or True)
    monkeypatch.setattr(ServoView, "wheelEvent", lambda self, event: calls.append("inner"))
    viewer._wheel_inner_armed = armed
    viewer._on_body_geometry_reported(scroll_height=400, scroll_top=0, client_height=400)
    viewer._on_inner_scrollable_reported(inner)
    QApplication.sendEvent(viewer, _wheel(-120))
    assert calls == ["outer" if outer_receives else "inner"]


def test_wheel_belongs_to_outer_unit(viewer):
    """兜底判据纯逻辑：只有"内外都滚不动"才归外层。"""
    # body 溢出 → 卡内的事，外层别碰
    viewer._on_body_geometry_reported(1200, 0, 400)
    viewer._on_inner_scrollable_reported(True)
    assert viewer._wheel_belongs_to_outer(-120) is False
    # body 不溢出 + 内层可滚 → 折叠框的事，外层别碰
    viewer._on_body_geometry_reported(400, 0, 400)
    viewer._on_inner_scrollable_reported(True)
    assert viewer._wheel_belongs_to_outer(-120) is False
    # body 不溢出 + 内层不可滚 → 外层
    viewer._on_inner_scrollable_reported(False)
    assert viewer._wheel_belongs_to_outer(-120) is True
    # 内层未知 → 保守放行
    viewer._on_inner_scrollable_reported(None)
    assert viewer._wheel_belongs_to_outer(-120) is False
    # 几何未回传 → 保守放行
    viewer._body_geom_valid = False
    viewer._on_inner_scrollable_reported(False)
    assert viewer._wheel_belongs_to_outer(-120) is False


def test_inner_scrollable_reset_on_reuse(viewer):
    """viewer 复用必须清空内层可滚缓存，否则上张卡的状态污染下一张。"""
    viewer._on_inner_scrollable_reported(True)
    viewer._on_body_geometry_reported(400, 0, 400)
    viewer.reset_for_reuse()
    assert viewer._inner_scrollable is None
    assert viewer._body_geom_valid is False


def test_geometry_from_returned_page_cannot_set_new_wheel_bounds(viewer, monkeypatch):
    # [T-022] 几何请求现在要求可见（隐藏期不派 JS）；本用例只验「复用后旧回调
    # 不得写新卡几何」，与可见性无关，故把 isVisible 打桩为 True。
    monkeypatch.setattr(viewer, "isVisible", lambda: True)
    callbacks = []
    page = viewer.page()
    monkeypatch.setattr(page, "runJavaScript", lambda script, *cb: callbacks.extend(cb))
    viewer._document_loaded = True
    viewer._request_body_geometry()
    (old_result,) = callbacks
    viewer._wheel_inner_armed = True
    viewer._on_card_reading_changed(True)
    viewer.reset_for_reuse()
    assert not viewer._geom_poll_timer.isActive()
    page.javaScriptConsoleMessage(0, "pywebview_height:1200|300|400|1|4567|1", 0, "")
    assert not viewer._body_geom_valid and viewer._inner_scrollable is None
    assert not viewer._wheel_inner_armed and not viewer._user_reading_inside

    viewer.resume_geometry_after_reuse()
    assert viewer._geom_poll_timer.isActive()
    old_result("1200|300|400|1")
    assert not viewer._body_geom_valid and viewer._inner_scrollable is None
    viewer._poll_body_geometry()
    callbacks[-1]("900|50|400|0")
    assert viewer._inner_scroll_range() == (50, 500)
    assert not viewer._geom_poll_timer.isActive()


def test_page_freeze_only_checks_the_last_hide(viewer, qtbot, monkeypatch):
    calls = []
    viewer._streaming = False
    monkeypatch.setattr(viewer, "_freeze_page_if_hidden", lambda: calls.append(viewer.isVisible()))
    monkeypatch.setattr(viewer, "_PAGE_FREEZE_DELAY_MS", 100)
    viewer.show()
    for _ in range(4):
        viewer.hide()
        assert viewer._page_freeze_timer.isActive()
        viewer.show()
        assert not viewer._page_freeze_timer.isActive()
    viewer.hide()
    qtbot.waitUntil(lambda: bool(calls))
    assert calls == [False]
    viewer.show()
    viewer._streaming = True
    viewer.hide()
    assert not viewer._page_freeze_timer.isActive()


def test_height_payload_parses_inner_scrollable_field():
    """[WHEEL-ARM] 第 6 字段解析：'1'/'0'/缺失 三态。"""
    from plugins.qt_frontend.widgets.card_viewers import _parse_height_payload

    # 新骨架：6 字段齐全
    assert _parse_height_payload("400|0|400|1|123|1")[5] is True
    assert _parse_height_payload("400|0|400|1|123|0")[5] is False
    # 旧骨架：只到第 5 字段 → None（Python 侧按"可能可滚"放行）
    assert _parse_height_payload("400|0|400|1|123")[5] is None
    # 更旧骨架：仅高度 → None
    assert _parse_height_payload("400")[5] is None
    # 第 6 字段非 0/1 → None
    assert _parse_height_payload("400|0|400|1|123|2")[5] is None


def test_inner_scrollable_signal_wired(qtbot):
    """第六字段必须触发信号并更新滚轮归属，避免折叠框的滚轮被外层抢走。"""
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

    viewer = CodeWebViewer()
    qtbot.addWidget(viewer)
    page = viewer.page()
    reports = []
    page.bodyInnerScrollableChanged.connect(reports.append)
    for inner in (True, False):
        page.javaScriptConsoleMessage(0, f"pywebview_height:400|0|400|0|123|{int(inner)}", 1, "")
        assert viewer._inner_scrollable is inner
        assert viewer._wheel_belongs_to_outer(-120) is (not inner)
    assert reports == [True, False]
    assert "+ '|' + _ins" in skeleton_source(), "reportHeight 必须携带内层可滚字段"


def test_message_card_trackpad_scroll_does_not_send_pinch_or_zoom(viewer, monkeypatch):
    from PyQt5.QtCore import QEvent
    from PyQt5.QtGui import QNativeGestureEvent, QTouchDevice, QTouchEvent

    point = QPointF(30, 30)
    device = QTouchDevice()
    device.setType(QTouchDevice.TouchPad)
    commands = []
    monkeypatch.setattr(viewer, "_send_pointer", lambda cmd, pos, **kw: commands.append((cmd, kw)))
    viewer.controlWheel.connect(lambda *args: commands.append(("zoom", args)))
    viewer.set_full_card_height(True)
    monkeypatch.setattr(
        viewer, "_route_wheel_to_chat_area", lambda e: commands.append(("scroll", e.pixelDelta().y())) or True
    )

    class TwoFingers(QTouchEvent):
        def touchPoints(self):
            return [
                SimpleNamespace(state=lambda: Qt.TouchPointPressed, id=lambda i=i: i, pos=lambda: point) for i in (1, 2)
            ]

    viewer.event(TwoFingers(QEvent.TouchBegin, device))
    viewer.event(QTouchEvent(QEvent.TouchEnd, device))
    assert commands == []
    for delta in (20, -20):
        for modifiers in (Qt.NoModifier, Qt.ControlModifier):
            event = QWheelEvent(
                point, point, QPoint(0, delta), QPoint(), Qt.NoButton, modifiers, Qt.ScrollUpdate, False
            )
            QApplication.sendEvent(viewer, event)
    assert commands == [("scroll", 20), ("scroll", -20)]
    for gesture in (Qt.ZoomNativeGesture, Qt.SmartZoomNativeGesture):
        event = QNativeGestureEvent(gesture, device, point, point, point, 0.25, 0, 0)
        assert viewer.event(event) and event.isAccepted()


def test_chat_script_only_requests_results_for_callbacks(viewer, monkeypatch):
    import os

    assert viewer._silent_scripts == (os.name == "nt")
    monkeypatch.setattr(viewer, "_silent_scripts", True)
    commands = []
    monkeypatch.setattr(viewer, "_send", lambda cmd, **fields: commands.append((cmd, fields)))
    monkeypatch.setattr(viewer, "_request", lambda cmd, cb, **fields: commands.append((cmd, cb, fields)))
    callback = MagicMock()
    viewer.page().runJavaScript("paint()")
    viewer.page().runJavaScript("measure()", callback)
    assert commands == [
        ("evaluate", {"id": 0, "script": "paint()", "silent": True}),
        ("evaluate", callback, {"script": "measure()"}),
    ]


def test_live_scroll_report_wins_over_delayed_geometry(viewer, monkeypatch):
    callbacks = []
    viewer._document_loaded = True
    monkeypatch.setattr(viewer, "isVisible", lambda: True)
    monkeypatch.setattr(viewer.page(), "runJavaScript", lambda js, cb: callbacks.append(cb))
    viewer._request_body_geometry()
    viewer._on_body_geometry_reported(900, 250, 400)
    viewer._on_inner_scrollable_reported(True)
    callbacks[0]("900|0|400|0")
    assert viewer._inner_scroll_range() == (250, 500)
    assert viewer._inner_scrollable is True
