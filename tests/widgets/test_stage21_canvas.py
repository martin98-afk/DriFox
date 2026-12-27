"""第二十一阶段的只读交接、任务边界和历史正文校验。"""

from concurrent.futures import Future
from threading import Event

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QImage
import pytest

from plugins.qt_frontend.widgets import history_encode, servo_features
from plugins.qt_frontend.widgets.history_encode import PendingRows
from plugins.qt_frontend.widgets.history_frame import HistoryFrame
from plugins.qt_frontend.widgets.history_scene import RowEncoder, codec


@pytest.mark.parametrize("disabled", [None, 17, 18, 19, 20])
def test_local_session_default_honors_each_override(monkeypatch, disabled):
    monkeypatch.delenv("DRIFOX_SERVO_HOST", raising=False)
    for version in range(17, 21):
        monkeypatch.delenv(f"DRIFOX_STAGE{version}", raising=False)
    if disabled:
        monkeypatch.setenv(f"DRIFOX_STAGE{disabled}", "0")
    assert servo_features.session_rows_enabled() == (disabled is None)
    monkeypatch.setenv("DRIFOX_SERVO_HOST", "external")
    assert not servo_features.session_rows_enabled()
    for version in range(17, 21):
        monkeypatch.setenv(f"DRIFOX_STAGE{version}", "1")
    assert servo_features.session_rows_enabled()


def original(width=413, height=331):
    image = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.blue)
    for i in range(height):
        image.setPixel(i % width, i, 0xFF123456 + i)
    return image


@pytest.mark.skipif(not hasattr(codec, "ZstdCompressor"), reason="需要独立 zstd 帧")
@pytest.mark.parametrize("rows", [70, 196, 331])
def test_prepared_rows_match_after_partial_height(rows):
    image = original()
    workspace = RowEncoder()
    pending = workspace.pending = PendingRows()
    assert pending.prepare(image, 331)
    assert not pending.prepare(image, 331)
    next(iter(pending.items.values())).result(timeout=5)
    frame = HistoryFrame(image, "", replay=True, incremental=True, rows=rows, workspace=workspace)
    assert frame.data.decode(frame.size) == image.copy(0, 0, image.width(), rows)
    assert workspace.hits == sum(end <= rows for _, end, _ in HistoryFrame(image, "", replay=True).data.commands)
    assert not pending.items


@pytest.mark.skipif(not hasattr(codec, "ZstdCompressor"), reason="需要独立 zstd 帧")
def test_worker_cannot_publish_mutated_or_pending_image(monkeypatch):
    entered, finish = Event(), Event()
    encode = history_encode._encode

    def slow(snapshot, height):
        entered.set()
        assert finish.wait(5)
        return encode(snapshot, height)

    monkeypatch.setattr(history_encode, "_encode", slow)
    image = original()
    old = QImage(image)
    pending = PendingRows()
    try:
        assert pending.prepare(image, image.height())
        task = next(iter(pending.items.values()))
        assert entered.wait(5)
        image.fill(Qt.red)
        assert pending.take(image) is None
        assert pending.take(old) is None
        assert pending.prepare(image, image.height())
        second = next(iter(pending.items.values()))
        assert not pending.prepare(original(), image.height())
    finally:
        finish.set()
    assert task.result(timeout=5) == encode(old, old.height())
    second.result(timeout=5)
    assert pending.take(old) is None
    assert pending.take(image) == encode(image, image.height())


def test_large_and_failed_snapshots_use_synchronous_path():
    pending = PendingRows()
    assert not pending.prepare(original(512, 16), 17)
    assert not pending.prepare(original(2048, 1024), 1024)
    image = original()
    for abort in (False, True):
        task = Future()
        if abort:
            task.cancel()
        else:
            task.set_exception(RuntimeError("预压缩被中断"))
        pending.items[history_encode._identity(image)] = task
        assert pending.take(image) is None


def test_identical_frame_uses_read_only_storage_then_detaches():
    image = original()
    frame = HistoryFrame(image, "", replay=True, incremental=True)
    twin = HistoryFrame(image, "", replay=True, incremental=True)
    first = frame.data.decode(image.size(), share_rows=True)
    second = twin.data.decode(image.size(), share_rows=True, immutable=True)
    assert second.cacheKey() == first.cacheKey()
    second.fill(Qt.green)
    assert first == image and second != image
    assert twin.data.borrow_image(image.size(), 2) is None
    first.fill(Qt.red)
    assert twin.data.borrow_image(image.size(), 1) is None
    restored = twin.data.decode(image.size(), share_rows=True, immutable=True)
    assert restored == image
    key = restored.cacheKey()
    same = frame.data.decode(image.size(), share_rows=True, recycled=(restored, twin.data))
    assert same.cacheKey() == key and same == image


def test_borrow_requires_every_row_from_same_image():
    image = original()
    frame = HistoryFrame(image, "", replay=True, incremental=True)
    first = frame.data.decode(image.size(), share_rows=True)
    changed = image.copy()
    changed.setPixel(4, 195, 0xFF123499)
    other = HistoryFrame(changed, "", replay=True, incremental=True)
    second = other.data.decode(image.size(), share_rows=True, immutable=True)
    assert second == changed and first == image
    assert frame.data.borrow_image(image.size(), 1) is None


@pytest.mark.parametrize("text", ["中英文 ABC\n第二行", "换行" * 800, "https://example.org/" * 24])
def test_history_measurement_rechecks_width_content_and_font(qtbot, text):
    from plugins.qt_frontend.widgets.card_viewers import PlainTextViewer

    regular = PlainTextViewer(initial_cap=360)
    compact = PlainTextViewer(initial_cap=360)
    compact._fixed_history = True
    for v in (regular, compact):
        qtbot.addWidget(v)
        v.append_chunk(text)
        v.finish_streaming()
        v.show()
        v._do_resize_update()
    assert not compact._height_debounce_timer.isActive()
    assert compact.size() == regular.size()
    for width in (513, 239, 360):
        for v in (regular, compact):
            v.set_width_cap(width)
            v.set_text(text + str(width))
            font = v.text_edit.document().defaultFont()
            font.setPixelSize(18)
            v.text_edit.document().setDefaultFont(font)
            v._do_resize_update()
        assert compact.size() == regular.size()
        assert compact.text_edit.verticalScrollBarPolicy() == regular.text_edit.verticalScrollBarPolicy()
