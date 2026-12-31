# -*- coding: utf-8 -*-
"""绘制带切换的标记帧判定（Servo 长卡片空白回归）。

背景
----
长卡片只绘制当前可见带，切带靠「在页面左上角画一个随机色标记，收到带标记
的帧后撤下，再采纳下一帧」确认合成。Servo 共享内存回传的是**脏行区间**
（first_row..end_row），增量帧顶部是上一帧残留。原实现拿 pixels[:4] 判标记
不看 first_row，增量帧会把旧像素误认成标记帧，随后又把真正的新帧丢弃，
_paint_y 与页面位置错开 —— 真机表现为滚到底/折叠展开后下方一整片空白。
"""

from types import SimpleNamespace

import pytest

from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

_MARKER = b"\x11\x22\x33\xff"


def _viewer_stub(**extra):
    view = CodeWebViewer.__new__(CodeWebViewer)
    view.__dict__.update(
        {
            "_band_pending": _MARKER,
            "_band_target": 400,
            "_band_marker_seen": False,
            "_band_input": [],
            "_paint_y": 0,
            "_image_y": 0,
            "_image": None,
            "_image_generation": 0,
            "_band_retries": 0,
        }
    )
    view.__dict__["_send"] = lambda *a, **k: None
    view.__dict__["runJavaScript"] = lambda *a, **k: None
    view.__dict__["update"] = lambda *a, **k: None
    view.__dict__.update(extra)
    return view


@pytest.mark.parametrize("field,value", [
    ("_has_charts", True), ("_band_pending", _MARKER), ("_paint_y", 8),
    ("_image_generation", 1), ("_last_resize", (200, 80, 1)), ("_sparse_canvas", False),
    ("_plane_active", True), ("_exporting_image", True), ("_image_y", 4),
])
def test_short_page_coverage_needs_exact_frame(field, value):
    from PyQt5.QtGui import QImage

    image = QImage(200, 80, QImage.Format_RGBA8888_Premultiplied)
    image.setDevicePixelRatio(2)
    view = _viewer_stub(
        _image=image, _sparse_canvas=True, _band_pending=None, _has_charts=False,
        _frame_generation=0, _last_resize=(200, 80, 2), _surface_height=lambda: 40,
        devicePixelRatioF=lambda: 2, width=lambda: 100, height=lambda: 39,
    )
    assert view._covers_static_view()
    setattr(view, field, value)
    assert not view._covers_static_view()


def test_stream_surface_survives_tool_clock_switch_and_respects_exact_geometry(qapp):
    from PyQt5.QtWidgets import QWidget

    window = QWidget()
    window.resize(900, 720)
    view = _viewer_stub(
        _full_card_height=True, _stream_surface=True, _streaming=True, _is_history=False, _band_pending=None,
        width=lambda: 800, height=lambda: 257, window=lambda: window, devicePixelRatioF=lambda: 2,
    )
    view._stream_rows = True
    rows = view._surface_height()
    assert 257 < rows and (rows - 257) * 2 * 1600 * 4 <= 1024 * 1024
    del view._stream_rows
    for height in range(257, rows + 1):
        view.height = lambda h=height: h
        assert view._surface_height() == rows
    view.height = lambda: 259
    for key, value in (
        ("_has_charts", True), ("_exporting_image", True), ("_band_pending", 1), ("_paint_y", 8),
        ("_confirmed_toggle_height", 259), ("_streaming", False), ("_is_history", True),
    ):
        old = view.__dict__.get(key)
        setattr(view, key, value)
        assert view._surface_height() == 259
        setattr(view, key, old)


def test_long_shared_card_reuses_band_during_window_resize(qapp):
    from PyQt5.QtWidgets import QWidget

    window = QWidget()
    view = _viewer_stub(
        _shared_canvas=True,
        _full_card_height=True,
        width=lambda: 800,
        height=lambda: 45000,
        window=lambda: window,
        devicePixelRatioF=lambda: 1.0,
    )
    heights = []
    for height in range(800, 873, 3):
        window.resize(1200, height)
        rows = view._surface_height()
        assert height * 1.5 <= rows <= height * 2
        heights.append(rows)
    assert set(heights) == {1600}
    window.resize(1200, 768)
    assert view._surface_height() == 1400
    assert view.height() == 45000
    view.height = lambda: 580
    assert view._surface_height() == 580
    view.height = lambda: 45000
    view._has_charts = True
    assert view._surface_height() == 2 * window.height()
    view._has_charts = False
    view._exporting_image = True
    assert view._surface_height() == 2 * window.height()


