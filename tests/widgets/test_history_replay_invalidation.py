"""长历史首屏、占位和原图复用的失效边界。"""

from types import SimpleNamespace

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QEvent
from PyQt5.QtGui import QImage
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets import history_frame
from plugins.qt_frontend.widgets.history_first_paint import HistoryFirstPaintGate


class Slot:
    pass


@pytest.mark.parametrize("old_id", ["old", "new"])
def test_reentrant_history_switch_discards_previous_sample(qtbot, old_id):
    parent = QWidget()
    qtbot.addWidget(parent)
    revealed = []

    def switch_session():
        gate.begin("new")
        return {"session_id": old_id, "away": True}

    gate = HistoryFirstPaintGate(lambda: parent, switch_session, revealed.append)
    gate.begin(old_id)
    gate._tick()
    assert gate.session_id == "new" and gate.is_waiting and gate.cover_visible()
    assert not revealed
    gate.cancel()


def test_destroyed_cover_does_not_handle_resize_or_reveal_a_stale_session(qtbot):
    parent = QWidget()
    qtbot.addWidget(parent)
    revealed = []
    gate = HistoryFirstPaintGate(lambda: parent, lambda: {"session_id": "old", "away": True}, revealed.append)
    gate.begin("old")
    sip.delete(gate._cover)
    assert not gate.cover_visible() and not gate.hint_text() and not gate.cover_style()
    assert not gate.eventFilter(parent, QEvent(QEvent.Resize))
    gate._tick()
    assert not gate.is_waiting and not revealed


def test_runtime_limit_applies_even_when_new_frame_is_too_large():
    frames = history_frame.FrameStore(10)
    slots = [Slot(), Slot()]
    frame = SimpleNamespace(data=bytes(5))
    frames.put(slots[0], frame)
    frames.budget = 4
    frames.put(slots[1], frame)
    assert frames.used == 0 and frames.get(slots[0]) is None


def test_replacing_history_slot_reserves_only_the_difference(qapp, monkeypatch):
    image = QImage(96, 12, QImage.Format_ARGB32_Premultiplied)
    image.fill(0)
    frame = history_frame.HistoryFrame(image, "正文")
    first, second = Slot(), Slot()
    monkeypatch.setattr(history_frame, "_LIMIT", len(frame.data) * 2)
    frame.store(first)
    frame.store(second)
    frame.store(second)
    for slot in (first, second):
        assert frame.take(slot, {"content": "正文"}) is frame


@pytest.mark.parametrize(
    "change", [{"role": "user"}, {"tool_calls": [{}]}, {"reasoning_content": "推理"}, {"_output_phase": "answer"}]
)
def test_plain_history_frame_expires_when_body_changes(qapp, change):
    image = QImage(96, 12, QImage.Format_ARGB32_Premultiplied)
    image.fill(0)
    frame = history_frame.HistoryFrame(image, "正文", replay=True)
    slot = Slot()
    frame.store(slot)
    message = {"role": "assistant", "content": "正文", **change}
    assert not frame.available(slot, message, 96, 1)
    assert frame.take(slot, message) is None


def test_duplicate_strips_share_only_identical_complete_images(qapp):
    image = QImage(512, 384, QImage.Format_ARGB32_Premultiplied)
    image.fill(0)
    frame, twin = [history_frame.HistoryFrame(image, "正文", replay=True, incremental=True) for _ in range(2)]
    first = frame.decode_verified(share_rows=True)
    second = twin.decode_verified(share_rows=True, immutable=True)
    assert first.cacheKey() == second.cacheKey()
    second.fill(0xFF123456)
    assert first == image and second != image
    changed = image.copy()
    changed.setPixel(1, 200, 0xFFABCDEF)
    other = history_frame.HistoryFrame(changed, "更新", replay=True, incremental=True)
    third = other.decode_verified(share_rows=True, immutable=True)
    assert third == changed
    assert twin.decode_verified(share_rows=True, immutable=True) == image


@pytest.mark.parametrize("replay", [False, True])
def test_history_frame_omits_row_padding_and_reserved_height(qapp, replay):
    width, height, rows = 65, 193, 157
    pixels = b"".join(bytes((y, 9, 10, 255)) * width + bytes(12) for y in range(height))
    image = QImage(pixels, width, height, width * 4 + 12, QImage.Format_ARGB32_Premultiplied)
    frame = history_frame.HistoryFrame(image, "正文", replay=replay, rows=rows)
    assert frame.decode_verified() == image.copy(0, 0, width, rows)
