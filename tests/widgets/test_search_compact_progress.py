"""会话搜索在狭窄聊天区域仍可输入，密集结果能正反向定位。"""

import re

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QTextDocument

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.message_search import MessageSearchBar, _match_start, _UserMatchWindow


@pytest.mark.parametrize(
    ("unit", "query"),
    [
        ("aaa", "aa"),
        ("-----🦊", "--"),
        ("ababaBa", "aba"),
        ("2026-02-02 🐾 ", "2026"),
        ("🐾 中文 ", "🐾"),
        ("结论结论结", "结论结"),
    ],
)
def test_overlapping_search_skips_dense_prefix(qapp, unit, query):
    text = unit * 2201
    matches = list(re.finditer(re.escape(query), text, re.IGNORECASE))
    doc = QTextDocument()
    doc.setPlainText(text)
    for index in (len(matches) // 2, len(matches) - 1):
        window = _UserMatchWindow.build(doc, query, index)
        start, skipped = _match_start(text.lower(), query, window.first)
        assert skipped > 0 and start <= matches[window.first].start()
        assert window.total == len(matches)
        cursor = window.selections[index - window.first].cursor
        match = matches[index]
        assert cursor.selectedText() == match.group()
        assert cursor.selectionStart() == len(text[: match.start()].encode("utf-16-le")) // 2


@pytest.mark.parametrize("motion", [False, True])
def test_narrow_bar_moves_progress_without_covering_query(qtbot, monkeypatch, motion):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: motion)
    bar = MessageSearchBar()
    qtbot.addWidget(bar)
    bar.resize(320, 42)
    bar.show_search("构建")
    bar._search_debounce.stop()
    bar.set_result_count(12, 12)
    assert bar.result_label.isVisible()
    total = 12345678
    bar.set_result_count(total, 1)
    layout = bar.layout()
    assert layout is not None
    layout.activate()
    assert bar.result_label.isHidden() and bar.input.width() >= 136
    assert not bar.result_label._slide.state()
    assert bar.input.toolTip() == bar.input.accessibleDescription() == f"1/{total}"
    track = bar._compact_track().toAlignedRect()
    first = bar.grab(track).toImage()
    bar.set_result_count(total, total)
    assert bar.grab(track).toImage() != first
    assert bar.input.toolTip() == f"{total}/{total}"
    steps = []
    bar.previousRequested.connect(lambda: steps.append(-1))
    qtbot.keyClick(bar.input, Qt.Key.Key_Up)
    assert steps == [-1] and bar.focusWidget() is bar.input
    for width in (180, 236, 280, 312, 336, 352, 372, 600):
        bar.resize(width, 42)
        assert bar.input.width() >= 78
        assert bar.close_button.geometry().right() < width
    assert bar.result_label.isVisible() and not bar.input.toolTip()
    assert bar.result_label.text() == f"{total}/{total}"
    assert bar.result_label._progress == 1
    bar.input.clear()
    assert not bar.result_label._progress and bar.input.accessibleDescription() == ""


@pytest.mark.parametrize("width", [180, 220, 320])
def test_no_results_remain_visible_without_shifting_the_query(qtbot, width):
    bar = MessageSearchBar()
    qtbot.addWidget(bar)
    bar.resize(width, 42)
    bar.show_search("构建")
    bar.set_result_count(12345678, 1)
    field = bar.input.geometry()
    assert bar.result_label.isHidden()
    bar.input.setText("构建记录")
    bar.set_result_count(0)
    assert bar._empty_notice.isVisible() and bar._empty_notice.text() == "未找到"
    assert bar._empty_notice.fontMetrics().horizontalAdvance("未找到") <= bar._empty_notice.width()
    assert bar.input.geometry() == field and bar.focusWidget() is bar.input
    assert not bar.next_button.isVisible() and not bar.previous_button.isVisible()
    assert bar.input.accessibleDescription() == "未找到"
    bar.resize(470, 42)
    assert bar.result_label.isVisible() and bar.result_label.text() == "未找到"
    assert bar.next_button.isVisible() and not bar.next_button.isEnabled() and not bar._empty_notice.isVisible()
    bar.resize(width, 42)
    bar.input.setText("构建")
    assert not bar._empty_notice.isVisible() and bar.next_button.isVisible() and bar.next_button.isEnabled()
