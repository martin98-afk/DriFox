"""共享画布回收时机、快照预算和复用隔离。"""

from PyQt5.QtGui import QImage
from PyQt5.QtWidgets import QScrollArea, QWidget
import pytest

from plugins.qt_frontend.widgets import servo_canvas


def test_history_batch_keeps_script_boundaries_and_flushes_before_callback():
    """复用交接只聚合无返回值的脚本，同步查询前必须先发出此前的写入。"""
    from plugins.qt_frontend.widgets.servo_view import ServoView

    view = ServoView.__new__(ServoView)
    view._frame_budget = True
    view._history_scripts = []
    calls = []
    view._send = lambda cmd, **fields: calls.append((cmd, fields))
    view._request = lambda cmd, cb, **fields: calls.append((cmd, fields))
    view.runJavaScript("reset()")
    view.runJavaScript("paint()")
    assert calls == []
    view.runJavaScript("height()", lambda _: None)
    view._finish_history_transfer()
    assert calls == [
        ("evaluate_batch", {"scripts": ["reset()", "paint()"]}),
        ("evaluate", {"script": "height()"}),
    ]
    assert "_history_scripts" not in view.__dict__


class Page(QWidget):
    _is_js_ready = True
    _shared_canvas = True
    _preserve_hidden_frame = False
    _frames_paused = False
    _band_pending = None
    _streaming = False
    _image_generation = _frame_generation = 1
    settled = False

    def is_layout_height_settled(self):
        return self.settled

    def setFramesPaused(self, pause):
        self._frames_paused = pause
        if pause and not self._preserve_hidden_frame:
            self._image = QImage()

    def _sync_visible_band(self):
        assert not self._frames_paused


@pytest.fixture
def page(qtbot):
    area = QScrollArea()
    qtbot.addWidget(area)
    area.resize(300, 240)
    body = QWidget()
    body.resize(260, 1400)
    area.setWidget(body)
    view = Page(body)
    view.setGeometry(0, 1150, 250, 160)
    view._image = QImage(
        round(view.width() * view.devicePixelRatioF()),
        round(view.height() * view.devicePixelRatioF()),
        QImage.Format_RGBA8888,
    )
    view._image.setDevicePixelRatio(view.devicePixelRatioF())
    view._image.fill(0xFF112233)
    area.show()
    control = servo_canvas.CanvasVisibility(view)
    control.attach()
    yield view, control, area.verticalScrollBar()
    control.detach()


@pytest.mark.parametrize(
    "reason", ["ok", "stale", "size", "scale", "budget", "preserve", "unverified", "band", "chart", "stream", "live"]
)
def test_adjacent_history_keeps_pixels_until_it_returns(page, monkeypatch, reason):
    view, control, bar = page
    watch = control._scroll
    view.move(0, 260)
    view._retained_handoff = view._incremental_canvas = view._paired_surface = True
    view._is_history = reason != "live"
    view._streaming = reason == "stream"
    view._has_charts = reason == "chart"
    view._paint_y = int(reason == "band")
    view._preserve_hidden_frame = reason == "preserve"
    view.settled = True
    image = view._image
    view._last_resize = (image.width() + (reason == "size"), image.height(), view.devicePixelRatioF())
    if reason == "scale":
        image.setDevicePixelRatio(view.devicePixelRatioF() + 1)
    if reason == "unverified":
        view._history_frame_verified = False
    if reason == "stale":
        view._image_generation = -1
    if reason == "budget":
        monkeypatch.setattr(servo_canvas, "_CACHE_BYTES", 0)

    watch._idle.start(90)
    watch._trim()
    assert not view._frames_paused
    watch._idle.stop()
    control._settled()
    assert view._frames_paused == (reason == "ok")
    assert control.has_snapshot() == (reason == "ok")
    if reason == "ok":
        control._sync()
        assert view._frames_paused
        bar.setValue(200)
        control._sync()
        assert view._image == image
        control._settled()
        assert not view._frames_paused and not control.has_snapshot() and view._image == image


