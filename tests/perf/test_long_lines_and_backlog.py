"""隔离排版预处理和重试队列，避免把 Qt 绘制与磁盘速度计入结果。"""

from statistics import median
from timeit import repeat
from types import SimpleNamespace

import pytest

from plugins.conversation_engine.core.conversation.message_content import normalize_artifact_items
from plugins.qt_frontend.widgets.long_message import LongMessageEdit
from plugins.session_storage.utils.history_manager import HistoryManager


@pytest.mark.perf
def test_long_lines_and_backlog():
    def measure(label, action):
        action()
        print(label, round(median(repeat(action, number=1, repeat=7)) * 1000, 4), "ms")

    def layout():
        state = SimpleNamespace(breaks=[], display_breaks=[])
        return LongMessageEdit._display(state, text, 0)

    text = "日志 data 1234567890\n" * 50000
    assert layout() == text
    measure("short lines", layout)
    text = "日志🐾 xyz\n" * 50000 + "z" * 5000
    assert layout().count("\n") == 50002
    measure("mixed lines", layout)
    text = "x" * 1000000
    assert layout().replace("\n", "") == text
    measure("single line", layout)

    items = [{"path": "ok", "meta": {str(i): i for i in range(100000)}}]
    assert normalize_artifact_items(items)[0]["meta"] == {str(i): i for i in range(8)}
    measure("metadata", lambda: normalize_artifact_items(items))

    store = SimpleNamespace(append_stream_part=lambda *args: True)
    manager = SimpleNamespace(_failed_records={}, _failed_parts={}, _session_store=store)

    def retry():
        manager._failed_parts["s"] = [("content", "x", "", "")] * 30000
        assert HistoryManager._commit_pending(manager, "s")
        assert not manager._failed_parts

    measure("retry", retry)
