"""群历史只读所需的尾部，并在损坏行或重投后保留有效消息。"""

import json
import time
from types import SimpleNamespace
from unittest.mock import Mock

from im_services.core import group_history
from im_services.core.group_history import GroupHistoryStore
from tools.eol_guard import write_text_keep_eol


def _count_decodes(monkeypatch):
    loads = Mock(wraps=json.loads)
    monkeypatch.setattr(group_history, "json", SimpleNamespace(loads=loads, dumps=json.dumps))
    return loads


def test_recent_decodes_only_needed_lines(tmp_path, monkeypatch):
    store = GroupHistoryStore(tmp_path)
    path = store._path("demo", "room")
    now = time.time()
    lines = [
        json.dumps({"ts": now, "message_id": str(i), "text": "群消息" * 300}, ensure_ascii=False) for i in range(500)
    ]
    write_text_keep_eol(path, "\n".join(lines), default="\r\n")
    loads = _count_decodes(monkeypatch)
    rows = store.recent("demo", "room", limit=20, exclude_message_id="490")
    assert [row["message_id"] for row in rows] == [str(i) for i in range(479, 500) if i != 490]
    assert loads.call_count == 21


def test_recent_and_compaction_skip_corrupt_records(tmp_path):
    store = GroupHistoryStore(tmp_path)
    path = store._path("demo", "room")
    now = time.time()
    text = "跨块🌱" * 10500

    def row(value, ts=now):
        return json.dumps({"text": value, "ts": ts}, ensure_ascii=False).encode()

    path.write_bytes(
        b"\r\n".join(
            [
                row("更早"),
                row("保留"),
                row("过期", now - 20 * 86400),
                b"[]",
                row("缺失", "bad"),
                b"\xff",
                row(text),
                b"null",
                row("最新"),
                b'{"ts":',
            ]
        )
    )
    assert [r["text"] for r in store.recent("demo", "room", 3)] == ["保留", text, "最新"]
    assert store._compact(path) == 4
    assert [r["text"] for r in store.recent("demo", "room")] == ["更早", "保留", text, "最新"]


def test_failed_capture_does_not_consume_id(tmp_path):
    root = tmp_path / "groups"
    root.touch()
    store = GroupHistoryStore(root)
    assert not store.capture("demo", "room", text="重试", message_id="id")
    root.rename(tmp_path / "moved")
    assert store.capture("demo", "room", text="重试", message_id="id")
    assert not store.capture("demo", "room", text="重复", message_id="id")


def test_dedupe_window_keeps_immediate_predecessor(tmp_path, monkeypatch):
    monkeypatch.setattr(group_history, "_MAX_SEEN_IDS", 3)
    store = GroupHistoryStore(tmp_path)
    for i in range(4):
        assert store.capture("demo", "room", text="消息", message_id=str(i))
    assert not store.capture("demo", "room", text="重复", message_id="2")
    assert store.capture("demo", "room", text="另一账号", message_id="2", account_key="bot2")
    assert store.capture("demo", "room", text="窗口外", message_id="0")


def test_restart_counts_first_append_once(tmp_path, monkeypatch):
    store = GroupHistoryStore(tmp_path, max_lines=100)
    for i in range(99):
        assert store.capture("demo", "room", text=str(i))
    reopened = GroupHistoryStore(tmp_path, max_lines=100)
    compact = Mock(wraps=reopened._compact)
    monkeypatch.setattr(reopened, "_compact", compact)
    assert reopened.capture("demo", "room", text="100")
    compact.assert_not_called()
    assert reopened.capture("demo", "room", text="101")
    compact.assert_called_once()
    assert len(reopened.recent("demo", "room", limit=200)) == 100


def test_capture_after_incomplete_tail_keeps_first_new_message(tmp_path):
    store = GroupHistoryStore(tmp_path)
    path = store._path("demo", "room")
    write_text_keep_eol(path, '{"ts":')
    assert store.capture("demo", "room", text="新消息", message_id="id")
    assert [row["text"] for row in store.recent("demo", "room")] == ["新消息"]


def test_full_log_reuses_validation_until_expiry_or_external_change(tmp_path, monkeypatch):
    store = GroupHistoryStore(tmp_path, max_lines=100, retention_days=1)
    now = time.time()
    monkeypatch.setattr(group_history, "time", SimpleNamespace(time=lambda: now))
    for i in range(101):
        assert store.capture("demo", "room", text=str(i))
    loads = _count_decodes(monkeypatch)
    for i in range(101, 105):
        assert store.capture("demo", "room", text=str(i))
    loads.assert_not_called()
    path = store._path("demo", "room")
    assert store._line_count(path) == 100
    assert [r["text"] for r in store.recent("demo", "room", limit=200)] == [str(i) for i in range(5, 105)]

    # 新到的过期消息不能挤掉有效记录。
    assert store.capture("demo", "room", text="过期", sent_at=now - 86401)
    assert store.recent("demo", "room", 1)[0]["text"] == "104"
    # 文件被另一端追加过时必须重新校验。
    with path.open("ab") as f:
        f.write(b"null\n")
    assert store.capture("demo", "room", text="105")
    assert store._line_count(path) == 100
    assert store.recent("demo", "room", 100)[0]["text"] == "6"

    now += 86401
    assert store.capture("demo", "room", text="新一天")
    assert store._line_count(path) == 1
    assert store.recent("demo", "room", 1)[0]["text"] == "新一天"
