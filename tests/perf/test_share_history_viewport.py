"""工作台分享历史的首屏、查找、恢复和跳到末条。"""

from importlib import import_module
from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent

pytestmark = pytest.mark.perf


def test_history_filter_and_scroll(qapp, qtbot, monkeypatch):
    ui = import_module("plugins.share-history.ui.cards")
    card = ui.ShareHistoryCard()
    qtbot.addWidget(card)
    monkeypatch.setattr(card, "_load_records", lambda: None)
    monkeypatch.setattr(ui, "records_signature", lambda: None)
    card.resize(450, 640)
    card.show()
    qapp.processEvents()
    records = [
        dict(
            id=i,
            title=f"对话记录 {i:03d}",
            format="json",
            upload_url="https://example.test/record",
            created_at="2026-12-26 10:00:00",
            extra_info={"project": "DriFox", "msg_count": 8},
        )
        for i in range(500)
    ]

    def measure(action):
        start = perf_counter()
        action()
        for _ in range(4):
            qapp.processEvents()
        card.grab()
        elapsed = (perf_counter() - start) * 1000
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        return elapsed

    def mounted():
        return len(card._content.findChildren(ui._RecordItem))

    first = measure(lambda: card._on_records_loaded(records))
    print(f"500 条分享记录首屏 {first:.2f} ms  挂载 {mounted()} 行")
    bar = card._scroll.verticalScrollBar()
    assert bar.maximum() > 0
    last = measure(lambda: bar.setValue(bar.maximum()))
    assert any(row._record["id"] == 499 and row.isVisible() for row in card._content.findChildren(ui._RecordItem))
    print(f"直达末条 {last:.2f} ms  挂载 {mounted()} 行")
    search, reset = [], []
    for _ in range(6):
        search.append(measure(lambda: card._search_input.setText("049")))
        reset.append(measure(card._search_input.clear))
    print(f"筛选中位 {median(search):.2f} ms  清空中位 {median(reset):.2f} ms")
    assert len(card._all_records) == 500
    jumps = [measure(lambda: bar.setValue(round(bar.maximum() * fraction / 40))) for fraction in range(41)]
    print(f"连续拖动 41 个位置，中位 {median(jumps):.2f} ms  P95 {sorted(jumps)[38]:.2f} ms  挂载 {mounted()} 行")
