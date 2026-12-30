"""测量会话内搜索的提交和索引完成时间，不包含消息卡片排版。"""

from statistics import median
from time import perf_counter, thread_time
from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QEventLoop, Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
from plugins.qt_frontend.widgets.message_search import MessageSearchBar


def _measure_search(bar_class, on_query, text):
    bar = bar_class()
    bar.resize(470, 42)
    bar.show_search()
    host = SimpleNamespace(
        _message_search_bar=bar,
        _message_batch=[[{"role": "tool", "content": text}]],
        _batch_cards=[],
        _apply_message_search_highlight=lambda query: None,
    )
    host._navigate_message_search = lambda step: OpenAIChatToolWindow._navigate_message_search(host, step)
    bar.queryChanged.connect(lambda text: on_query(host, text))

    def measure():
        bar.input.clear()
        bar.input.setText("log")
        begin = perf_counter()
        cpu = thread_time()
        QTest.keyClick(bar.input, Qt.Key_Return)
        submit_cpu = thread_time() - cpu
        submit = perf_counter() - begin
        while bar._work is not None:
            QApplication.processEvents(QEventLoop.WaitForMoreEvents, 5)
            assert perf_counter() - begin < 10
        done_cpu = thread_time() - cpu
        done = perf_counter() - begin
        assert host._message_search_hit_index == 0
        assert len(host._message_search_hits) == text.count("LoG")
        return tuple(v * 1000 for v in (submit, done, submit_cpu, done_cpu))

    return bar, measure


@pytest.mark.perf
def test_submit_long_mixed_message(qtbot):
    text = "中文🐾 LoG text 渲染器 " * 470588
    bar, measure = _measure_search(MessageSearchBar, OpenAIChatToolWindow._on_message_search_query, text)
    qtbot.addWidget(bar)
    measure()
    samples = [measure() for _ in range(9)]
    for key, times in zip(("提交", "索引完成", "提交 CPU", "索引完成 CPU"), zip(*samples)):
        print(f"{key} 中位 {median(times):.3f} ms，最大 {max(times):.3f} ms")
