"""首屏期限、原图交接、提前解码和跨平台共享帧协议的边界。"""

import struct
from types import SimpleNamespace
from weakref import ref

from PyQt5.QtCore import QEvent
from PyQt5.QtWidgets import QWidget
import pytest

from plugins.qt_frontend.widgets.servo_canvas import _SNAPSHOTS
from plugins.qt_frontend.widgets.servo_view import ServoView, _decode_frame_notice
from tests.widgets.test_adaptive_canvas import area, parked_page  # noqa: F401
from tests.widgets.test_history_first_paint import _Host, _make_gate, _state, clock  # noqa: F401


@pytest.mark.parametrize("pixels,dense,quad", [(1200, True, True), (2000, True, False), (3400, False, False)])
def test_visible_area_limits_packing(area, pixels, dense, quad):
    area.resize(360, round(pixels / area.devicePixelRatioF()))
    view = QWidget(area.widget())
    view._dense_canvas = view._quad_requested = True
    assert ServoView._fit_canvas_to_viewport(view) is dense
    assert view._quad_requested is quad
    area.resize(360, 240)
    assert ServoView._fit_canvas_to_viewport(view) is dense
    assert view._quad_requested is quad


def test_binary_notice_keeps_full_generation():
    payload = struct.pack("<4sQQ8I", b"\0DF1", 2**56 + 2, 2**64 - 1, 16000, 16000, 75, 120, 35, 13000, 256000000, 1)
    assert _decode_frame_notice(payload) == dict(
        event="frame", generation=2**56 + 2, band_token=2**64 - 1, width=16000, height=16000,
        first_row=75, end_row=120, first_col=35, end_col=13000, read_pixels=256000000, native_rows=True, canvas=True,
    )
    for bad in (payload[:-1], payload + b" ", b"\0DF2" + payload[4:]):
        with pytest.raises(ValueError):
            _decode_frame_notice(bad)


@pytest.mark.parametrize("index,value", [(0, 0), (1, 16001), (2, 12), (3, 101), (4, 36), (5, 101), (6, 10001), (7, 2)])
def test_bad_notice(index, value):
    fields = [100, 100, 1, 12, 4, 36, 300, 0]
    fields[index] = value
    with pytest.raises(ValueError):
        _decode_frame_notice(struct.pack("<4sQQ8I", b"\0DF1", 1, 1, *fields))


@pytest.mark.parametrize("action", ["timeout", "away", "new", "ready"])
def test_opening_deadline(qtbot, clock, action):
    host = _Host()
    gate = _make_gate(qtbot, host)
    host.state = dict(_state(pending=1), opening_pending=True, opening_ready=False)
    gate.begin("s1")
    for _ in range(24):
        clock.advance_ms(75)
        gate._tick()
    assert gate.is_waiting and not host.reveals
    if action == "away":
        host.state["away"] = True
        gate._tick()
        assert host.reveals == [False]
    elif action == "new":
        host.state = _state(session_id="s2", pending=1)
        gate.begin("s2")
        clock.advance_ms(1510)
        gate._tick()
    elif action == "ready":
        host.state["opening_ready"] = True
        gate._tick()
        assert gate.is_waiting
        host.state = _state()
        for _ in range(4):
            if gate.is_waiting:
                clock.advance_ms(100)
                gate._tick()
    else:
        clock.advance_ms(1210)
        gate._tick()
    assert not gate.is_waiting and len(host.reveals) == 1


@pytest.mark.parametrize("reason", ["focus", "release", "chart", "link", "selection", "resize", "generation", "other"])
def test_plain_history_pause_keeps_original(area, reason):
    body = area.widget()
    view, image = parked_page(body, 0, 0xFF112233)
    control = view.control
    _SNAPSHOTS.pop(control)
    control._frozen = None
    control._parked = view._frames_paused = False
    card = QWidget(body)
    card._source_message = dict(role="assistant", content="https://example.org" if reason == "link" else "正文")
    card.is_layout_height_settled = lambda: True
    control._card = ref(card)
    active = QWidget(body)
    active._process = view._process = object()
    if reason == "other":
        active._process = object()
    view._image = image
    view._scene_rows = view._paired_surface = view._history_frame_verified = view._is_js_ready = True
    view._paint_y = view._image_y = 0
    view._band_pending = view._resize_preview = None
    view._has_charts = reason == "chart"
    view._streaming = view._error = view._preserve_hidden_frame = False
    view._frame_generation = 2
    view._image_generation = 1 if reason == "generation" else 2
    view.setFramesPaused = lambda value: setattr(view, "_frames_paused", value)
    view._sync_visible_band = lambda: None
    view.hasFocus = view.underMouse = card.underMouse = lambda: False
    view.page = lambda: SimpleNamespace(selectedText=lambda: "文本" if reason == "selection" else "")
    assert control.lend_surface(active) == (reason in ("focus", "release", "resize"))
    if view._frames_paused:
        assert view._image is image and not view._preserve_hidden_frame
        if reason == "release":
            control.return_surface(QWidget(body))
            assert control.__dict__.get("_loan")
            control.return_surface(active)
            control._sync(settled=True)
        else:
            control.eventFilter(view, QEvent(QEvent.Resize if reason == "resize" else QEvent.FocusIn))
    assert not control.__dict__.get("_loan") and not view._frames_paused and view._image is image
    control.detach()


@pytest.mark.parametrize("spare", [True, False])
def test_lead_borrows_only_offscreen_buffer(area, spare):
    body = area.widget()
    source, _ = parked_page(body, 1250 if spare else 0, 0xFF112233)
    source.control.thaw(source)
    watch = source.control._scroll
    assert source.control in watch.decoded
    view, original = parked_page(body, 600, 0xFF654321)
    view._has_charts = view._streaming = False
    view._scene_rows = True
    view._canvas_visibility = view.control
    watch.enable_lead()
    watch._row = 650
    watch._direction = True
    watch._idle.start(90)
    watch._prepare_edge()
    assert watch.prepared_images == int(spare)
    assert source._image.isNull() == spare
    if spare:
        assert view._image == original and source.control not in watch.decoded
    else:
        assert view._image.isNull() and view.control._frozen
    watch._predict(body, area.viewport().height())
    assert watch._edge is None and not watch._lead.isActive()
    source.control.detach()
    view.control.detach()
    assert not watch.decoded