@pytest.mark.parametrize("reason", ["ok", "stale", "budget", "chart", "stream", "old"])
def test_adjacent_compact_needs_exact_snapshot_credit(page, monkeypatch, reason):
    view, control, bar = page
    view.move(0, 260)
    view._retained_handoff = reason != "old"
    view._compact_canvas = True
    view._has_charts = reason == "chart"
    view._streaming = reason == "stream"
    view.settled = True
    if reason == "stale":
        view._image_generation = -1
    if reason == "budget":
        monkeypatch.setattr(servo_canvas, "_CACHE_BYTES", 0)
    control._settled()
    assert view._frames_paused == (reason == "ok")
    assert control.has_snapshot() == (reason == "ok")
    bar.setValue(200)
    control._settled()
    assert not view._frames_paused and not control.has_snapshot()


@pytest.mark.parametrize(
    "reason", ["ok", "stale", "budget", "preserve", "unverified", "band", "scale", "stream", "unsettled", "visible"]
)
def test_adjacent_reserved_page_parks_before_resizing(page, monkeypatch, reason):
    view, control, bar = page
    watch = control._scroll
    view.move(0, 100 if reason == "visible" else 260)
    view._retained_handoff = view._retained_frontier = view._incremental_canvas = view._paired_surface = True
    view._frame_budget = view._sparse_canvas = view._retained_scene = True
    view._history_frame_verified = reason != "unverified"
    view._preserve_hidden_frame = reason == "preserve"
    view._paint_y = int(reason == "band")
    view._streaming = reason == "stream"
    view.settled = reason != "unsettled"
    if reason == "stale":
        view._image_generation = -1
    watch._mixed_rows = view._reserve_rows = 320
    width, height = view._image.width(), view._image.height()
    image = QImage(width, height * 2, QImage.Format_RGBA8888_Premultiplied)
    image.setDevicePixelRatio(view.devicePixelRatioF() + (reason == "scale"))
    image.fill(0xFF112233)
    image.setPixel(0, height - 1, 0xFF445566)
    view._image = image
    expected = image.copy(0, 0, width, height)
    monkeypatch.setattr(servo_canvas, "_CACHE_BYTES", expected.sizeInBytes() - (reason == "budget"))
    resizes = []
    view._resize_page = lambda: resizes.append(view._frames_paused)

    watch._idle.start(90)
    watch._trim()
    assert not view._frames_paused and view._image is image
    watch._idle.stop()
    watch._settled()
    assert not hasattr(view, "_reserve_rows")
    if reason != "ok":
        assert resizes == [False] and view._image is image and not control.has_snapshot()
        return
    assert resizes == [True] and view._frames_paused and control.has_snapshot()
    assert control not in watch.resident and servo_canvas._SNAPSHOTS[control] < expected.sizeInBytes()
    bar.setValue(200)
    watch._settled()
    assert not view._frames_paused and not control.has_snapshot() and view._image == expected


@pytest.mark.parametrize("reason", ["visible", "stream", "chart", "resize", "offscreen", "detach"])
def test_offscreen_growth_cannot_delay_visible_content(page, reason):
    view, control, bar = page
    view._last_resize = (250, 40, view.devicePixelRatioF())
    view._full_card_height = True
    view._has_charts = False
    view._paint_y = 0
    watch = control._scroll
    assert control.defer_growth(view, 250, 160)
    assert control in watch.pending
    if reason == "detach":
        control.detach()
    elif reason == "offscreen":
        calls = []
        view._resize_page = lambda: calls.append(control.allocated)
        watch._advance()
        assert calls == [True]
    else:
        if reason == "visible":
            bar.setValue(1100)
        view._streaming = reason == "stream"
        view._has_charts = reason == "chart"
        assert not control.defer_growth(view, 300 if reason == "resize" else 250, 160)
    assert control not in watch.pending