def test_stream_progress_cannot_cross_document_or_geometry():
    page = SimpleNamespace(_dom_text_len=2)
    view = _viewer_stub(
        _page=page, _console_prefix="active:", _sparse_canvas=True, _streaming=True,
        _geometry_epoch=8, _geom_cycle=1, _frames_paused=False,
    )
    for message in (
        "old:pywebview_progress:8|3", "active:pywebview_progress:7|3",
        "active:pywebview_progress:8|-1", "active:pywebview_progress:8|a",
    ):
        view._receive_document_message(message)
        assert page._dom_text_len == 2
    view._receive_document_message("active:pywebview_progress:8|3")
    assert page._dom_text_len == 3
    view._frames_paused = True
    view._receive_document_message("active:pywebview_progress:8|4")
    assert page._dom_text_len == 3


@pytest.mark.parametrize("ratio,width", [(1.0, 15999), (1.25, 3189), (2.0, 980), (2.5, 6000)])
@pytest.mark.parametrize("state", ["_canvas_requested", "_shared_canvas"])
def test_compact_canvas_physical_band_limits(qapp, ratio, width, state):
    view = _viewer_stub(
        _full_card_height=True,
        width=lambda: width,
        height=lambda: 20000,
        window=lambda: SimpleNamespace(height=lambda: 5000),
        devicePixelRatioF=lambda: ratio,
        **{state: True},
    )
    band = round(view._surface_height() * ratio)
    assert 0 < band <= 4000
    assert band * round(width * ratio) <= view._compact_canvas_pixels
    assert view.height() == 20000


@pytest.mark.parametrize("first", [1, 5, 100])
def test_incremental_frame_never_fakes_the_marker(qapp, first):
    """脏行不从 0 开始时，顶部像素是旧残留，不能当成标记帧。"""
    view = _viewer_stub()
    pixels = _MARKER + b"\x00" * 64
    view._present_frame(pixels, 8, 9, first=first, end=9, generation=0)
    assert view._band_marker_seen is False
    assert view._band_pending == _MARKER
    assert view._paint_y == 0


def test_full_frame_with_marker_confirms_switch(qapp):
    """脏行从 0 开始且首像素命中标记 → 确认合成完成，但先不采纳这一帧。"""
    view = _viewer_stub()
    view._present_frame(_MARKER + b"\x00" * 64, 8, 9, first=0, end=9, generation=0)
    assert view._band_marker_seen is True
    assert view._band_pending == _MARKER
    assert view._paint_y == 0


def test_horizontal_partial_frame_cannot_fake_the_marker(qapp):
    view = _viewer_stub()
    pixels = _MARKER + b"\x00" * 64
    view._present_frame(
        pixels,
        8,
        9,
        first=0,
        end=9,
        generation=0,
        first_col=2,
        end_col=8,
    )
    assert view._band_marker_seen is False
    assert view._band_pending == _MARKER


def test_export_height_ignored_until_plane_restore(qapp):
    """拼图已返回而页面样式尚未撤下时，不能把 2773 像素的正文缩成导出带。"""
    view = _viewer_stub(
        _exporting_image=False, _export_token=2, _band_pending=2,
        _document_height=2773, _paint_y=1044, _band_target=1044,
    )
    view._on_height_reported(722)
    assert view._document_height == 2773 and view._paint_y == 1044


def test_empty_document_window_does_not_shrink_card(qapp):
    """容器清空→重建窗口：h=11 且 dom_text_len=0，不能把长卡缩成 40。"""
    view = _viewer_stub(
        _page=SimpleNamespace(_dom_text_len=0),
        _document_height=2400,
        _frames_paused=False,
        _height_report_pending=True,
        _finish_t0=0.0,
    )
    view._markdown_text = "正文" * 400
    view._on_height_reported(11)
    assert view._document_height == 2400


