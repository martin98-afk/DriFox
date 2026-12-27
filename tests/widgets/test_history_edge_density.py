"""长历史刻度的分组、细选、批次定位和绘制回归。"""

from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt5.QtGui import QMouseEvent, QWheelEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
from plugins.qt_frontend.widgets.question_edge_navigator import (
    QuestionBatchIndex,
    QuestionEdgeNavigator,
    QuestionPreview,
    locate_question_batch,
    question_previews,
)


@pytest.fixture
def dense(qtbot, qapp):
    viewport = QWidget()
    qtbot.addWidget(viewport)
    viewport.resize(640, 480)
    viewport.show()
    edge = QuestionEdgeNavigator(viewport)
    rows = [QuestionPreview(f"问题 {i}", str(i), ["回复" * (40 if i % 2 else 1)]) for i in range(10003)]
    edge.set_questions(rows, "dense")
    edge.set_bookmarks({"4803", "4809", "9999"})
    edge.set_reading(5000)
    qapp.processEvents()
    edge.setFocus()
    edge.expand(keyboard=True)
    edge.anim.setCurrentTime(edge.anim.duration())
    return edge


def test_drag_then_wheel_and_activate(dense, qapp):
    edge = dense
    assert edge.opened and edge.preview.isVisible()
    selected = []
    edge.questionClicked.connect(selected.append)
    card = edge.preview
    start, end = edge.slot_bounds(edge.slot_for_row(edge.current))
    assert card.scrub_rect.isValid() and card.track_labels
    y = card.scrub_rect.center().y()
    point = QPoint(card.track_left, y)
    origin = card.pos()
    QTest.mousePress(card, Qt.LeftButton, pos=point)
    assert edge.current == start
    point.setX(card.track_right)
    qapp.sendEvent(card, QMouseEvent(QEvent.MouseMove, QPointF(point), Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
    assert edge.current == end - 1
    edge._cursor_position = lambda: QPoint(-100, -100)
    edge._leave()
    assert edge.opened
    point = card.scrub_rect.center()
    QTest.mouseRelease(card, Qt.LeftButton, pos=point)
    middle = edge.current
    assert start < middle < end - 1 and not selected
    edge._cursor_position = lambda: card.mapToGlobal(point)
    wheel = QWheelEvent(
        QPointF(point),
        QPointF(card.mapToGlobal(point)),
        QPoint(),
        QPoint(0, -120),
        Qt.NoButton,
        Qt.NoModifier,
        Qt.NoScrollPhase,
        False,
    )
    qapp.sendEvent(card, wheel)
    assert edge.current == middle + 1 and card.pos() == origin
    assert card.title == f"问题 {middle + 1}" and str(middle + 2) in card.caption
    # 检查轨道下方的实际文字像素，避免轨道的 NoPen 泄漏导致正文消失。
    image = card.grab().toImage()
    ratio = image.devicePixelRatio()
    assert card.body and any(
        image.pixelColor(round(x * ratio), round(y * ratio)) != edge.background
        for y in range(card.scrub_rect.bottom() + 6, card.height() - 15)
        for x in range(20, 54)
    )
    QTest.mouseClick(card, Qt.LeftButton, pos=QPoint(28, 24))
    assert selected == [middle + 1] and edge.reading == 5000


def test_resize_repartitions_without_losing_bookmarks(dense, qapp):
    edge = dense
    for width, height in [(640, 480), (194, 340), (580, 830)]:
        edge.viewport.resize(width, height)
        qapp.processEvents()
        assert edge.count_visible() == (height * 2 // 3 - 10) // 12
        assert edge.preview.scrub_rect.isValid()
        assert edge.preview.track_labels == (width > 200)
        if width == 194:
            assert "5001/10003" in edge.preview.caption.replace(" ", "")
        previous = 0
        for slot in range(edge.count_visible()):
            start, end = edge.slot_bounds(slot)
            assert previous == start and edge.slot_for_row(start) == edge.slot_for_row(end - 1) == slot
            mark = next((i for i in (4803, 4809, 9999) if start <= i < end), None)
            assert edge.bookmark_in_slot(slot) == mark
            previous = end
        assert previous == len(edge.rows)
    slot = edge.slot_for_row(edge.current)
    QTest.keyClick(edge, Qt.Key_PageDown)
    assert edge.slot_for_row(edge.current) == slot + 1
    QTest.keyClick(edge, Qt.Key_PageUp)
    assert edge.current == 5000
    edge.set_questions(edge.rows[:3], "short")
    edge.expand(keyboard=True)
    edge.anim.setCurrentTime(edge.anim.duration())
    assert not edge.preview.scrub_rect.isValid() and not edge.preview.caption


def test_turn_index_is_bound_to_batches_and_rejects_ambiguous_ids():
    class Batches(list):
        scans = 0

        def __iter__(self):
            self.scans += 1
            return super().__iter__()

    batches = Batches(
        [
            [{"role": "user", "_turn_id": "repeat"}],
            [{"role": "assistant", "content": "答复"}],
            [{"role": "user", "_turn_id": "target", "_hook_injected": True}],
            [{"role": "user", "_turn_id": "repeat"}],
            [{"role": "user", "_turn_id": "target"}],
        ]
    )
    host = SimpleNamespace(_message_batch=batches)
    OpenAIChatToolWindow._build_user_prefix_cache(host)
    index = host._question_batch_index
    assert host._user_prefix_cache == [0, 1, 1, 2, 3, 4]
    assert locate_question_batch(batches, "turn:repeat", batch_index=index) is None
    assert locate_question_batch(batches, "turn:target", batch_index=index) == 4
    assert batches.scans == 1
    assert locate_question_batch(batches[::-1], "turn:target", batch_index=index) == 0
    batches[1], batches[4] = batches[4], batches[1]
    assert locate_question_batch(batches, "turn:target", batch_index=index) == 1
    batches.append([{"role": "user", "_turn_id": "target"}])
    assert locate_question_batch(batches, "turn:target", batch_index=index) is None


def test_legacy_jump_verifies_timestamp_digest_and_occurrence():
    messages = [
        {"role": "user", "content": "继续", "timestamp": "2026/12/26 12:05"},
        {"role": "user", "content": "继续", "ts_ms": 42},
        {"role": "user", "content": "继续", "ts_ms": 42},
        {"role": "user", "content": "无时间戳"},
    ]
    rows = question_previews(messages)
    batches = [[m] for m in messages]
    index = QuestionBatchIndex(batches)
    assert [locate_question_batch(batches, row.key, batch_index=index) for row in rows] == [0, 1, 2, 3]
    messages[0]["content"] = "改写过的问题"
    assert locate_question_batch(batches, rows[0].key, batch_index=index) is None
