"""长消息和工具历史的 Python 分配量。输入、Qt 文档与 SQLite 数据库均在采样前建立。"""

import sys
import tracemalloc
from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtGui import QTextCursor

from plugins.qt_frontend.widgets import message_search
from plugins.qt_frontend.widgets.long_message import LongMessageEdit
from plugins.session_storage.store import message_log
from tests.core.test_message_log import store  # noqa: F401

pytestmark = pytest.mark.perf


def _measure(label, action):
    times = []
    for _ in range(9):
        start = perf_counter()
        action()
        times.append((perf_counter() - start) * 1000)
    tracemalloc.start()
    try:
        result = action()
        current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    print(f"{label} median_ms={median(times[2:]):.3f} retained={current} peak={peak}")
    return result


def test_long_text_search_and_selection(qtbot):
    text = "中文 fox 🦊 " * 110000
    edit = LongMessageEdit()
    qtbot.addWidget(edit)
    edit.set_source(text)
    document = edit.document()
    assert document is not None

    def find():
        return message_search._UserMatchWindow.build(document, "fox", 55000, edit)

    window = _measure("middle", find)
    assert window.total == 110000
    assert window.selections[55000 - window.first].cursor.selectedText() == "fox"
    excerpt = _measure("excerpt", lambda: message_search._tool_match_excerpt(text, "fox", 55000))
    assert excerpt and excerpt[1] == "fox"
    cursor = edit.textCursor()
    left, right = edit.display_range(550003, 550006)
    cursor.setPosition(left)
    cursor.setPosition(right, QTextCursor.KeepAnchor)
    edit.setTextCursor(cursor)
    assert _measure("copy", edit.selected_source) == "fox"

    left, right = edit.display_range(55003, 935006)
    cursor.setPosition(left)
    cursor.setPosition(right, QTextCursor.KeepAnchor)
    edit.setTextCursor(cursor)
    selected = _measure("copy_range", edit.selected_source)
    assert selected == text.encode("utf-16-le")[2 * 55003 : 2 * 935006].decode("utf-16-le")
    log = "0123 FOX " * 110000
    hit = _measure("ascii_excerpt", lambda: message_search._tool_match_excerpt(log, "fox", 55000))
    assert hit and hit[1] == "FOX"


def test_repeated_tool_bodies_after_edit(store):  # noqa: F811
    conn = store._db._conn
    bodies = ["0123456789abcdef" * 1250 + str(i) for i in range(4)]
    original = [{"role": "tool", "content": bodies[i % 4], "tool_call_id": str(i)} for i in range(840)]
    sid = "tool-replay"
    assert store.save_session({"session_id": sid, "messages": original})
    original[401]["content"] = "修改"
    assert store.save_session({"session_id": sid, "messages": original})
    head = message_log.revision(conn.execute("SELECT messages FROM sessions WHERE session_id=?", (sid,)).fetchone()[0])
    rows = _measure("sqlite", lambda: message_log.read_messages(conn, sid, head, recent=3))
    assert rows == original
    unique = {id(m["content"]): m["content"] for m in rows}
    print(f"distinct_text_bytes={sum(map(sys.getsizeof, unique.values()))}")
