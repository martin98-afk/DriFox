"""分页跨过查询批次、重复摘要和新旧字段边界时，保留独立的消息位置。"""

import pytest

from plugins.session_storage.store import message_log
from tests.core.test_message_log import store  # noqa: F401


@pytest.mark.parametrize("full", [True, False])
def test_window_across_batches_and_recent_boundary(store, full):  # noqa: F811
    record = {"role": "assistant", "content": "重复", "arguments": {"files": ["a"]}}
    rows = [record] * 809
    rows[404] = {"role": "user", "content": "中间"}
    assert store.session_repo.save({"session_id": "repeat", "messages": rows})
    conn = store._db._conn
    message_log.append_part(conn, "repeat", "content", "一", "model", "config")
    message_log.append_part(conn, "repeat", "reasoning_content", "思考", "", "")
    message_log.append_part(conn, "repeat", "content", "二", "", "")

    page = message_log.read_message_window(conn, "repeat", 1, None, 805, 3, full=full)
    assert page["start_index"] == page["next_before_index"] == 4
    assert page["end_index"] == page["message_count"] == 809
    messages = page["messages"]
    assert [m["message_index"] for m in messages] == list(range(4, 810))
    assert len({m["message_id"] for m in messages[:-1]}) == 805
    for i, msg in enumerate(messages[:-1], 4):
        assert msg["content"] == rows[i]["content"]
        if i == 404:
            assert "_x_idx" not in msg and "arguments" not in msg
            continue
        if i < 806:
            assert msg["_x_idx"] == i and msg["message_id"] == f"{i}:{msg['_x_ref']}"
        else:
            assert "_x_idx" not in msg and "_x_ref" not in msg
        assert ("arguments" in msg) == (full or i >= 806)
    messages[-2]["arguments"]["files"].append("b")
    assert messages[-3]["arguments"]["files"] == ["a"]
    assert messages[-1]["_partial"] and messages[-1]["content"] == "一二"
    assert messages[-1]["reasoning_content"] == "思考"
    earlier = message_log.read_message_window(conn, "repeat", 1, 4, 805, 3, full=full)
    assert len(earlier["messages"]) == 4 and not earlier["has_more_before"]


def test_window_rejects_missing_object(store):  # noqa: F811
    assert store.session_repo.save({"session_id": "missing", "messages": [{"role": "user", "content": "x"}]})
    conn = store._db._conn
    conn.execute("DELETE FROM session_message_objects WHERE session_id='missing'")
    with pytest.raises(KeyError):
        message_log.read_message_window(conn, "missing", 1, None, 10, 3)
