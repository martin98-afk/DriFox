"""测量排队消息编辑、刷新和换序，包括布局与一次事件处理。"""

from statistics import median
from time import perf_counter_ns

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtWidgets import QVBoxLayout, QWidget

from plugins.qt_frontend.widgets.cards.floating.queue_message_card import QueueMessageCard

pytestmark = pytest.mark.perf


@pytest.mark.parametrize("count", [4, 48])
def test_refresh_and_edit_queue(qapp, qtbot, count):
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(670, 208)
    card = QueueMessageCard(host)
    QVBoxLayout(host).addWidget(card)
    entries = [{"id": str(i), "text": f"第 {i} 项 " + "多行草稿 0123456789\n" * 150} for i in range(count)]
    card.set_entries(entries)
    card.show_card()
    host.show()
    qapp.processEvents()
    row = card._rows()[0]

    def measure(label, action):
        values = []
        for i in range(23):
            start = perf_counter_ns()
            action(i)
            qapp.processEvents()
            values.append((perf_counter_ns() - start) / 1e6)
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        times = sorted(values[3:])
        print(f"{count} 条排队消息{label} 中位 {median(times):.3f} ms  P95 {times[-2]:.3f} ms")

    def edit(_):
        card._begin_edit(row)
        assert card._editor is not None and card._editor.text() == entries[0]["text"]
        card._cancel_edit()

    def reorder(_):
        entries[1], entries[2] = entries[2], entries[1]
        card.set_entries(entries)

    measure("同步", lambda _: card.set_entries(entries))
    measure("交换两行", reorder)
    measure("编辑再取消", edit)
    assert [r.property("msg_id") for r in card._rows()] == [e["id"] for e in entries]
    assert card._rows()[0] is row


@pytest.mark.parametrize("line, count", [("多行草稿 0123456789\n", 150), ("多行草稿\n", 6800)])
def test_long_queue_typing(qapp, qtbot, line, count):
    """包含实际显示与抓图，再取消全选、输入 3 键，检查文末未截断。"""
    from PyQt5.QtCore import Qt

    card = QueueMessageCard()
    qtbot.addWidget(card)
    card.resize(800, 100)
    card.show_card()
    text = line * count + "最后一行"
    card.set_entries([{"text": text, "id": "1"}])
    qapp.processEvents()
    opening, typing = [], []
    for _ in range(7):
        start = perf_counter_ns()
        card._begin_edit(card._rows()[0])
        editor = card._editor
        assert editor is not None
        qapp.processEvents()
        assert not editor.grab().isNull()
        ready = perf_counter_ns()
        qtbot.keyClick(editor, Qt.Key.Key_Right)
        qtbot.keyClicks(editor, "abc")
        qapp.processEvents()
        typing.append((perf_counter_ns() - ready) / 1e6)
        opening.append((ready - start) / 1e6)
        assert editor.text() == text + "abc"
        card._cancel_edit()
        qapp.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    print(f"{count} 行排队编辑中位耗时，打开至抓图 {median(opening):.3f} ms，定位并输入三键 {median(typing):.3f} ms")