@pytest.mark.parametrize("valid", (True, False))
def test_park_keeps_only_verified_rows(page, valid):
    view, control, _ = page
    view._retained_frontier = True
    view._reserve_rows = 320
    view._history_frame_verified = valid
    width, height = view._image.width(), view._image.height()
    view._image = QImage(width, height + 24, QImage.Format_RGBA8888_Premultiplied)
    view._image.setDevicePixelRatio(view.devicePixelRatioF())
    view._image.fill(0xFF112233)
    original = view._image.copy(0, 0, width, height)
    assert control._cache_frame(view) == valid
    if valid:
        assert view._image == original
    else:
        assert view._image.height() == height + 24


@pytest.mark.parametrize("reason", ["empty", "markdown", "pending", "dom", "stream", "old"])
def test_empty_slot_only_parks_before_first_message(page, reason):
    from types import SimpleNamespace

    view, control, _ = page
    view._sparse_canvas = reason != "old"
    view._compact_canvas = True
    view._content_data = []
    view._page = SimpleNamespace(_dom_text_len=int(reason == "dom"))
    view._pending_content = reason == "pending"
    view._markdown_text = "正文" if reason == "markdown" else ""
    view._streaming = reason == "stream"
    control._settled()
    assert view._frames_paused == (reason == "empty")
    control.resume()
    assert not view._frames_paused


@pytest.mark.parametrize("paired", (True, False))
@pytest.mark.parametrize("enough", (True, False))
def test_snapshot_credit_tracks_decode_and_release(page, monkeypatch, enough, paired):
    view, control, _ = page
    view._sparse_canvas = view._compact_canvas = view._frame_budget = view._retained_scene = True
    view._paired_surface = view._incremental_canvas = view._scene_replay = paired
    view.settled = True
    original = view._image.convertToFormat(QImage.Format_RGBA8888_Premultiplied)
    view._image = original
    control.attach()
    watch = control._scroll
    control._settled()
    compressed = len(control._frozen.data)
    assert servo_canvas._SNAPSHOTS[control] == compressed and control not in watch.resident
    if not enough:
        monkeypatch.setattr(servo_canvas, "_CACHE_BYTES", original.sizeInBytes())
    control.thaw(view)
    assert view._image == original
    if enough:
        assert servo_canvas._SNAPSHOTS[control] == compressed + original.sizeInBytes()
        assert control in watch.resident
        watch._trim()
        assert view._image.isNull() and servo_canvas._SNAPSHOTS[control] == compressed
    else:
        assert not control.has_snapshot() and control in watch.uncovered
    control.resume()
    assert control in watch.resident and view._image == original


@pytest.mark.parametrize("reason", ("verified", "stale", "budget", "chart", "old"))
def test_reverse_scroll_preserves_large_verified_page(page, monkeypatch, reason):
    view, control, _ = page
    view._sparse_canvas = reason != "old"
    view._history_frame_verified = True
    view._has_charts = reason == "chart"
    view.settled = True
    ratio = view.devicePixelRatioF()
    view.resize(round(1416 / ratio), round(602 / ratio))
    original = QImage(round(view.width() * ratio), round(view.height() * ratio), QImage.Format_RGBA8888_Premultiplied)
    original.setDevicePixelRatio(ratio)
    original.fill(0xFF112233)
    view._image = original
    if reason == "stale":
        view._image_generation = -1
    if reason == "budget":
        monkeypatch.setattr(servo_canvas, "_CACHE_BYTES", 0)
    control._scroll._idle.start(90)
    control._settled()
    assert control.has_snapshot() == (reason == "verified")
    if reason != "old":
        assert view._image == original
    control._scroll._idle.stop()
    control._settled()
    assert view._frames_paused
    assert (view._image == original) == (reason == "verified")


