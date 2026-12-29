"""多模态正文的检索顺序、分段衔接和取消。"""

import pytest
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
from plugins.qt_frontend.widgets import message_search as search


@pytest.mark.parametrize("query", ["", "🦊", "aaa", "aba", "ss", "日志", "i\u0307", "a\na", "ß\n\n日", "\n\n", "\n"])
def test_split_matches_whole_document(monkeypatch, query):
    monkeypatch.setattr(search, "_SEARCH_BLOCK_CHARS", 7)
    for n in range(10):
        parts = [
            {"text": "a" * n + "ababa🦊ß"},
            {"image": "日志"},
            "",
            {"text": "日志İaa"},
            None,
            "aAaAaAaAaAaAA",
            {"text": ""},
            {"text": "ß\n\n日志"},
        ] * 4
        expected = "\n".join(
            part if isinstance(part, str) else part["text"]
            for part in parts
            if isinstance(part, str) or (isinstance(part, dict) and "text" in part)
        )
        count = expected.casefold().count(query.casefold())
        batch = [{"role": role, "content": parts} for role in ("assistant", "tool", "assistant")]
        assert search.searchable_message_text(batch[0]) == expected
        index = search.MessageSearchIndex(query)
        progress = list(index.scan([batch]))
        assert progress == sorted(progress)
        assert list(index) == [
            (0, position, base + i) for position, base in enumerate((0, 0, count)) for i in range(count)
        ]


def test_search_can_stop_before_reaching_last_part(monkeypatch):
    class Tail(dict):
        def get(self, key, default=None):
            pytest.fail("取消前不应访问尾块")

    monkeypatch.setattr(search, "_SEARCH_BLOCK_CHARS", 32)
    index = search.MessageSearchIndex("abc")
    work = index.scan([[{"content": ["abc" * 100, Tail()]}]])
    assert 0 < next(work) < 1
    work.close()
    assert not index


def test_stream_can_replace_parts_between_slices(monkeypatch):
    monkeypatch.setattr(search, "_SEARCH_BLOCK_CHARS", 8)
    parts = ["abc" * 100]
    index = search.MessageSearchIndex("abc")
    work = index.scan([[{"content": parts}]])
    assert 0 < next(work) < 1
    parts.clear()
    list(work)
    assert len(index) == 100


def test_first_open_creates_one_search_bar(qtbot):
    class Host(QWidget):
        _toggle_message_search = OpenAIChatToolWindow._toggle_message_search
        _position_message_search_bar = OpenAIChatToolWindow._position_message_search_bar

    host = Host()
    qtbot.addWidget(host)
    host.chat_scroll_area = QWidget(host)
    host._message_search_bar = None
    host.show()
    host._toggle_message_search()
    bar = host._message_search_bar
    assert bar.isVisible()
    bar.input.setText("test")
    host._toggle_message_search()
    assert host._message_search_bar is bar and bar.input.selectedText() == "test"
    bar.reset_search()
