"""通过实际线程库核对增量历史、已展示行和停止轮询的生命周期。"""

from types import SimpleNamespace

from PyQt5.QtCore import QCoreApplication, QEvent, QTimer

from tests.plugins.test_subagent_threads import AgentThreadStore, start, store  # noqa: F401
from tests.plugins.test_system_subagent_session_card import _session_card_mod, card  # noqa: F401


def _poll(card, store, logs=(), *, session="session"):
    return card._merge_thread_logs(SimpleNamespace(thread_store=store), session, "first", list(logs))


def _reference(store):
    return SimpleNamespace(history=store.history, turn_headers=store.turn_headers)


def test_partial_log_is_replaced_and_late_turns_are_in_order(card, store, monkeypatch):
    start(store)
    card._task_id = "first"
    text = {"type": "ai_response", "content": "重复内容"}
    store.event("first", "ai_response", text)
    reads = []
    read = store.log_page

    def counted(*args):
        events = read(*args)
        reads.extend(event["seq"] for event in events)
        return events

    monkeypatch.setattr(store, "log_page", counted)
    first = _poll(card, store, [text, text, {"type": "thinking", "content": "上一版"}])
    assert len(first) == 4 and len(reads) == 2
    partial = {"type": "thinking", "content": "下一版"}
    second = _poll(card, store, [text, partial])
    assert len(second) == 3 and second[-1]["content"] == "下一版" and len(reads) == 2
    assert second[1] is first[1]
    store.event("first", "thinking", partial)
    assert _poll(card, store, [text, partial]) == second
    assert len(reads) == 3

    assert store.finish_if_drained("first", "ok")
    start(store, "next", "first")
    assert store.enqueue("next", "追加")
    store.event("first", "ai_response", text)
    store.event("next", "ai_response", text)
    current = _poll(card, store, [text, text, partial])
    assert current[0]["data"]["status"] == "finished"
    assert [row["content"] for row in current if row["type"] == "input"] == ["追加"]
    assert current == _poll(card, _reference(store), [text, text, partial])
    assert reads == sorted(set(reads))
    assert _poll(card, store) == current


def test_overlap_retains_last_duplicate_and_original_order(card, store):
    start(store)
    card._task_id = "first"
    log = {"type": "tool_call", "content": "read"}
    store.event("first", "tool_call", dict(log, args={"path": "持久记录"}))
    logs = [
        dict(log, args={"path": "先抵消"}),
        {"type": "thinking", "content": "插入"},
        dict(log, args={"path": "新记录"}),
    ]
    rows = _poll(card, store, logs)
    assert [row["type"] for row in rows] == ["turn", "tool_call", "thinking", "tool_call"]
    assert rows[1]["args"]["path"] == "持久记录"
    assert rows[3]["args"]["path"] == "新记录"
    assert all("turn_id" not in row for row in logs)


def test_replacement_storage_and_reset_cannot_reuse_old_events(card, store):
    start(store)
    card._task_id = "first"
    store.event("first", "progress", {"type": "progress", "content": "旧库"})
    old = _poll(card, store)
    assert _poll(card, store, session="other") == []
    assert _poll(card, store) == old
    store.execute(f"DELETE FROM {store.events} WHERE turn_id=?", ("first",))
    store.event("first", "progress", {"type": "progress", "content": "重建"})
    assert _poll(card, store)[-1]["content"] == "重建"
    new = AgentThreadStore(store.db, store.owner)
    store.execute(
        f"UPDATE {store.events} SET payload=? WHERE turn_id=?", ('{"type":"progress","content":"新库"}', "first")
    )
    assert _poll(card, new)[-1]["content"] == "新库"
    card.clear()
    assert card._log_cursor is None


def test_failed_read_falls_back_without_poisoning_next_poll(card, store, monkeypatch):
    start(store)
    card._task_id = "first"
    _poll(card, store)
    for i in range(250):
        store.event("first", "progress", {"type": "progress", "content": str(i)})
    read = store.log_page
    attempts = []

    def interrupted(*args):
        attempts.append(1)
        if len(attempts) == 2:
            raise RuntimeError("暂时不可用")
        return read(*args)

    monkeypatch.setattr(store, "log_page", interrupted)
    rows = _poll(card, store)
    assert len(attempts) == 2 and len(rows) == 251 and card._log_cursor is None
    assert _poll(card, store) == rows
    assert card._log_cursor is not None
    card.hideEvent(None)
    assert card._log_cursor is None


def test_repeated_polling_does_not_accumulate_stopped_qtimers(card):
    card._logs_provider = lambda: None
    card._summary = {"status": "running"}
    count = len(card.findChildren(QTimer))
    for _ in range(120):
        card._start_polling()
        assert card._poll_timer.isActive()
        card._stop_polling()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert card._poll_timer is None
    assert len(card.findChildren(QTimer)) == count


def test_message_card_only_prepares_visible_blocks(card, monkeypatch):
    def unused(*args, **kwargs):
        raise AssertionError("当前消息卡不消费独立 HTML")

    monkeypatch.setattr(card, "_build_html", unused)
    monkeypatch.setattr(card, "_build_empty_html", unused)
    blocks = []
    card._ensure_web_view()
    monkeypatch.setattr(card._message_card, "set_content", blocks.append)
    card.load("t1", "explore", [], {"status": "running"})
    assert card._empty_page and blocks[-1] == [{"type": "text", "text": "暂无会话日志"}]
    card.load("t1", "explore", [{"type": "ai_response", "content": "正文"}], {"status": "finished"})
    assert not card._empty_page and blocks[-1] == [{"type": "text", "text": "正文"}]
    assert len(blocks) == 2


def test_event_limit_counts_control_events_and_never_rereads_full_pages(card, store, monkeypatch):
    start(store)
    card._task_id = "first"
    store.execute_many(
        [(f"INSERT INTO {store.events} (turn_id,kind,payload) VALUES (?,?,?)", ("first", "status", '"running"'))]
        * 9998  # 派发时已有一条 running 状态事件
    )
    store.event("first", "progress", {"type": "progress", "content": "最后一条"})
    store.event("first", "progress", {"type": "progress", "content": "超出原上限"})
    rows = _poll(card, store)
    assert [row["content"] for row in rows if row["type"] == "progress"] == ["最后一条"]

    def unexpected(*args):
        raise AssertionError("超过原有窗口上限后无需再读事件")

    monkeypatch.setattr(store, "log_page", unexpected)
    store.event("first", "progress", {"type": "progress", "content": "继续写入"})
    assert _poll(card, store) == rows


def test_reopen_renders_exactly_once_even_when_updates_arrived_hidden(card, monkeypatch):
    monkeypatch.setattr(_session_card_mod, "_current_facade", lambda: (SimpleNamespace(), "s"))
    data = {"found": True, "logs": [], "status": "running"}
    card.load("t1", "explore", [], {"status": "running"}, lambda: data)
    renders = []
    monkeypatch.setattr(card, "_sync_message_card", lambda: renders.append(card._logs_to_message_blocks()))
    for index, content in enumerate(["初次", "初次", "续写"], 1):
        card.hideEvent(None)
        data["logs"] = [{"type": "ai_response", "content": content}]
        card._recover_for_current_session()
        assert len(renders) == index
        assert renders[-1] == [{"type": "text", "text": content}]
    card.hideEvent(None)
    data["found"] = False
    card._recover_for_current_session()
    assert len(renders) == 4 and renders[-1] == renders[-2]
