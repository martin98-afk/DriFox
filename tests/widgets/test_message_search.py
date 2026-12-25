# -*- coding: utf-8 -*-
"""消息列表内搜索的纯逻辑与交互回归。"""

from types import SimpleNamespace
from typing import Any

import pytest
from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QTextEdit

from app.widgets.message_search import (
    MessageSearchBar,
    collect_message_search_hits,
    count_query_matches,
    searchable_message_text,
)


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
        _message_search_bar=SimpleNamespace(
            set_result_count=lambda *values: calls.append(("count", *values)), result_label=SimpleNamespace(clear=lambda: None)
        ),
        _scroll_to_batch_index=lambda index: calls.append(("scroll", index)),
        _apply_message_search_highlight=lambda query: calls.append(("highlight", query)),
    )
    win._navigate_message_search = lambda direction: OpenAIChatToolWindow._navigate_message_search(win, direction)
    OpenAIChatToolWindow._on_message_search_query(win, "alpha")
    assert win._message_search_hits == [(0, 0, 0), (0, 0, 1), (2, 0, 0)]
    assert ("count", 3) in calls
    OpenAIChatToolWindow._navigate_message_search(win, 1)
    OpenAIChatToolWindow._navigate_message_search(win, 1)
    OpenAIChatToolWindow._navigate_message_search(win, 1)
    assert [item for item in calls if item[0] == "scroll"] == [("scroll", 0), ("scroll", 0), ("scroll", 2), ("scroll", 0)]


def test_search_loads_unread_history_window_before_collecting_hits():
    from app.main_widget import OpenAIChatToolWindow

    calls = []
    win = SimpleNamespace(
        _history_window_active=True,
        _history_has_more_before=True,
        _history_loaded_start=120,
        _message_batch=[[{"role": "assistant", "content": "recent"}]],
        _batch_cards=[[]],
        _message_search_bar=SimpleNamespace(
            set_result_count=lambda *values: calls.append(("count", *values)), result_label=SimpleNamespace(clear=lambda: None)
        ),
        _apply_message_search_highlight=lambda query: calls.append(("highlight", query)),
        _restore_batch_ui=lambda index: None,
        _scroll_to_batch_index=lambda index: calls.append(("scroll", index)),
    )

    def load_more():
        win._message_batch = [
            [{"role": "user", "content": "old needle"}],
            *win._message_batch,
        ]
        win._batch_cards = [None, *win._batch_cards]
        win._history_loaded_start = 0
        win._history_has_more_before = False
        return True

    win._load_more_history_window = load_more
    win._load_all_history_for_search = lambda: OpenAIChatToolWindow._load_all_history_for_search(win)
    win._navigate_message_search = lambda direction: OpenAIChatToolWindow._navigate_message_search(win, direction)
    OpenAIChatToolWindow._on_message_search_query(win, "needle")

    assert win._message_search_hits == [(0, 0, 0)]
    assert ("count", 1) in calls


def test_searchable_message_text_handles_multimodal_content():
    message = {"content": [{"type": "text", "text": "alpha"}, {"type": "image_url", "image_url": {}}]}
    assert searchable_message_text(message) == "alpha"


def test_count_query_matches_is_case_insensitive_and_non_overlapping():
    assert count_query_matches("Alpha alpha ALPHA", "alpha") == 3
    assert count_query_matches("aaaa", "aa") == 2
    assert count_query_matches("text", "") == 0


def test_collect_message_search_hits_tracks_each_occurrence_in_order():
    batches = [[{"role": "user", "content": "a x a"}, {"role": "assistant", "content": "A"}]]
    assert collect_message_search_hits(batches, "a") == [(0, 0, 0), (0, 0, 1), (0, 1, 2)]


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


def test_search_restores_and_jumps_to_each_match_in_one_assistant_card():
    from app.main_widget import OpenAIChatToolWindow

    jumps, focused = [], []
    def highlight(query, *, scroll=False, occurrence_index=0, **kwargs):
        if scroll:
            focused.append(occurrence_index)

    card = SimpleNamespace(role="assistant", ensure_rendered=lambda: None, apply_search_highlight=highlight)
    win = SimpleNamespace(
        _message_batch=[[{"role": "assistant", "content": "fox fox"}, {"role": "assistant", "content": "fox"}]],
        _batch_cards=[None],
        _restore_batch_ui=lambda i: win._batch_cards.__setitem__(i, [card]),
        _start_question_card_jump=lambda card, offset=None: jumps.append(card),
        _scroll_to_batch_index=lambda i: None,
        _apply_message_search_highlight=lambda q: None,
    )
    win._navigate_message_search = lambda direction: OpenAIChatToolWindow._navigate_message_search(win, direction)
    OpenAIChatToolWindow._on_message_search_query(win, "fox")
    for direction in (1, 1, 1, -1):
        win._navigate_message_search(direction)
    assert jumps and all(target is card for target in jumps)
    assert focused == [0, 1, 2, 0, 2]


