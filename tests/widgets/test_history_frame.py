"""跨卡片真实像素交接和失效边界。"""

from PyQt5.QtGui import QImage
from PyQt5.QtWidgets import QWidget
import pytest

from plugins.qt_frontend.widgets import history_frame


@pytest.fixture
def sample(qtbot):
    target = QWidget()
    qtbot.addWidget(target)
    target.resize(372, 156)
    ratio = target.devicePixelRatioF()
    image = QImage(round(target.width() * ratio), round(target.height() * ratio), QImage.Format_RGBA8888_Premultiplied)
    image.setDevicePixelRatio(ratio)
    image.fill(0)
    for x in range(image.width()):
        image.setPixel(x, x % image.height(), 0xFF223344 + x)
    return target, image, history_frame.HistoryFrame(image, "原文")


@pytest.mark.parametrize("replay", [False, True])
def test_native_channels_survive_storage_and_partial_replay(sample, replay):
    from PyQt5.QtGui import QPainter

    widget, image, _ = sample
    native = image.convertToFormat(QImage.Format_ARGB32_Premultiplied)
    native.setPixel(0, 0, 0x80301120)
    frame = history_frame.HistoryFrame(native, "原文", replay=replay)
    assert frame.decode(widget) == native
    if replay:
        canvas = QImage(native.size(), native.format())
        canvas.setDevicePixelRatio(native.devicePixelRatioF())
        canvas.fill(0)
        painter = QPainter(canvas)
        painter.setCompositionMode(QPainter.CompositionMode_Source)
        frame.data.paint(painter, widget.rect(), native.width(), native.devicePixelRatioF())
        painter.end()
        assert canvas == native


def test_shared_rows_require_unchanged_live_image(sample, monkeypatch):
    from weakref import ref

    from plugins.qt_frontend.widgets import history_scene

    target, image, _ = sample
    frame = history_frame.HistoryFrame(image, "原文", replay=True)
    twin = history_frame.HistoryFrame(image, "副本", replay=True)
    source = frame.decode(target, share_rows=True)
    decompress = history_scene.codec.decompress
    calls = []
    monkeypatch.setattr(history_scene.codec, "decompress", lambda data: calls.append(1) or decompress(data))
    copy = twin.decode(target, share_rows=True)
    assert copy == source == image and not calls
    copy.fill(0)
    assert frame.decode(target, share_rows=True) == image and calls
    handle = ref(copy)
    del copy
    assert handle() is None
    calls.clear()
    assert twin.decode(target, share_rows=True) == image and calls


def test_warm_frontier_requires_all_slots_and_does_not_consume_images(sample):
    from types import SimpleNamespace

    from plugins.qt_frontend.widgets.history_scene import _covered_ahead

    widget, image, _ = sample
    slots = [QWidget(widget) for _ in range(3)]
    msg = {"content": "原文", "role": "assistant"}
    chat = SimpleNamespace(
        _history_motion=(1, 2000), _batch_placeholders=dict(enumerate(slots)), _message_batch=[[msg]] * 3,
    )
    frame = history_frame.HistoryFrame(image, "原文", replay=True, incremental=True)
    frame.store(slots[1])
    assert not _covered_ahead(chat, (2, 2), widget)
    frame.store(slots[0])
    assert _covered_ahead(chat, (2, 2), widget)
    widget.resize(widget.width() + 1, widget.height())
    assert not _covered_ahead(chat, (2, 2), widget)
    assert history_frame.HistoryFrame.take(slots[0], msg) is frame
    assert history_frame.HistoryFrame.take(slots[1], msg) is frame


def test_incremental_strips_replay_before_and_after_source_mutation(sample):
    from PyQt5.QtGui import QPainter

    widget, image, _ = sample
    frame = history_frame.HistoryFrame(image, "原文", replay=True, incremental=True)
    source = frame.decode(widget, share_rows=True)
    assert source == image
    for changed in (False, True):
        if changed:
            source.fill(0xFF112233)
        canvas = QImage(image.size(), image.format())
        canvas.setDevicePixelRatio(image.devicePixelRatioF())
        painter = QPainter(canvas)
        painter.setCompositionMode(QPainter.CompositionMode_Source)
        frame.data.paint(painter, widget.rect(), image.width(), image.devicePixelRatioF())
        painter.end()
        assert canvas == image