def test_resize_defers_visible_band_sync(qapp):
    from PyQt5.QtCore import QCoreApplication, QSize
    from PyQt5.QtGui import QResizeEvent
    from PyQt5.QtWidgets import QWidget
    from plugins.qt_frontend.widgets.servo_view import ServoView

    class BareServoView(ServoView):
        def __init__(self):
            QWidget.__init__(self)

    view = BareServoView()
    view._resize_page = lambda: None
    view._is_js_ready = True
    calls = []
    view._sync_visible_band = lambda: calls.append(True)
    for width in range(20, 28):
        ServoView.resizeEvent(view, QResizeEvent(QSize(width, 20), QSize(width - 1, 20)))
    assert calls == []
    QCoreApplication.processEvents()
    assert calls == [True]
    ServoView.resizeEvent(view, QResizeEvent(QSize(30, 20), QSize(27, 20)))
    view._is_js_ready = False
    QCoreApplication.processEvents()
    assert calls == [True]
    view._is_js_ready = True
    ServoView.resizeEvent(view, QResizeEvent(QSize(32, 20), QSize(30, 20)))
    QCoreApplication.processEvents()
    assert calls == [True, True]
    view.deleteLater()
    QCoreApplication.processEvents()


def test_band_guard_timeout_drops_pending_without_touching_height(qapp):
    """标记帧迟迟不到：作废等确认状态，不重排、不改高度，等下一拍重切。"""
    view = _viewer_stub()
    view._on_band_guard_timeout_impl()
    assert view._band_pending is None
    assert view._band_marker_seen is False
    assert view._band_retries == 1
    assert view._paint_y == 0


def test_clean_frame_timeout_restores_last_committed_offset(qapp):
    from PyQt5.QtCore import QTimer

    timer = QTimer()
    timer.setSingleShot(True)
    timer.setInterval(400)
    scripts = []
    view = _viewer_stub(
        _paint_y=600,
        _image_y=600,
        _zoom=1.5,
        _band_guard_timer=timer,
        runJavaScript=scripts.append,
    )
    view._present_frame(_MARKER + b"\x00" * 64, 8, 9, first=0, end=9, generation=0)
    assert timer.isActive()
    view._on_band_guard_timeout_impl()
    assert not timer.isActive()
    assert view._band_target == view._paint_y == view._image_y == 600
    assert view._band_pending is None
    assert view._image_generation is None
    assert "--dfx-page-top" in scripts[-1] and "-400.0px" in scripts[-1]


@pytest.mark.parametrize(("first", "end"), [(0, 0), (1, 8)])
def test_partial_frame_cannot_confirm_marker_removal(qapp, first, end):
    sent = []
    view = _viewer_stub(_band_marker_seen=True, _send=sent.append)
    view._present_frame(_MARKER + b"\x00" * 252, 8, 8, first=first, end=end, generation=0)
    assert sent == ["presented"]
    assert view._band_pending == _MARKER
    assert view._paint_y == 0


@pytest.mark.parametrize(("direction", "pos", "expected"), [(1, 200, 50), (-1, 850, 700)])
def test_wrong_prediction_keeps_frame_and_queued_input(qapp, direction, pos, expected):
    """急停或反向时，重取以真实视口为中心的画面，不展示越过落点的预测帧。"""
    from PyQt5.QtCore import QRect

    requests, sent = [], []
    view = _viewer_stub(
        _shared_canvas=True,
        _band_prediction=direction,
        _band_input=[("move", None, {})],
        visibleRegion=lambda: SimpleNamespace(boundingRect=lambda: QRect(0, pos, 200, 300)),
        _surface_height=lambda: 600,
        height=lambda: 2000,
        _request_band=requests.append,
        _send=sent.append,
    )
    view._present_frame(_MARKER, 200, 600, first=0, end=600)
    assert sent == ["presented"]
    assert requests == [expected]
    assert view._paint_y == view._image_y == 0
    assert view._band_input == [("move", None, {})]


def test_composite_band_ignores_outdated_frame_after_cancel(qapp):
    sent = []
    view = _viewer_stub(
        _plane_active=True,
        _band_pending=None,
        _band_serial=7,
        _image_generation=3,
        _send=sent.append,
    )
    view._dispatch({"event": "frame", "band_token": 6})
    assert sent == ["presented"]
    assert view._image_generation is None
    assert view._paint_y == view._image_y == 0


