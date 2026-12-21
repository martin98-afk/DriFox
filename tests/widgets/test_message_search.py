# -*- coding: utf-8 -*-
"""消息列表内搜索的纯逻辑与交互回归。"""

from types import SimpleNamespace

from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QTextEdit

from app.widgets.message_search import MessageSearchBar, count_query_matches, searchable_message_text


def test_main_widget_search_collects_batches_and_navigates(monkeypatch):
    from app.main_widget import OpenAIChatToolWindow

    calls = []
    win = SimpleNamespace(
        _message_batch=[
            [{"role": "user", "content": "alpha alpha"}],
            [{"role": "assistant", "content": "nothing"}],
            [{"role": "user", "content": "ALPHA"}],
        ],
        _batch_cards=[[], [], []],
        _message_search_bar=SimpleNamespace(set_result_count=lambda value: calls.append(("count", value))),
        _scroll_to_batch_index=lambda index: calls.append(("scroll", index)),
        _apply_message_search_highlight=lambda query: calls.append(("highlight", query)),
    )
    win._navigate_message_search = lambda direction: OpenAIChatToolWindow._navigate_message_search(win, direction)
    OpenAIChatToolWindow._on_message_search_query(win, "alpha")
    assert win._message_search_hit_batches == [0, 2]
    assert ("count", 3) in calls
    OpenAIChatToolWindow._navigate_message_search(win, 1)
    OpenAIChatToolWindow._navigate_message_search(win, 1)
    assert [item for item in calls if item[0] == "scroll"] == [("scroll", 0), ("scroll", 2), ("scroll", 0)]


def test_searchable_message_text_handles_multimodal_content():
    message = {"content": [{"type": "text", "text": "alpha"}, {"type": "image_url", "image_url": {}}]}
    assert searchable_message_text(message) == "alpha"


def test_count_query_matches_is_case_insensitive_and_non_overlapping():
    assert count_query_matches("Alpha alpha ALPHA", "alpha") == 3
    assert count_query_matches("aaaa", "aa") == 2
    assert count_query_matches("text", "") == 0


def test_search_bar_emits_query_and_navigation(qapp):
    bar = MessageSearchBar()
    changed, next_calls, previous_calls, closed = [], [], [], []
    bar.queryChanged.connect(changed.append)
    bar.nextRequested.connect(lambda: next_calls.append(True))
    bar.previousRequested.connect(lambda: previous_calls.append(True))
    bar.closed.connect(lambda: closed.append(True))
    bar.show_search("needle")
    bar.input.clear()
    QTest.keyClicks(bar.input, " x")
    QTest.keyClick(bar.input, Qt.Key_Return)
    QTest.keyClick(bar.input, Qt.Key_Return, Qt.ShiftModifier)
    QTest.keyClick(bar.input, Qt.Key_Escape)
    assert changed[-1] == " x"
    assert next_calls == [True]
    assert previous_calls == [True]
    assert closed == [True]


def test_search_bar_result_label():
    bar = MessageSearchBar()
    bar.set_result_count(4)
    assert bar.result_label.text() == "4 处命中"
    bar.set_result_count(0)
    assert bar.result_label.text() == "未找到"


def test_user_message_highlight_uses_extra_selections(qapp):
    from app.widgets.message_card import MessageCard

    edit = QTextEdit()
    edit.setPlainText("alpha beta alpha")
    card = SimpleNamespace(role="user", viewer=SimpleNamespace(text_edit=edit))
    assert MessageCard.apply_search_highlight(card, "alpha") == 2
    assert len(edit.extraSelections()) == 2
    assert MessageCard.apply_search_highlight(card, "") == 0
    assert edit.extraSelections() == []