@pytest.mark.parametrize("outcome", ["frame", "timeout", "visible", "resize"])
def test_settled_canvas_waits_for_matching_generation(page, qtbot, outcome):
    view, control, bar = page
    view.settled = view._settled_canvas = view._compact_canvas = True
    view._last_resize = (view._image.width(), view._image.height(), view.devicePixelRatioF())
    view._image_generation = -1
    control._settled()
    control._settled()
    assert not view._frames_paused
    if outcome == "visible":
        bar.setValue(1150)
        control._settled()
        assert not view._frames_paused
        return
    if outcome == "timeout":
        qtbot.waitUntil(lambda: view._frames_paused, timeout=1000)
        assert not control.has_snapshot()
        return
    if outcome == "resize":
        control._scroll.inflight.add(control)
        view._incremental_canvas = True
        view._image_generation = view._frame_generation
        control.frame_arrived(view)
        view._frame_generation += 1
        control._finish_allocation()
        assert not view._frames_paused and control in control._scroll.inflight
    view._image_generation = view._frame_generation
    control.frame_arrived(view)
    qtbot.waitUntil(lambda: view._frames_paused, timeout=1000)
    assert control.has_snapshot()


def test_incremental_growth_releases_before_next_wave(page, qtbot):
    view, control, _ = page
    watch = control._scroll
    view.settled = view._incremental_canvas = True
    watch.inflight.add(control)
    view._last_resize = (view._image.width(), view._image.height(), view.devicePixelRatioF())
    control.frame_arrived(view)
    assert control in watch.inflight and not view._frames_paused
    qtbot.waitUntil(lambda: control not in watch.inflight)
    assert view._frames_paused and control.has_snapshot()


def test_incremental_exposure_preempts_pending_growth(page):
    view, control, bar = page
    view._incremental_canvas = view._full_card_height = True
    view._last_resize = (250, 40, view.devicePixelRatioF())
    view._has_charts = False
    view._paint_y = 0
    view.move(0, 260)
    assert control.defer_growth(view, 250, 160)
    bar.setValue(120)
    assert not control.defer_growth(view, 250, 160)
    assert control not in control._scroll.pending


def test_growth_waits_for_matching_frame(page):
    view, control, _ = page
    watch = control._scroll
    watch.inflight.add(control)
    view._last_resize = (view._image.width(), view._image.height(), 1)
    view._image_generation = -1
    control.frame_arrived(view)
    assert control in watch.inflight
    view._image_generation = view._frame_generation
    control.frame_arrived(view)
    assert not watch.inflight


@pytest.mark.parametrize("exit_reason", ["revealed", "switched", "destroyed"])
def test_opening_keeps_capacity_only_for_the_waiting_session(page, exit_reason):
    from weakref import ref

    view, control, _ = page
    watch = control._scroll
    gate = QWidget()
    gate.session_id = "当前"
    gate.is_waiting = True
    watch._opening = (ref(gate), gate.session_id)
    watch._mixed_rows = view._reserve_rows = 300
    view._resize_page = lambda: None
    watch._settled()
    assert watch._idle.isActive() and view._reserve_rows == 300
    if exit_reason == "revealed":
        gate.is_waiting = False
    elif exit_reason == "switched":
        gate.session_id = "另一个会话"
    else:
        del gate
    watch._settled()
    assert not watch._mixed_rows and not hasattr(view, "_reserve_rows") and not hasattr(watch, "_opening")


def test_compact_canvas_keeps_parked_image_without_decode(page):
    view, control, _ = page
    view.settled = True
    view._retained_scene = True
    view._paired_surface = False
    original = view._image.convertToFormat(QImage.Format_RGBA8888_Premultiplied)
    view._image = original
    control._settled()
    assert control.has_snapshot() and control._frozen is None
    assert view._image.cacheKey() == original.cacheKey()


def test_compact_budget_freezes_only_verified_pixels(page):
    view, control, _ = page
    view.settled = True
    view._retained_scene = view._frame_budget = view._scene_replay = True
    view._paired_surface = False
    original = view._image.convertToFormat(QImage.Format_RGBA8888_Premultiplied)
    view._image = original
    view._history_frame_verified = False
    assert not control._cache_frame(view)
    view._history_frame_verified = True
    control._settled()
    assert control._frozen and view._image.isNull()
    source = control._frozen
    control.thaw(view)
    assert view._image == original
    control._scroll._trim()
    assert control._frozen is source and view._image.isNull()
    control.thaw(view)
    assert view._image == original
    view._image.setPixel(0, 0, 0)
    control._scroll._trim()
    assert control._frozen is None and not view._image.isNull()


