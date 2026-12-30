"""只统计完整历史回读，包括 SQLite 正文、解压和附加字段恢复。"""

from statistics import median
from time import perf_counter

import pytest

from plugins.session_storage.store import message_log
from tests.core.test_message_log import store  # noqa: F401


def _records(style, size):
    out = []
    for i in range(size):
        if i % 2:
            text = f"回复 {i}。"
            if style == "long":
                text += "本轮需要进一步核对历史会话，测试 Markdown 和列表。\n\n" * 52
            row = {"role": "assistant", "content": text, "model_name": "demo", "timestamp": "2026-12-01 10:00:00"}
            if style == "extra":
                row["reasoning_content"] = "分析" * 120 + str(i)
        else:
            row = {"role": "user", "content": f"第 {i} 条提问", "timestamp": "2026-12-01 10:00:00"}
        out.append(row)
    return out


@pytest.mark.perf
@pytest.mark.parametrize("style", ["short", "long", "extra"])
def test_full_message_log_read(store, style):  # noqa: F811
    original = _records(style, 3600)
    assert store.save_session({"session_id": style, "messages": original})
    conn = store._db._conn
    head = message_log.revision(
        conn.execute("SELECT messages FROM sessions WHERE session_id=?", (style,)).fetchone()[0]
    )
    wall = []
    for _ in range(12):
        start = perf_counter()
        rows = message_log.read_messages(conn, style, head, 3, full=True)
        wall.append((perf_counter() - start) * 1000)
        assert len(rows) == len(original)
        assert rows[0] == original[0] and rows[-1] == original[-1]
        assert rows[1801]["content"] == original[1801]["content"]
        assert rows[1801].get("reasoning_content") == original[1801].get("reasoning_content")
        del rows
    print(f"SQLite full {style} median={median(wall[2:]):.3f} ms max={max(wall[2:]):.3f} ms")
