"""首次 Enter 先定位目标，再给其余卡片高亮，避免两次布局同一段长日志。"""

from types import SimpleNamespace

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
from plugins.qt_frontend.widgets.message_search import MessageSearchBar


@pytest.mark.parametrize("reverse", [False, True])
def test_submit_highlights_target_once_before_other_cards(qtbot, reverse):
    bar = MessageSearchBar()
    qtbot.addWidget(bar)
    bar.show_search()
    calls = []

    def make_card(i):
        def highlight(query, *, scroll, occurrence_index=None, **_):
            calls.append((i, query, scroll, occurrence_index))

        return SimpleNamespace(role="assistant", ensure_rendered=lambda: None, apply_search_highlight=highlight)

    chat = SimpleNamespace(
        _message_search_bar=bar,
        _message_batch=[[{"role": "assistant", "content": "log " * 10000}] for _ in range(2)],
        _batch_cards=[[make_card(i)] for i in range(2)],
        _start_question_card_jump=lambda card, offset: None,
    )
    chat._apply_message_search_highlight = lambda q: OpenAIChatToolWindow._apply_message_search_highlight(chat, q)
    chat._navigate_message_search = lambda step: OpenAIChatToolWindow._navigate_message_search(chat, step)
    bar.queryChanged.connect(lambda text: OpenAIChatToolWindow._on_message_search_query(chat, text))
    bar.nextRequested.connect(lambda: chat._navigate_message_search(1))
    bar.previousRequested.connect(lambda: chat._navigate_message_search(-1))
    bar.input.setText("log")
    modifiers = Qt.ShiftModifier if reverse else Qt.NoModifier
    QTest.keyClick(bar.input, Qt.Key_Return, modifiers)
    qtbot.waitUntil(lambda: bar._work is None)
    target = int(reverse)
    assert calls == [(target, "log", True, 9999 if reverse else 0), (1 - target, "log", False, None)]
    QTest.keyClick(bar.input, Qt.Key_Return, modifiers)
    assert calls[-1] == (target, "log", True, 9998 if reverse else 1)
    assert len(calls) == 3