@pytest.fixture
def search_page(qtbot):
    from app.widgets.plugin_webview import WebView
    from app.widgets.servo_view import servo_host_path

    if servo_host_path() is None:
        pytest.skip("需要构建 drifox-servo-host")
    from PyQt5 import sip

    view = WebView()

    def load(html):
        with qtbot.waitSignal(view.loadFinished, timeout=15000):
            view.setHtml('<!doctype html><meta charset="utf-8">' + html)
        return view

    def evaluate(script):
        results = []
        view.page().runJavaScript(script, results.append)
        qtbot.waitUntil(lambda: bool(results))
        return results[0]

    yield load, evaluate
    sip.delete(view)


def test_search_crosses_inline_markup_and_preserves_links_on_clear(search_page):
    from app.widgets.message_card import MessageCard

    load, evaluate = search_page
    view = load('<div id="content-placeholder"><p>ab<strong>cd</strong><a href="#x">efg</a></p></div>')
    card = SimpleNamespace(role="assistant", viewer=view)
    original = evaluate("document.querySelector('p').innerHTML")
    MessageCard.apply_search_highlight(card, "bcdef", scroll=True)
    assert evaluate("Array.from(document.querySelectorAll('mark')).map(m=>m.textContent).join('')") == "bcdef"
    assert evaluate("document.querySelector('a').textContent") == "efg"
    MessageCard.apply_search_highlight(card, "")
    assert evaluate("document.querySelector('p').innerHTML") == original


def test_search_loads_only_target_in_collapsed_tool_group(search_page, qtbot):
    import base64
    import json

    from app.widgets.message_card import MessageCard
    from app.widgets.render_helpers import render_tool_block
    from tests.widgets.test_tool_block_open_path import TestSkeletonWiring

    load, evaluate = search_page
    view = load(TestSkeletonWiring._skeleton_html())
    shells = "".join(
        render_tool_block("demo", {}, "fox fox", True, tool_call_id=cid, collapsed=True)
        for cid in ("one", "two")
    )
    evaluate("""
        const root = document.getElementById('content-placeholder');
        root.innerHTML = '<p>fox</p><button class=\"dfx-group-button\" aria-expanded=\"false\"></button>' +
            '<div class=\"dfx-group-body\" data-group-hidden></div>';
        root.querySelector('.dfx-group-body').innerHTML = """ + json.dumps(shells))
    card = SimpleNamespace(role="assistant", viewer=view)
    offsets = []
    MessageCard.apply_search_highlight(
        card, "fox", scroll=True, occurrence_index=1, tool_call_id="two", on_position=offsets.append
    )
    assert evaluate("Array.from(document.querySelectorAll('[data-lazy-loading]')).map(n=>n.dataset.toolCallId)") == ["two"]
    payload = base64.b64encode(b"<pre>fox fox</pre>").decode()
    evaluate(f"window._fillToolBody('two', '{payload}')")
    qtbot.waitUntil(lambda: bool(offsets), timeout=3000)
    assert evaluate("document.querySelector('.dfx-group-button').getAttribute('aria-expanded')") == "true"
    assert evaluate("document.querySelector('.dfx-group-body').hasAttribute('data-group-hidden')") is False
    assert evaluate("document.querySelector('[data-dfx-find-active]').previousSibling.textContent") == " "
    assert evaluate("document.querySelector('[data-dfx-find-active]').closest('.tool-block').dataset.toolCallId") == "two"
    assert evaluate("document.querySelector('[data-dfx-find-active]').getBoundingClientRect().height") > 0


def test_assistant_jump_targets_lazy_tool_result(search_page, qtbot):
    import base64
    import json

    from app.widgets.message_card import MessageCard
    from app.widgets.render_helpers import render_tool_block
    from tests.widgets.test_tool_block_open_path import TestSkeletonWiring

    load, evaluate = search_page
    view = load(TestSkeletonWiring._skeleton_html())
    shell = render_tool_block("demo", {}, "fox fox", True, tool_call_id="target", collapsed=True)
    evaluate(
        "const root=document.getElementById('content-placeholder');"
        "root.innerHTML='<p>fox</p><button class=\"dfx-group-button\" aria-expanded=\"false\"></button>' +"
        "'<div class=\"dfx-group-body\" data-group-hidden></div>';"
        "root.querySelector('.dfx-group-body').innerHTML=" + json.dumps(shell)
    )
    card = SimpleNamespace(role="assistant", viewer=view)
    positions = []
    MessageCard.apply_search_highlight(
        card, "fox", scroll=True, occurrence_index=1, tool_call_id="target", on_position=positions.append
    )
    assert evaluate("document.querySelector('[data-lazy-loading]').dataset.toolCallId") == "target"
    payload = base64.b64encode(b"<pre>fox fox</pre>").decode()
    evaluate(f"window._fillToolBody('target', '{payload}')")
    qtbot.waitUntil(lambda: bool(positions), timeout=3000)
    assert evaluate("document.querySelector('.dfx-group-button').getAttribute('aria-expanded')") == "true"
    assert evaluate("document.querySelector('.dfx-group-body').hasAttribute('data-group-hidden')") is False
    assert evaluate("document.querySelector('[data-dfx-find-active]').textContent") == "fox"
    assert evaluate("document.querySelector('[data-dfx-find-active]').closest('.tool-block').dataset.toolCallId") == "target"
    assert evaluate("document.querySelector('[data-dfx-find-active]').getBoundingClientRect().height") > 0