def test_reclaim_waits_for_mixed_page_handoff(page):
    view, control, _ = page
    view.settled = True
    view._frame_budget = True
    control._scroll._mixed_rows = view._reserve_rows = 320
    control._scroll._idle.start(90)
    control._settled()
    assert not view._frames_paused
    control._scroll._idle.stop()
    control._settled()
    assert view._frames_paused


def test_frozen_original_uses_exact_pixels_and_rejects_resizes(page):
    view, control, _ = page
    view.settled = True
    view._retained_scene = True
    view._paired_surface = True
    original = view._image.convertToFormat(QImage.Format_RGBA8888_Premultiplied)
    view._image = original
    control._settled()
    assert control._frozen and view._image.isNull()
    assert len(control._frozen.data) < original.sizeInBytes() // 2
    control.thaw(view)
    assert view._image == original
    control._freeze(view)
    view.resize(view.width() + 1, view.height())
    control.thaw(view)
    assert view._image.isNull() and not control.has_snapshot()


def test_visibility_waits_for_height_and_keeps_snapshot(page, qtbot):
    view, control, bar = page
    control._settled()
    assert not view._frames_paused
    view.settled = True
    view._streaming = True
    control._settled()
    assert not view._frames_paused
    view._streaming = False
    view._band_pending = b"marker"
    control._settled()
    assert not view._frames_paused
    view._band_pending = None
    control._settled()
    assert view._frames_paused and not view._image.isNull()
    assert control in servo_canvas._SNAPSHOTS
    bar.setValue(bar.maximum())
    qtbot.waitUntil(lambda: not view._frames_paused)
    assert control not in servo_canvas._SNAPSHOTS
    bar.setValue(0)
    qtbot.waitUntil(lambda: view._frames_paused)
    control.detach()
    assert control not in servo_canvas._SNAPSHOTS and view._image.isNull()
    bar.setValue(bar.maximum())
    qtbot.wait(160)
    assert view._frames_paused


@pytest.mark.parametrize("stale", [False, True])
def test_no_snapshot_prefetches_before_visible(page, qtbot, monkeypatch, stale):
    view, control, bar = page
    view.settled = True
    if stale:
        view._frame_generation += 1
    else:
        monkeypatch.setattr(servo_canvas, "_CACHE_BYTES", 1)
    control._settled()
    assert view._frames_paused and view._image.isNull()
    bar.setValue(820)
    qtbot.waitUntil(lambda: not view._frames_paused)
    assert view.visibleRegion().isEmpty()


def test_new_allocation_schedules_trim_but_cached_scroll_does_not(page, monkeypatch):
    view, control, bar = page
    view.settled = True
    watch = control._scroll
    control._settled()
    assert view._frames_paused
    bar.setValue(bar.maximum())
    assert watch._idle.isActive() and not watch._sweep.isActive()
    watch._settled()
    assert not view._frames_paused
    monkeypatch.setattr(servo_canvas, "_CACHE_BYTES", 1)
    bar.setValue(0)
    watch._settled()
    assert view._frames_paused and view._image.isNull()
    bar.setValue(bar.maximum())
    control._sync()
    assert not view._frames_paused and watch._sweep.isActive()
    bar.setValue(0)
    watch._trim()
    assert view._frames_paused


def test_scroll_idle_does_not_resize_a_new_handoff_before_its_first_frame(page):
    from time import monotonic
    from types import SimpleNamespace

    view, control, _ = page
    watch = control._scroll
    view.settled = view._frame_budget = True
    view._history_frame_verified = False
    view._reserve_rows = 385
    cover = SimpleNamespace(_started=monotonic())
    view._page = SimpleNamespace(_history_cover=cover)
    resized = []
    view._resize_page = lambda: resized.append(True)
    watch._idle.stop()
    watch._settled()
    assert not resized and not view._frames_paused and watch._idle.isActive()
    cover._started -= 1
    watch._idle.stop()
    watch._settled()
    assert resized == [True] and not hasattr(view, "_reserve_rows")
