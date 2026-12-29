# -*- coding: utf-8 -*-
"""消息列表内搜索的纯逻辑与交互回归。"""

from types import SimpleNamespace
from typing import Any

import pytest
from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QTextEdit

from plugins.qt_frontend.widgets.message_search import (
    MessageSearchBar,
    collect_message_search_hits,
    count_query_matches,
    searchable_message_text,
)


def test_main_widget_search_collects_batches_and_navigates(monkeypatch):
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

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
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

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
    from plugins.qt_frontend.widgets.message_card import MessageCard

    edit = QTextEdit()
    edit.setPlainText("alpha beta alpha")
    card = SimpleNamespace(role="user", viewer=SimpleNamespace(text_edit=edit))
    assert MessageCard.apply_search_highlight(card, "alpha") == 2
    assert len(edit.extraSelections()) == 2
    assert MessageCard.apply_search_highlight(card, "") == 0
    assert edit.extraSelections() == []


def test_search_restores_and_jumps_to_each_match_in_one_assistant_card():
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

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
    from plugins.qt_frontend.widgets.plugin_webview import WebView
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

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
    from plugins.qt_frontend.widgets.message_card import MessageCard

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

    from plugins.qt_frontend.widgets.message_card import MessageCard
    from plugins.qt_frontend.widgets.render_helpers import render_tool_block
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

    from plugins.qt_frontend.widgets.message_card import MessageCard
    from plugins.qt_frontend.widgets.render_helpers import render_tool_block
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
    assert bar.windowFlags() & Qt.NoDropShadowWindowHint
    assert bar.testAttribute(Qt.WA_TranslucentBackground)
    parent.move(20, 30)
    parent.resize(640, 480)
    area = QWidget(parent)
    area.setGeometry(30, 40, 500, 300)
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    win = SimpleNamespace(_message_search_bar=bar, chat_scroll_area=area)
    OpenAIChatToolWindow._position_message_search_bar(win)
    assert bar.geometry().topLeft() == area.mapToGlobal(QPoint(10, 6))
    assert bar.width() == 480
    bar.show_search()
    image = bar.grab().toImage()
    for x in (0, image.width() - 1):
        for y in (0, image.height() - 1):
            assert image.pixelColor(x, y).alpha() == 0
    # 透明顶层窗口仍须画出完整的底色与圆角边框。
    assert image.pixelColor(image.width() // 2, 0).alpha() > 0
    assert image.pixelColor(image.width() // 2, 3).alpha() >= 230
    bar.reset_search()


def test_find_uses_full_answer_coordinates_and_skips_reasoning(search_page):
    from plugins.qt_frontend.widgets.message_search import search_highlight_script

    load, js = search_page
    load(
        "<style>body{position:fixed;top:-2100px;margin:0}</style>"
        '<div data-block-kind="reasoning">搜索</div><p>搜索一</p><p style="margin-top:3200px">搜索二</p>'
    )
    js("document.documentElement.classList.add('dfx-full-card')")
    for index, shift in ((1, 2100), (0, 0), (1, 1850)):
        js(f"document.body.style.top='-{shift}px'")
        top = js(search_highlight_script("搜索", index))
        assert (
            js("document.querySelector('[data-dfx-find-active]').parentNode.textContent") == ("搜索一", "搜索二")[index]
        )
        assert top == pytest.approx(
            js(f"document.querySelectorAll('p')[{index}].firstChild.getBoundingClientRect().top") + shift
        )


def test_find_reveals_only_missing_tool_result_and_removes_excerpt(search_page):
    from plugins.qt_frontend.widgets.message_search import search_highlight_script

    load, js = search_page
    load(
        '<div class="tool-block" data-tool-call-id="read"><span class="tool-result-preview">fox</span></div>'
        '<div class="tool-block" data-tool-call-id="log"><div class="tool-block__body"><pre>fox</pre></div></div>'
    )
    original = js("document.body.innerHTML")
    text = "fox" + "第一行\n" * 10000 + "<img>FOX 尾部"
    for tool in ("read", "log"):
        assert js(search_highlight_script("fox", 1, tool, text)) is not None
        assert js("document.querySelectorAll('.dfx-find-excerpt').length") == 1
        assert js("document.querySelector('.dfx-find-excerpt').textContent") == "…第一行\n<img>FOX 尾部"
        assert not js("!!document.querySelector('img')")
        assert js("document.querySelector('[data-dfx-find-active]').textContent") == "FOX"
    assert js(search_highlight_script("fox", 0, "log", text)) is not None
    assert not js("!!document.querySelector('.dfx-find-excerpt')")
    assert js("!!document.querySelector('pre [data-dfx-find-active]')")
    js(search_highlight_script("fox", 0, "read", "fox"))
    js(search_highlight_script("", -1))
    assert js("document.body.innerHTML") == original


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
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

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
    from plugins.qt_frontend.widgets.message_card import MessageCard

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
    from plugins.qt_frontend.widgets.message_card import MessageCard

    edit = QTextEdit()
    qtbot.addWidget(edit)
    edit.setPlainText("🐾 a " * 10000)
    card: Any = SimpleNamespace(role="user", viewer=SimpleNamespace(text_edit=edit))
    assert MessageCard.apply_search_highlight(card, "A", scroll=True, occurrence_index=9999) == 10000
    assert 0 < len(edit.extraSelections()) <= 256
    assert edit.extraSelections()[-1].cursor.selectedText() == "a"
    assert edit.textCursor().position() == 49999


def test_dense_web_highlights_preserve_text_and_reach_final_match(search_page):
    from plugins.qt_frontend.widgets.message_card import MessageCard

    load, evaluate = search_page
    view = load("<p>" + "ab " * 10000 + "</p>")
    card: Any = SimpleNamespace(role="assistant", viewer=view)
    MessageCard.apply_search_highlight(card, "ab")
    assert evaluate("document.querySelectorAll('mark').length") == 256
    MessageCard.apply_search_highlight(card, "ab", scroll=True, occurrence_index=9999)
    assert evaluate("document.querySelector('[data-dfx-find-active]').nextSibling.textContent") == " "
    MessageCard.apply_search_highlight(card, "")
    assert evaluate("document.querySelector('p').textContent === 'ab '.repeat(10000)") is True


def test_dense_plain_search_keeps_changes_made_before_observer_callback(search_page):
    from plugins.qt_frontend.widgets.message_search import search_highlight_script

    load, js = search_page
    load("<p>" + "🐾 log " * 480 + "</p>")
    assert js(search_highlight_script("log", 470)) is not None
    assert js("document.body._dfxFindWindow.plain === document.querySelector('p')")
    assert js(search_highlight_script("log", 2)) is not None
    # 与清除高亮处于同一个 JS 任务，变更记录还没有投递给 MutationObserver。
    clear = search_highlight_script("", -1)
    js("document.querySelector('p').insertAdjacentHTML('beforeend', '<b>新内容</b>');" + clear)
    assert js("document.querySelector('p').textContent === '🐾 log '.repeat(480) + '新内容'")
    assert js("document.querySelector('p b').textContent") == "新内容"
    assert js("document.querySelectorAll('mark').length") == 0


def test_find_skips_dense_prefix_without_losing_split_match(search_page):
    from plugins.qt_frontend.widgets.message_search import search_highlight_script

    load, js = search_page
    load("<p>" + "abc " * 450 + "a<b>bc</b> abc</p>")
    assert js(search_highlight_script("abc", 450)) is not None
    assert js("Array.from(document.querySelectorAll('[data-dfx-find-active]'),m=>m.textContent).join('')") == "abc"
    js(search_highlight_script("", -1))
    assert js("document.querySelector('p').innerHTML === 'abc '.repeat(450) + 'a<b>bc</b> abc'")


def test_find_next_reuses_complete_inline_hits_and_invalidates_on_mutation(search_page):
    from plugins.qt_frontend.widgets.message_search import search_highlight_script

    load, js = search_page
    load("<p>a<b>bc</b> a<i>bc</i> abc</p>")
    assert js(search_highlight_script("abc", 0)) is not None
    js("window.firstPart=document.querySelector('mark');window.secondPart=document.querySelector('i mark')")
    assert js(search_highlight_script("abc", 1)) is not None
    assert js("firstPart.isConnected && secondPart.isConnected")
    assert js("!firstPart.hasAttribute('data-dfx-find-active')")
    assert js("document.querySelectorAll('mark[data-dfx-find-active]').length") == 2
    assert js("secondPart.hasAttribute('data-dfx-find-active')")
    js("document.querySelector('p').prepend('abc ');")
    assert js(search_highlight_script("abc", 1)) is not None
    assert js("document.querySelector('b mark').hasAttribute('data-dfx-find-active')")
    js(search_highlight_script("", -1))
    assert js("document.querySelector('p').innerHTML") == "abc a<b>bc</b> a<i>bc</i> abc"


def test_dense_next_handles_partial_hit_at_paint_limit(search_page):
    from plugins.qt_frontend.widgets.message_search import search_highlight_script

    load, js = search_page
    load("<p>" + "ab " * 255 + "a<b>b</b> ab</p>")
    js(search_highlight_script("ab", 0))
    js(search_highlight_script("ab", 255))
    assert js("Array.from(document.querySelectorAll('mark[data-dfx-find-active]'),m=>m.textContent).join('')") == "ab"
    js(search_highlight_script("ab", 256))
    assert js("document.querySelectorAll('mark[data-dfx-find-active]').length") == 1


def test_user_find_reuses_current_window_and_refreshes_after_edit(qtbot):
    from plugins.qt_frontend.widgets.message_card import MessageCard

    edit = QTextEdit()
    qtbot.addWidget(edit)
    edit.setPlainText("🐾 a " * 600)
    card: Any = SimpleNamespace(role="user", viewer=SimpleNamespace(text_edit=edit))

    def locate(i):
        return MessageCard.apply_search_highlight(card, "a", occurrence_index=i, scroll=True)

    assert locate(389) == 600
    cached = edit._dfx_find_matches
    assert locate(390) == 600
    assert edit._dfx_find_matches is cached
    assert edit.textCursor().position() == 390 * 5 + 4
    assert locate(10) == 600 and edit._dfx_find_matches is not cached
    assert edit.textCursor().position() == 54
    edit.setPlainText("abc a")
    assert locate(1) == 2 and edit.textCursor().position() == 5
    assert not edit.textCursor().hasSelection()
    MessageCard.apply_search_highlight(card, "")
    assert not edit.extraSelections() and edit._dfx_find_matches is None


def test_find_excludes_hidden_labels_and_tool_metadata(search_page):
    from plugins.qt_frontend.widgets.message_search import search_highlight_script

    load, js = search_page
    load(
        '<div aria-hidden="true"><em>needle</em></div><button>needle</button>'
        '<div class="tool-block"><span>needle</span><div class="result-row"><b>needle</b></div></div>'
        "<p><i>needle</i></p>"
    )
    js(search_highlight_script("needle", 0))
    assert js("document.querySelectorAll('mark').length") == 2
    assert js("document.querySelector('p i mark').hasAttribute('data-dfx-find-active')")
    js(search_highlight_script("needle", 0, 0))
    assert js("document.querySelector('.result-row b mark').hasAttribute('data-dfx-find-active')")


def test_search_at_minimum_width_keeps_navigation_and_exposes_count(qtbot):
    bar = MessageSearchBar()
    qtbot.addWidget(bar)
    bar.resize(180, 42)
    bar.show_search()
    assert not bar.next_button.isEnabled() and not bar.previous_button.isEnabled()
    bar.input.setText("代码审查")
    assert bar.next_button.isEnabled() and bar.previous_button.isEnabled()
    bar.set_result_count(17030, 17000)
    assert bar.width() == 180 and bar.input.width() >= 78
    assert bar.result_label.isHidden() and not bar._lens.isVisible()
    assert bar.input.accessibleDescription() == bar.input.toolTip() == "17000/17030"
    assert bar.close_button.geometry().right() < bar.width()
    bar.resize(510, 42)
    assert bar.result_label.isVisible() and bar._lens.isVisible()
    assert bar.input.toolTip() == "" and bar.result_label.text() == "17000/17030"
    bar.set_result_count(0)
    assert not bar.next_button.isEnabled() and not bar.previous_button.isEnabled()
    assert bar.close_button.isEnabled()
    bar.input.clear()
    assert bar.input.accessibleDescription() == ""


def test_search_progress_retargets_without_moving_the_input(qtbot, monkeypatch):
    from plugins.qt_frontend.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    bar = MessageSearchBar()
    qtbot.addWidget(bar)
    bar.resize(482, 42)
    bar.show_search("fox")
    width = bar.input.width()
    label = bar.result_label
    bar.set_result_count(60, 59)
    label._slide.setCurrentTime(label._slide.duration() // 3)
    frame = label._progress
    assert 0 < frame < 59 / 60
    bar.set_result_count(60, 1)
    assert label._progress == frame
    label._slide.setCurrentTime(label._slide.duration())
    assert label._progress == pytest.approx(1 / 60) and bar.input.width() == width
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    bar.set_result_count(60, 45)
    assert not label._slide.state() and label._progress == 0.75
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    bar.set_result_count(10000, 1)
    bar.resize(210, 42)
    assert not label._slide.state() and label._progress == pytest.approx(0.0001)
    bar.resize(482, 42)
    bar.layout().activate()
    wide_count = bar.input.width()
    bar.set_result_count(10000, 10000)
    bar.layout().activate()
    assert bar.input.width() == wide_count
    bar.reset_search()
    assert not label._slide.state() and label._progress == 0


@pytest.mark.parametrize(
    ("text", "query", "total"),
    [
        ("🐾 结论 " * 1200, "结论", 1200),
        ("AbA" * 1501, "aba", 1501),
        ("a" * 1025, "Aa", 512),
        ("İ ı i I " * 300, "i", 1200),
        ("🐾 错误码 ERR " * 1200, "错误码 err", 1200),
        ("日志 İ 日志 ı 日志 i 日志 I " * 300, "日志 i", 1200),
    ],
    # Windows 的 PYTEST_CURRENT_TEST 不能包含超过 32767 个字符的测试 ID。
    ids=["emoji", "latin", "overlap", "turkish", "mixed", "mixed-turkish"],
)
def test_user_search_counts_beyond_highlight_limit(qtbot, text, query, total):
    from plugins.qt_frontend.widgets.message_search import highlight_user_text

    edit = QTextEdit()
    qtbot.addWidget(edit)
    edit.setPlainText(text)
    for position in (0, 257, total - 1):
        assert highlight_user_text(edit, query, position) == total
        assert 0 < len(edit.extraSelections()) <= 256
        assert edit._dfx_find_matches.active >= 0