def test_search_bar_is_owned_tool_window_for_gl_overlay(qapp):
    from PyQt5.QtWidgets import QWidget

    parent = QWidget()
    bar = MessageSearchBar(parent)
    assert bar.isWindow()
    assert bar.parentWidget() is parent
    assert bar.windowFlags() & Qt.Tool
    parent.move(20, 30)
    parent.resize(640, 480)
    area = QWidget(parent)
    area.setGeometry(30, 40, 500, 300)
    from app.main_widget import OpenAIChatToolWindow

    win = SimpleNamespace(_message_search_bar=bar, chat_scroll_area=area)
    OpenAIChatToolWindow._position_message_search_bar(win)
    assert bar.geometry().topLeft() == area.mapToGlobal(QPoint(10, 6))
    assert bar.width() == 480


def test_dense_results_preserve_tool_and_batch_offsets():
    hits = collect_message_search_hits(
        [
            [
                {"role": "assistant", "content": "a" * 10000},
                {"role": "tool", "content": "AA"},
                {"role": "assistant", "content": "a"},
            ],
            [{"role": "user", "content": "A"}],
        ],
        "a",
    )
    assert len(hits) == 10004
    assert hits[9999] == (0, 0, 9999)
    assert hits[10001] == (0, 1, 1)
    assert hits[10002] == (0, 2, 10000)
    assert hits[-1] == (1, 0, 0)
    with pytest.raises(IndexError):
        _ = hits[len(hits)]


def test_search_cancels_older_pages_when_cleared_or_hidden(qtbot):
    from app.main_widget import OpenAIChatToolWindow

    bar = MessageSearchBar()
    qtbot.addWidget(bar)
    bar.show_search()
    calls = []
    host: Any = SimpleNamespace(
        _message_search_bar=bar,
        _history_window_active=True,
        _history_has_more_before=True,
        _history_loaded_start=360,
        _message_batch=[],
        _apply_message_search_highlight=calls.append,
    )

    def read_page():
        calls.append(host._history_loaded_start)
        host._history_loaded_start -= 120
        host._history_has_more_before = host._history_loaded_start > 0

    host._load_more_history_window = read_page
    host._load_all_history_for_search = lambda: OpenAIChatToolWindow._load_all_history_for_search(host)
    bar.queryChanged.connect(lambda text: OpenAIChatToolWindow._on_message_search_query(host, text))
    bar.input.setText("旧查询")
    bar.next_button.click()
    assert calls == [360]
    bar.input.clear()
    qtbot.wait(20)
    assert calls == [360, ""]
    bar.input.setText("新查询")
    bar.previous_button.click()
    bar.hide()
    qtbot.wait(20)
    assert calls == [360, "", 240]
    assert not bar._work_timer.isActive()


def test_user_search_does_not_leave_selected_text(qtbot):
    from app.widgets.message_card import MessageCard

    edit = QTextEdit()
    qtbot.addWidget(edit)
    edit.setPlainText("a a")
    card: Any = SimpleNamespace(role="user", viewer=SimpleNamespace(text_edit=edit))
    MessageCard.apply_search_highlight(card, "a", scroll=True, occurrence_index=1)
    first, active = edit.extraSelections()
    assert first.format.background() != active.format.background()
    MessageCard.apply_search_highlight(card, "")
    assert not edit.extraSelections() and not edit.textCursor().hasSelection()


def test_dense_user_highlights_jump_after_emoji(qtbot):
    from app.widgets.message_card import MessageCard

    edit = QTextEdit()
    qtbot.addWidget(edit)
    edit.setPlainText("🐾 a " * 10000)
    card: Any = SimpleNamespace(role="user", viewer=SimpleNamespace(text_edit=edit))
    assert MessageCard.apply_search_highlight(card, "A", scroll=True, occurrence_index=9999) == 10000
    assert 0 < len(edit.extraSelections()) <= 256
    assert edit.extraSelections()[-1].cursor.selectedText() == "a"
    assert edit.textCursor().position() == 49999


def test_dense_web_highlights_preserve_text_and_reach_final_match(search_page):
    from app.widgets.message_card import MessageCard

    load, evaluate = search_page
    view = load("<p>" + "ab " * 10000 + "</p>")
    card: Any = SimpleNamespace(role="assistant", viewer=view)
    MessageCard.apply_search_highlight(card, "ab")
    assert evaluate("document.querySelectorAll('mark').length") == 256
    MessageCard.apply_search_highlight(card, "ab", scroll=True, occurrence_index=9999)
    assert evaluate("document.querySelector('[data-dfx-find-active]').nextSibling.textContent") == " "
    MessageCard.apply_search_highlight(card, "")
    assert evaluate("document.querySelector('p').textContent === 'ab '.repeat(10000)") is True
