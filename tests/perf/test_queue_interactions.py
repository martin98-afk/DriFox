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
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        times = sorted(values[3:])
        print(f"{count} 条排队消息{label} 中位 {median(times):.3f} ms  P95 {times[-2]:.3f} ms")

    def edit(_):
        card._begin_edit(row)
        assert card._editor.text() == entries[0]["text"]
        card._cancel_edit()

    def reorder(_):
        entries[1], entries[2] = entries[2], entries[1]
        card.set_entries(entries)

    measure("同步", lambda _: card.set_entries(entries))
    measure("交换两行", reorder)
    measure("编辑再取消", edit)
    assert [r.property("msg_id") for r in card._rows()] == [e["id"] for e in entries]
    assert card._rows()[0] is row
