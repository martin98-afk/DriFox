"""共享帧交接、渲染进程退出及停放快照的实际占用。"""

import gc
import mmap
from weakref import ref

import pytest
from PyQt5.QtCore import QObject, QProcess
from PyQt5.QtGui import QColor, QImage
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets import servo_canvas
from plugins.qt_frontend.widgets.servo_view import ServoView
from tests.widgets.test_servo_canvas import page  # noqa: F401


@pytest.fixture(params=[False, True], ids=["standalone", "shared"])
def renderer(qtbot, request):
    owner = QObject() if request.param else None
    view = ServoView(transparent=True, chat_owner=owner)
    qtbot.addWidget(view)
    view._frame_capacity = 32
    view._frame_mapping = mmap.mmap(-1, view._frame_capacity)
    view._frame_mapping[:] = bytes((0, 0, 255, 255)) * 8
    view._present_frame(view._frame_mapping, 4, 2, generation=1)
    yield view
    view.shutdownRenderer()


def _crash(view):
    finish = view._process._on_finished if view._view_id else view._finished
    finish(1, QProcess.ExitStatus.CrashExit)


def test_shutdown_releases_last_image_without_waiting_for_widget_deletion(renderer):
    image = QImage(renderer._image)
    mapping = renderer._frame_mapping
    renderer._preserve_hidden_frame = True
    renderer.setUserContent(["long script"], ["long stylesheet"])
    renderer._history_scripts = ["pending"]
    renderer.shutdownRenderer()
    assert mapping.closed and renderer._image.isNull()
    assert image.pixelColor(1, 0).name() == "#0000ff"
    assert not any(renderer._user_content) and not getattr(renderer, "_history_scripts", None)


def test_exit_releases_mapping_and_discards_interrupted_screenshot(renderer):
    view = renderer
    view._page_created = view._ready = True
    view._screenshot_id = 1
    replies = []
    view._callbacks[1] = replies.append
    mapping = view._frame_mapping
    _crash(view)
    assert mapping.closed and view._frame_capacity == 0
    assert not view._page_created and not view._ready
    assert replies == [None]
    view._receive_pixels(bytes((255, 0, 0, 255)), 1, 1)
    assert view._image.pixelColor(0, 0).name() == "#ff0000"


def test_exit_after_page_error_completes_late_requests_only_once(renderer, monkeypatch):
    view = renderer
    failures, replies = [], []
    view.renderFailed.connect(failures.append)
    view._fail("页面错误")
    view._dispatch({"event": "control", "id": 7, "kind": "ime", "type": "Text", "rect": [0, 0, 1, 1]})
    assert view._ime
    with monkeypatch.context() as patch:
        patch.setattr(view._process, "state", lambda: QProcess.ProcessState.Running)
        patch.setattr(view, "_send", lambda *args, **kwargs: None)
        view.runJavaScript("document.title", replies.append)
    assert not replies
    _crash(view)
    assert replies == [None] and not view._callbacks
    assert failures == ["页面错误"]
    assert view._ime is None


def test_deleted_receiver_cannot_interrupt_other_pending_callbacks(renderer):
    def on_old_page(_value):
        raise RuntimeError("回调所属的控件已销毁")

    replies = []
    renderer._callbacks.update({1: on_old_page, 2: replies.append})
    _crash(renderer)
    assert replies == [None] and not renderer._callbacks


def test_bad_event_does_not_kill_other_pages_in_shared_host(renderer, monkeypatch):
    process = renderer._process
    kills = []
    monkeypatch.setattr(process, "kill", lambda: kills.append(True))
    monkeypatch.setattr(process, "readAllStandardOutput", bytes)
    if renderer._view_id:
        process.buffer.extend(process._header.pack(renderer._view_id, 2, 0, 0) + b"{}")
        process._route_packets()
    else:
        renderer._buffer.extend(renderer._header.pack(2, 0, 0) + b"{}")
        renderer._read()
    assert renderer._error.startswith("Servo 渲染协议错误")
    assert kills == ([] if renderer._view_id else [True])


def test_partial_frame_allows_mapping_turnover_inside_presented(renderer):
    view = renderer
    mapping = view._frame_mapping
    mapping[:] = bytes((255, 0, 0, 255)) * 8
    errors = []

    def resize():
        try:
            view._release_frame_mapping()
        except BufferError as exc:
            errors.append(str(exc))

    view.framePresented.connect(resize)
    view._present_frame(mapping, 4, 2, first=0, end=2, first_col=1, end_col=2, generation=1)
    assert not errors and mapping.closed
    assert view._image.pixelColor(1, 1).name() == "#ff0000"
    assert view._image.pixelColor(0, 1).name() == "#0000ff"


@pytest.fixture
def snapshot(qtbot, monkeypatch):
    view = QWidget()
    qtbot.addWidget(view)
    view.resize(80, 36)
    ratio = view.devicePixelRatioF()
    view._image = QImage(view.size() * ratio, QImage.Format_RGBA8888_Premultiplied)
    view._image.setDevicePixelRatio(ratio)
    view._image_generation = view._frame_generation = 1
    monkeypatch.setattr(servo_canvas, "_SNAPSHOTS", type(servo_canvas._SNAPSHOTS)())
    monkeypatch.setattr(servo_canvas, "_CACHE_BYTES", view._image.sizeInBytes())
    return view, servo_canvas.CanvasVisibility(view)


def test_same_size_snapshot_with_stale_scale_cannot_be_parked(snapshot):
    view, control = snapshot
    view._image.setDevicePixelRatio(view.devicePixelRatioF() + 1)
    assert not control._cache_frame(view)


def test_snapshot_replacement_releases_only_previous_charge(snapshot):
    view, control = snapshot
    budget = servo_canvas._SNAPSHOTS
    assert control._cache_frame(view)
    assert control._cache_frame(view)
    anchor = QObject()
    budget[control] = 8
    budget[anchor] = 1
    assert not control._cache_frame(view)
    assert budget[control] == 8
    assert budget.pop(anchor) == 1
    assert control._cache_frame(view)
    control.detach()
    assert not control.has_snapshot()


def test_snapshot_credit_follows_weak_owner_collection(snapshot):
    view, control = snapshot
    budget = servo_canvas._SNAPSHOTS
    anchor = QObject()
    weak = ref(anchor)
    budget[anchor] = 10
    budget[anchor] = 42
    assert not control._can_cache_frame(view)
    del anchor
    gc.collect()
    assert weak() is None
    assert control._cache_frame(view)


@pytest.mark.parametrize("action", ["scroll", "detach", "resume", "replace"])
def test_over_budget_decode_cannot_strand_unaccounted_pixels(page, monkeypatch, action):
    view, control, _ = page
    view._sparse_canvas = view._compact_canvas = view._frame_budget = view._retained_scene = True
    view.settled = True
    original = view._image.convertToFormat(QImage.Format_RGBA8888_Premultiplied)
    view._image = original
    control.attach()
    control._settled()
    assert control._frozen and view._image.isNull()
    monkeypatch.setattr(servo_canvas, "_CACHE_BYTES", original.sizeInBytes())
    control.thaw(view)
    assert view._image == original and not control.has_snapshot()
    if action == "resume":
        control.resume()
        assert view._image == original and not view._frames_paused
    elif action == "replace":
        view._image.fill(QColor("#112244"))
        control._sync()
        assert view._image.pixelColor(0, 0).name() == "#112244"
    else:
        if action == "detach":
            control.detach()
        else:
            control._sync()
        assert view._image.isNull()
