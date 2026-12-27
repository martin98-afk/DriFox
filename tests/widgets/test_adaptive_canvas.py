"""首屏原图交接、跨卡差分解码与流式分离的边界。"""

from types import SimpleNamespace
from weakref import ref

from PyQt5.QtCore import QSize
from PyQt5.QtGui import QImage
from PyQt5.QtWidgets import QScrollArea, QWidget
import pytest

from plugins.qt_frontend.widgets.history_frame import HistoryFrame
from plugins.qt_frontend.widgets.servo_canvas import CanvasVisibility, _SNAPSHOTS
from plugins.qt_frontend.widgets.servo_features import history_frames_enabled
from plugins.qt_frontend.widgets.session_scene import SessionScene


@pytest.mark.parametrize("override,stage17,stage18,expected", [
    ("", None, None, True),
    ("external", None, None, False),
    ("external", None, "1", True),
    ("external", "1", None, True),
    ("", "0", "1", False),
])
def test_local_features(monkeypatch, override, stage17, stage18, expected):
    for name, value in (("DRIFOX_SERVO_HOST", override), ("DRIFOX_STAGE17", stage17), ("DRIFOX_STAGE18", stage18)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    assert history_frames_enabled() is expected


@pytest.fixture
def area(qtbot):
    viewport = QScrollArea()
    qtbot.addWidget(viewport)
    viewport.resize(360, 240)
    body = QWidget()
    body.resize(320, 1800)
    viewport.setWidget(body)
    viewport.show()
    return viewport


def parked_page(body, y, color):
    view = QWidget(body)
    view.setGeometry(0, y, 250, 320)
    view.show()
    view._adaptive_rows = view._sparse_canvas = view._incremental_canvas = True
    view._frame_budget = view._compact_canvas = view._frames_paused = True
    view._is_js_ready = False
    view._shared_canvas = True
    view._image = QImage()
    ratio = view.devicePixelRatioF()
    image = QImage(view.size() * ratio, QImage.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(ratio)
    image.fill(0xFF667788)
    image.setPixel(4, 1, color)
    control = view.control = CanvasVisibility(view)
    control.attach()
    control._parked = True
    control._frozen = HistoryFrame(image, None, replay=True, incremental=True)
    _SNAPSHOTS[control] = len(control._frozen.data)
    return view, image


@pytest.mark.parametrize("case", ["match", "visible", "modified", "resize", "style", "other_area"])
def test_transfer_only_verified_originals(area, case, qtbot):
    first, source = parked_page(area.widget(), 790, 0xFF003311)
    first.control.thaw(first)
    watch = first.control._scroll
    assert first._image == source
    target = area.widget()
    if case == "other_area":
        second_area = QScrollArea()
        qtbot.addWidget(second_area)
        target = QWidget()
        second_area.setWidget(target)
        second_area.show()
    second, expected = parked_page(target, 0, 0xFF0011FF)
    if case == "visible":
        first.move(0, 85)
    if case == "modified":
        first._image.setPixel(2, 200, 0xFFFFFFFF)
    if case == "resize":
        first.resize(QSize(first.width() - 3, first.height()))
    if case == "style":
        first.control._decoded[1].style = None
    held = first._image
    original = held.copy()
    second.control.thaw(second)
    assert held == original and second._image == expected and second._image != source
    assert first._image.isNull() == (case == "match")
    assert watch.reused_images == int(case == "match")
    if case == "match":
        assert 0 < watch.reused_bytes < source.sizeInBytes()
        assert _SNAPSHOTS[first.control] == len(first.control._frozen.data)
        first.control.thaw(first)
        assert first._image == source and second._image == expected
    for v in (first, second):
        v.control.detach()


def test_close_opening_ignores_stale_or_waiting_gate(area):
    view, _ = parked_page(area.widget(), 900, 0xFF003311)
    watch = view.control._scroll
    gate = QWidget()
    gate.session_id = "当前"
    gate.is_waiting = True
    watch._opening = (ref(gate), gate.session_id)
    watch._mixed_rows = 448
    watch.close_opening(gate)
    assert watch._mixed_rows == 448
    gate.is_waiting = False
    gate.session_id = "已切换"
    watch.close_opening(gate)
    assert watch._mixed_rows == 448
    gate.session_id = "当前"
    watch.close_opening(gate)
    assert not watch._mixed_rows and not hasattr(watch, "_opening")
    view.control.detach()


def test_separate_only_after_replay(area, monkeypatch):
    chat = QWidget(area)
    body = chat.chat_container = area.widget()
    chat.chat_scroll_area = area
    body._session_replay = body._servo_paired_surface = True
    scene = SessionScene(chat)
    scene.store.items[1] = object()
    monkeypatch.setenv("DRIFOX_STAGE17", "1")
    monkeypatch.delenv("DRIFOX_SEPARATE_STREAM", raising=False)
    requests = []
    card = SimpleNamespace(viewer=None)
    card.ensure_rendered = lambda: requests.append(card.__dict__.get("_separate_stream", False))
    scene.render_stream(card)
    body._adaptive_rows = True
    scene.render_stream(card)
    scene.hits = 1
    scene.render_stream(card)
    monkeypatch.setenv("DRIFOX_SEPARATE_STREAM", "0")
    scene.render_stream(card)
    assert requests == [False, False, True, False]