def test_detached_commands_replay_exact_strips_after_source_is_gone(sample):
    from PyQt5.QtCore import QRect
    from PyQt5.QtGui import QPainter

    target, image, _ = sample
    original = image.copy()
    frame = history_frame.HistoryFrame(image, "原文", replay=True)
    twin = history_frame.HistoryFrame(image, "另一卡", replay=True)
    assert len(frame.data.commands) >= 2
    assert all(a[2] is b[2] for a, b in zip(frame.data.commands, twin.data.commands))
    image.fill(0)
    assert frame.decode(target) == original
    painter = QPainter(image)
    painter.setCompositionMode(QPainter.CompositionMode_Source)
    split = target.height() // 2
    for rect in (QRect(0, 0, target.width(), split), QRect(0, split, target.width(), target.height() - split)):
        painter.setClipRect(rect)
        frame.data.paint(painter, rect, frame.size.width(), frame.ratio)
    painter.end()
    assert image == original
    target.resize(target.width() + 1, target.height())
    assert frame.decode(target) is None


def test_mixed_pages_borrow_measured_rows_only_once(qtbot):
    from types import SimpleNamespace
    from weakref import ref

    from plugins.qt_frontend.widgets.history_scene import can_reserve, reserve_mixed_rows

    messages = [{"role": "assistant", "content": "正文" * count} for count in (12, 72, 92)]
    assert not can_reserve(dict(messages[0], content="<svg>图</svg>"))
    assert not can_reserve(dict(messages[0], tool_calls=[{}]))
    assert not can_reserve(dict(messages[0], content="![图片](url)"))
    watch = SimpleNamespace(members=[])
    body = SimpleNamespace(_servo_scroll_watch=watch)
    chat = SimpleNamespace(chat_container=body, _message_batch=[[msg] for msg in messages])
    changes = []
    views = []
    for i, message in enumerate(messages):
        view = QWidget()
        qtbot.addWidget(view)
        views.append(view)
        view.resize(500, 140 + 100 * i)
        view._source_message = message
        view._frames_paused = i == 1
        view._scene_replay = view._is_history = True
        view._streaming = i == 2
        view._resize_page = lambda i=i: changes.append(i)
        watch.members.append(SimpleNamespace(_view=ref(view), _card=ref(view)))
    reserve_mixed_rows(chat, (0, 1))
    reserve_mixed_rows(chat, (1, 2))
    assert changes == [0]
    assert views[0]._reserve_rows == views[1]._reserve_rows == 240
    assert views[0].height() == 140 and not hasattr(views[2], "_reserve_rows")


def test_reserved_rows_are_never_replayed(sample):
    target, image, _ = sample
    target.resize(target.width(), 99)
    rows = round(target.height() * image.devicePixelRatioF())
    frame = history_frame.HistoryFrame(image, "混排", replay=True, rows=rows)
    assert frame.decode(target) == image.copy(0, 0, image.width(), rows)
    assert frame.data.commands[-1][1] == rows
    with pytest.raises(ValueError):
        history_frame.HistoryFrame(image, "错误高度", replay=True, rows=image.height() + 1)


def test_retained_pixels_round_trip_without_scaling(sample):
    target, image, frame = sample
    frame.store(target)
    message = {"content": "原文"}
    restored = frame.take(target, message)
    assert restored is frame and restored.decode(target) == image
    assert frame.take(target, message) is None
    target.resize(target.width() + 1, target.height())
    assert restored.decode(target) is None


def test_retained_pixels_are_bound_to_slot_content_and_style(sample, qtbot, monkeypatch):
    target, _, frame = sample
    other = QWidget()
    qtbot.addWidget(other)
    frame.store(target)
    assert frame.take(other, {"content": "原文"}) is None
    assert frame.take(target, {"content": "修改"}) is None
    frame.store(target)
    monkeypatch.setattr(history_frame, "_style", lambda: ("其他主题",))
    assert frame.take(target, {"content": "原文"}) is None


def test_retained_pixels_have_process_budget(sample, monkeypatch, qtbot):
    target, _, frame = sample
    other = QWidget()
    qtbot.addWidget(other)
    monkeypatch.setattr(history_frame, "_LIMIT", len(frame.data) + 1)
    frame.store(target)
    frame.store(other)
    assert frame.take(target, {"content": "原文"}) is None
    assert frame.take(other, {"content": "原文"}) is frame
