"""长提问的分段搜索、UTF-16 选区和增量更新。"""

import re

import pytest
from PyQt5.QtGui import QTextCursor, QTextDocument

from plugins.qt_frontend.widgets import message_search
from plugins.qt_frontend.widgets.long_message import LongMessageEdit, _wrap_paragraph
from plugins.qt_frontend.widgets.message_search import _UserMatchWindow, highlight_user_text


@pytest.mark.parametrize(
    ("unit", "query"),
    [
        ("aAaa🐾", "aa"),
        ("aaAaA-X", "aaa"),
        ("aaAAa🦊", "aaa"),
        ("🦊AbABaBa", "aba"),
        ("中文🐾 LoG text 渲染器 ", "log"),
        ("🐾 错误码 ERR ", "错误码 err"),
        ("中文??a🐾A?", "a?"),
        ("İıIſKk", "i"),
    ],
)
def test_folded_windows_match_regex_at_arbitrary_boundaries(qapp, monkeypatch, unit, query):
    monkeypatch.setattr(message_search, "_FIND_CHARS", 41)
    text = unit * 2500
    doc = QTextDocument()
    doc.setPlainText(text)
    hits = list(re.finditer(re.escape(query), text, re.IGNORECASE))
    previous = None
    for index in (0, len(hits) // 2, len(hits) - 1, 314):
        window = _UserMatchWindow.build(doc, query, index, previous=previous)
        assert window.total == len(hits)
        if previous is not None:
            assert window.folded is previous.folded
        previous = window
        selected = window.selections[index - window.first].cursor
        assert selected.selectedText() == hits[index].group()
        assert selected.selectionStart() == len(text[: hits[index].start()].encode("utf-16-le")) // 2
    assert (window.folded is None) == ("İ" in unit)
    doc.setPlainText("新消息")
    changed = _UserMatchWindow.build(doc, query, 0, previous=previous)
    assert changed.total == 0 and changed.folded is None


def test_search_index_does_not_survive_append_or_replace(qtbot):
    edit = LongMessageEdit()
    qtbot.addWidget(edit)
    edit.set_source("中文🦊 log " * 12000)
    assert highlight_user_text(edit, "LOG", 10) == 12000
    first = getattr(edit, "_dfx_find_matches").folded
    assert first is not None and len(first.starts) <= 4
    assert highlight_user_text(edit, "LOG", 9000) == 12000
    assert getattr(edit, "_dfx_find_matches").folded is first
    edit.append_source("log")
    assert highlight_user_text(edit, "LOG", 12000) == 12001
    assert getattr(edit, "_dfx_find_matches").folded is not first
    edit.set_source("🦊" * 123 + "ok")
    assert not highlight_user_text(edit, "LOG", 0)


def test_partial_copy_keeps_virtual_wraps_out_of_utf16_selection(qtbot):
    edit = LongMessageEdit()
    qtbot.addWidget(edit)

    def verify():
        raw = edit.source.encode("utf-16-le")
        units = len(raw) // 2
        for a, b in (
            (units - 20, units),
            (0, 5),
            (2047, 2050),
            (16000, 38001),
            (8192, 8193),
            (0, units),
            (1, units - 1),
            (2, units - 1),
            (1, units - 2),
            (0, 32770),
            (32768, units),
        ):
            cursor = edit.textCursor()
            left, right = edit.display_range(a, b)
            cursor.setPosition(right)
            cursor.setPosition(left, QTextCursor.KeepAnchor)
            edit.setTextCursor(cursor)
            assert edit.selected_source() == raw[a * 2 : b * 2].decode("utf-16-le", "replace")

    edit.set_source("猫🦊e\u0301 " * 10000)
    verify()
    edit.append_source("\r\n🐾hello" * 6000)
    verify()
    edit.set_source("🦊" * 27000)
    verify()


def test_alphanumeric_run_wraps_at_exact_block_size():
    breaks = []
    text = "aB09" * 1536
    assert _wrap_paragraph(text, 17, breaks).split("\n") == [text[:2048]] * 3
    assert breaks == [2065, 4113]


def test_tool_excerpt_stops_at_target_block_and_preserves_original_case(monkeypatch):
    text = "🦊 LoG 1\n" * 100000 + "最后一个 lOg"
    seen = []
    original = message_search._fold_block

    def observe(text, left, size):
        seen.append(left)
        return original(text, left, size)

    monkeypatch.setattr(message_search, "_fold_block", observe)
    assert message_search._tool_match_excerpt(text, "log", 631) == ("…🦊 LoG 1\n🦊 ", "LoG", " 1\n🦊 LoG 1…")
    assert set(seen) == {0}
    assert message_search._tool_match_excerpt(text, "log", 100000) == ("…🦊 LoG 1\n最后一个 ", "lOg", "")
    assert message_search._tool_match_excerpt(text, "log", 100001) is None