def test_composite_band_uses_frame_token_without_marker(qapp, monkeypatch):
    from plugins.qt_frontend.widgets.servo_view import ServoView

    commits = []
    view = _viewer_stub(_band_pending=11, _received_band=11, _sync_visible_band=lambda: None)
    monkeypatch.setattr(ServoView, "_present_frame", lambda self, *a, **kw: commits.append(self._paint_y))
    view._present_frame(bytes(16), 2, 2, generation=4)
    assert commits == [400]
    assert view._band_pending is None


def test_band_click_waits_for_current_frame_once_and_cancels_on_recycle(qapp, monkeypatch):
    import time

    from PyQt5.QtCore import QTimer

    from plugins.qt_frontend.widgets.servo_view import ServoView

    sent, requests = [], []
    timer = QTimer()
    page = SimpleNamespace(runJavaScript=requests.append)
    view = _viewer_stub(
        _plane_active=True, _band_pending=None, _band_serial=15, _band_click_timer=timer,
        _full_card_height=True, _sync_visible_band=lambda: None, _console_prefix="current:",
        _page=page, page=lambda: page, _band_presented_at=time.monotonic(),
    )
    monkeypatch.setattr(ServoView, "_send_pointer", lambda self, cmd, pos, **kw: sent.append((cmd, pos)))
    view._send_pointer("button", 5, down=True)
    view._send_pointer("move", 6)
    view._send_pointer("button", 7, down=False)
    assert timer.isActive() and len(requests) == 1
    view._receive_document_message("old:pywebview_band_ready:15")
    view._receive_document_message("current:pywebview_band_ready:14")
    assert not sent
    view._receive_document_message("current:pywebview_band_ready:15")
    assert sent == [("button", 5), ("move", 6), ("button", 7)]
    assert not timer.isActive() and not view._band_input
    view._send_pointer("button", 8, down=True)
    assert sent[-1] == ("button", 8) and len(requests) == 1

    view._band_serial += 1
    view._band_presented_at = time.monotonic()
    view._send_pointer("button", 9, down=True)
    assert timer.isActive()
    view._cancel_band_switch()
    view._receive_document_message("current:pywebview_band_ready:16")
    assert not timer.isActive() and not view._band_input and len(sent) == 4


@pytest.mark.parametrize("value", [False, 0, ""])
def test_synchronous_document_answer_preserves_false_values(qapp, value):
    view = _viewer_stub(page=lambda: SimpleNamespace(runJavaScript=lambda script, done: done(value)))
    answer = view._run_js_sync("0", timeout_ms=100)
    assert answer == value and type(answer) is type(value)


def test_correct_prediction_stays_on_shared_pixels(qapp, monkeypatch):
    from PyQt5.QtCore import QRect

    from plugins.qt_frontend.widgets.servo_view import ServoView

    frames = []
    view = _viewer_stub(
        _shared_canvas=True,
        _band_prediction=1,
        visibleRegion=lambda: SimpleNamespace(boundingRect=lambda: QRect(0, 500, 200, 300)),
        _surface_height=lambda: 600,
        _sync_visible_band=lambda: None,
        _clear_frame_stamp=lambda *args: None,
    )
    monkeypatch.setattr(ServoView, "_present_frame", lambda self, *args, **kw: frames.append(kw["surface"]))
    view._present_frame(_MARKER, 200, 600, first=0, end=600)
    assert frames == [None]
    assert view._band_pending is None
    assert view._paint_y == 400


def test_texture_waits_for_probed_marker_and_clean_frame(qapp, monkeypatch):
    from plugins.qt_frontend.widgets.servo_view import ServoView

    calls = []
    view = _viewer_stub(
        _surface_receiver=object(),
        _sync_visible_band=lambda: None,
        _send=lambda cmd, **fields: calls.append((cmd, fields)),
    )
    monkeypatch.setattr(ServoView, "_present_frame", lambda self, *args, **kw: calls.append(("show", kw["surface"])))
    view._present_frame(_MARKER, 8, 8, surface=1)
    view._present_frame(b"", 8, 8, surface=2)
    assert view._band_pending == _MARKER
    view._present_frame(bytes(4), 8, 8, surface=3)
    assert view._paint_y == 400
    assert calls == [("presented", {}), ("presented", {}), ("surface_probe", {"enabled": False}), ("show", 3)]


