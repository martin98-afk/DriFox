"""测量在防抖到期前按 Shift+Enter 到 Servo 返回最后一处匹配位置的时间。"""

from statistics import median
from time import perf_counter
from types import SimpleNamespace

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
from plugins.qt_frontend.widgets.message_card import MessageCard
from plugins.qt_frontend.widgets.message_search import MessageSearchBar
from plugins.qt_frontend.widgets.plugin_webview import WebView
from plugins.qt_frontend.widgets.servo_view import servo_host_path


@pytest.mark.perf
@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_reverse_search_from_input(qtbot):
    bar = MessageSearchBar()
    qtbot.addWidget(bar)
    view = WebView()
    qtbot.addWidget(view)
    view.resize(680, 480)
    view.show()
    bar.show_search()
    text = "🐾 log " * 10000
    positions = []
    card = SimpleNamespace(role="assistant", viewer=view, ensure_rendered=lambda: None)
    card.apply_search_highlight = lambda *a, **k: MessageCard.apply_search_highlight(card, *a, **k)
    chat = SimpleNamespace(
        _message_search_bar=bar,
        _message_batch=[[{"role": "assistant", "content": text}]],
        _batch_cards=[[card]],
        _start_question_card_jump=lambda card, offset: None,
        _position_search_match=lambda target, y: positions.append((target, y, perf_counter())),
    )
    chat._apply_message_search_highlight = lambda q: OpenAIChatToolWindow._apply_message_search_highlight(chat, q)
    chat._navigate_message_search = lambda step: OpenAIChatToolWindow._navigate_message_search(chat, step)
    bar.queryChanged.connect(lambda text: OpenAIChatToolWindow._on_message_search_query(chat, text))
    bar.previousRequested.connect(lambda: chat._navigate_message_search(-1))
    samples = []
    for _ in range(6):
        bar.input.clear()
        with qtbot.waitSignal(view.loadFinished, timeout=10000):
            view.setHtml('<!doctype html><meta charset="utf-8"><p>' + text + "</p>")
        ready = []
        view.page().runJavaScript("document.body.offsetHeight", ready.append)
        qtbot.waitUntil(lambda: bool(ready))
        positions.clear()
        bar.input.setText("log")
        start = perf_counter()
        QTest.keyClick(bar.input, Qt.Key_Return, Qt.ShiftModifier)
        qtbot.waitUntil(lambda: bool(positions), timeout=10000)
        assert chat._message_search_hit_index == 9999
        target, top, end = positions.pop()
        assert target is card and top >= 0
        samples.append((end - start) * 1000)
    print(f"一万处匹配 Shift+Enter 至定位回调 中位 {median(samples[1:]):.2f} ms  明细 {samples}")
