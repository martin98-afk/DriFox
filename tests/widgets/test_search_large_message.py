"""单条长工具日志的分时检索及待处理的正反向跳转。"""

from types import SimpleNamespace

import pytest
from PyQt5.QtCore import Qt

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
from plugins.qt_frontend.widgets import message_search
from plugins.qt_frontend.widgets.message_search import MessageSearchBar, MessageSearchIndex


@pytest.fixture
def search(qtbot):
    bar = MessageSearchBar()
    qtbot.addWidget(bar)
    bar.resize(470, 42)
    bar.show_search()
    jumps = []
    host = SimpleNamespace(
        _message_search_bar=bar,
        _message_batch=[[{"role": "tool", "content": "🐾 LoG 日志 " * 120000}]],
        _batch_cards=[],
        _apply_message_search_highlight=lambda query: None,
    )

    def jump(step):
        OpenAIChatToolWindow._navigate_message_search(host, step)
        jumps.append(host._message_search_hit_index)

    host._navigate_message_search = jump
    bar.queryChanged.connect(lambda text: OpenAIChatToolWindow._on_message_search_query(host, text))
    bar.nextRequested.connect(lambda: jump(1))
    bar.previousRequested.connect(lambda: jump(-1))
    return bar, host, jumps


@pytest.mark.parametrize(("keys", "index"), [("+++", 2), ("---", 119997), ("++-", 0), ("-+", 0), ("+-", 119999)])
def test_pending_keys_produce_one_final_jump(search, qtbot, keys, index):
    bar, host, jumps = search
    bar.input.setText("log")
    for direction in keys:
        qtbot.keyClick(bar.input, Qt.Key_Return, Qt.ShiftModifier if direction == "-" else Qt.NoModifier)
    assert not jumps and bar._work is not None and not host._message_search_hits
    assert 0 < bar.result_label._progress < 1
    qtbot.waitUntil(lambda: bar._work is None)
    assert jumps == [index]
    assert bar.result_label.text() == f"{index + 1}/120000"
    assert host._message_search_hits[index] == (0, 0, index)


def test_replace_during_scan_discards_steps_and_results(search, qtbot):
    bar, host, jumps = search
    bar.input.setText("log")
    bar.previous_button.click()
    bar.previous_button.click()
    assert bar._work is not None
    bar.input.setText("日志")
    assert not bar._work_timer.isActive() and not bar.result_label._progress
    bar.next_button.click()
    qtbot.waitUntil(lambda: bar._work is None)
    assert jumps == [0] and host._message_search_query == "日志"
    bar.input.setText("log")
    bar.previous_button.click()
    bar.reset_search()
    assert not bar._work_timer.isActive() and not bar.result_label._progress
    qtbot.wait(15)
    assert jumps == [0]


@pytest.mark.parametrize("needle", ["a", "AAA", "aba", "aBaBA", "ss", "sSß", "日志", "i\u0307", "🐾a", "abcde"])
def test_split_results_agree_with_full_casefold(monkeypatch, needle):
    monkeypatch.setattr(message_search, "_SEARCH_BLOCK_CHARS", 13)
    for n in range(14):
        text = "!" * n + ("a" * 25 + "abaBaBa🐾a ABCDE ßssßsS 日志 İ") * 7
        batch = [{"role": role, "content": text} for role in ("assistant", "tool", "assistant")]
        index = MessageSearchIndex(needle)
        assert list(index.scan([batch]))
        count = text.casefold().count(needle.casefold())
        assert len(index) == count * 3
        assert index[count - 1] == (0, 0, count - 1)
        assert index[count * 2 - 1] == (0, 1, count - 1)
        assert index[-1] == (0, 2, count * 2 - 1)


@pytest.mark.parametrize("width", [280, 320, 470])
def test_query_stays_readable_between_large_results(search, qtbot, width):
    bar, _, _ = search
    bar.resize(width, 42)
    bar.input.setText("工作台布局")
    bar.set_result_count(470588, 470588)
    bar.layout().activate()
    field = bar.input.geometry()
    assert field.width() >= 136
    if bar.result_label.isHidden():
        assert bar.input.toolTip() == "470588/470588"
    else:
        assert bar.result_label.width() >= bar.result_label.fontMetrics().horizontalAdvance("470588/470588")
    bar.input.setText("工作台布")
    bar.layout().activate()
    assert bar.input.geometry() == field
    bar.set_result_count(470588, 1)
    bar.layout().activate()
    assert bar.input.geometry() == field
    assert bar.input.accessibleDescription() == "1/470588"
    bar.reset_search()
    bar.show_search()
    assert bar.result_label.minimumWidth() == 66