def test_fold_holds_previous_surface_until_matching_frame(qapp):
    moves = []
    sent = []
    view = _viewer_stub(
        _full_card_height=True,
        _band_pending=None,
        _surface_widget=SimpleNamespace(height=lambda: 120, move=lambda x, y: moves.append((x, y))),
        _surface_height=lambda: 180,
        height=lambda: 180,
        devicePixelRatioF=lambda: 2,
        _confirmed_toggle_height=180,
        _resize_locked=False,
        _send=sent.append,
    )
    view.align_fold_frame_to_bottom()
    assert moves == [(0, 60)]
    view._present_frame(b"", 800, 240, surface=object())
    assert sent == ["presented"]
    # 绘制带有独立坐标，不能按短卡的底边移动。
    view._paint_y = 500
    view.align_fold_frame_to_bottom()
    assert moves == [(0, 60)]


@pytest.mark.parametrize(("canvas", "dom"), [(360, 242), (320, 180), (360, 0)])
def test_fold_rejects_mismatched_composite_even_at_correct_canvas_size(qapp, canvas, dom):
    presented = []
    view = _viewer_stub(
        _band_pending=None,
        _full_card_height=True,
        _surface_widget=object(),
        _fold_probe_timer=SimpleNamespace(isActive=lambda: True),
        _confirmed_toggle_height=180,
        _resize_locked=False,
        _surface_height=lambda: 180,
        height=lambda: 180,
        devicePixelRatioF=lambda: 2,
        _send=presented.append,
    )
    stamp = bytes((213, 192 + dom // 64, 192 + dom % 64, 255))
    view._present_frame(stamp, 800, canvas, surface=object())
    assert presented == ["presented"]
    assert view._image_generation == -1


def test_stop_waits_for_stamped_frame_during_resize_debounce(qapp):
    sent = []
    view = _viewer_stub(
        _band_pending=None,
        _full_card_height=True,
        _surface_widget=object(),
        _fold_probe_timer=SimpleNamespace(isActive=lambda: True),
        _confirmed_toggle_height=45,
        _await_stop_stamp=3,
        _resize_locked=True,
        _surface_height=lambda: 45,
        height=lambda: 45,
        devicePixelRatioF=lambda: 1,
        _send=sent.append,
    )
    # 首张短帧可能是尚未按最终布局排版的旧内容顶部，即使尺寸已经正确。
    view._present_frame(bytes(4), 708, 45, surface=object())
    assert sent == ["presented"]
    assert view._await_stop_stamp == 3 and view._image_generation == -1


def test_history_worker_does_not_replace_reused_viewer(qapp):
    from concurrent.futures import Future

    old, new = Future(), Future()
    job = ((7, None, "old"), old)
    updates = []
    view = _viewer_stub(_history_text_job=job, _render_seq=8, _perform_update=lambda: updates.append(True))
    view._on_history_text_done(new)
    assert view._history_text_job is job
    view._on_history_text_done(old)
    assert "_history_text_job" not in view.__dict__
    assert not updates


def test_old_final_markdown_does_not_replace_new_reply(qapp):
    from concurrent.futures import Future

    old = Future()
    updates = []
    view = _viewer_stub(
        _history_text_job=((-2, None, "old"), old),
        _final_render_seq=-3,
        _render_seq=8,
        _final_render_pending=True,
        _is_history=False,
        _perform_update=lambda: updates.append(True),
    )
    view._on_history_text_done(old)
    assert "_history_text_job" not in view.__dict__
    assert view._final_render_pending and not updates


def test_repeated_band_checks_skip_unchanged_mapping_but_recover_missing_pixels(qtbot, monkeypatch):
    from PyQt5.QtCore import QProcess
    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.widgets.servo_view import ServoView

    host = QWidget()
    qtbot.addWidget(host)
    host.resize(480, 440)
    view = ServoView(host)
    view.resize(440, 2400)
    view._is_js_ready = True
    view._band_pending = None
    view._paint_y = 0
    view._surface_height = lambda: host.height() * 2
    monkeypatch.setattr(view._process, "state", lambda: QProcess.Running)
    monkeypatch.setattr(view, "_send", lambda *args, **kwargs: None)
    mapped = []
    original = view._resize_frame_mapping

    def track(size):
        mapped.append(size)
        original(size)

    monkeypatch.setattr(view, "_resize_frame_mapping", track)
    try:
        # 真正的 Qt 屏幕、窗口几何和共享映射。仅替换宿主进程的消息接收端。
        view._resize_page()
        mapped.clear()
        for _ in range(24):
            CodeWebViewer._sync_visible_band(view)
        assert not mapped
        host.resize(480, 520)
        CodeWebViewer._sync_visible_band(view)
        assert len(mapped) == 1 and view._last_resize[1] == round(1040 * view.devicePixelRatioF())
        view._release_frame_mapping()
        CodeWebViewer._sync_visible_band(view)
        assert len(mapped) == 2 and view._frame_capacity > 0
        view.setFramesPaused(True)
        CodeWebViewer._sync_visible_band(view)
        assert view._frame_capacity == 0
        view.setFramesPaused(False)
        assert view._frame_capacity > 0
    finally:
        view._release_frame_mapping()


@pytest.mark.parametrize("target", [3208, 9760])
def test_interrupt_keeps_last_complete_tail_until_compositor_has_new_layout(qapp, target, monkeypatch):
    from plugins.qt_frontend.widgets.servo_view import ServoView

    sent, commits = [], []
    monkeypatch.setattr(ServoView, "_present_frame", lambda *args, **kwargs: commits.append("stale"))
    view = _viewer_stub(
        _full_card_height=True,
        _stop_band_height=1600,
        _confirmed_toggle_height=target,
        _band_pending=19,
        _received_band=19,
        _band_target=target - 1600,
        _paint_y=target + 128,
        _image_y=target - 1600,
        height=lambda: target,
        devicePixelRatioF=lambda: 1,
        _send=sent.append,
        _commit_band=lambda *args: commits.append(args[-1]),
    )
    # Qt 已把旧图贴底，下一带请求还没发出时，旧位置可能又回一张空白尾帧。
    view._band_pending = None
    view._present_frame(bytes(4), 708, 1600, generation=3)
    assert sent == ["presented"] and view._image_y == target - 1600
    # 合成偏移已生效，同一 token 的第一张图仍可能来自停止前的长文。
    view._band_pending = 19
    view._present_frame(bytes(4), 708, 1600, generation=3)
    assert not commits and sent == ["presented", "presented"] and view._band_pending == 19
    assert view._image_generation == -1
    tag = bytes((213, 192 + ((target >> 6) & 63), 192 + (target & 63), 255))
    view._present_frame(tag, 708, 1600, generation=3)
    assert commits == [True] and not view.__dict__.get("_stop_band_height")


@pytest.mark.parametrize("reply", [True, "svg"])
def test_band_waits_for_position_before_timing_composition(qtbot, monkeypatch, reply):
    view = CodeWebViewer()
    qtbot.addWidget(view)
    callbacks = []
    monkeypatch.setattr(view, "runJavaScript", lambda js, cb=None: callbacks.append(cb))
    view._request_band(400)
    timer = view._band_guard_timer
    assert timer.isActive() and timer.interval() > view._BAND_GUARD_MS
    callbacks[0](reply)
    assert timer.interval() == (2000 if reply == "svg" else view._BAND_GUARD_MS)
    view._cancel_band_switch()
    callbacks[0](True)
    assert not timer.isActive()


def test_band_marker_before_script_reply_keeps_clean_frame_guard(qtbot, monkeypatch):
    view = CodeWebViewer()
    qtbot.addWidget(view)
    callbacks = []
    monkeypatch.setattr(view, "runJavaScript", lambda js, cb=None: callbacks.append(cb))
    monkeypatch.setattr(view, "_send", lambda *args, **kwargs: None)
    view._request_band(400)
    marker = view._band_pending
    view._present_frame(marker + bytes(252), 8, 8, first=0, end=8, generation=0)
    assert view._band_marker_seen
    assert view._band_guard_timer.interval() == view._BAND_GUARD_MS
    callbacks[0](False)
    assert view._band_pending == marker
    assert view._band_guard_timer.isActive()
