"""异步保存快照要隔离修改，并保留插件对象自己的复制行为。"""

import copy
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import cast

import pytest

from plugins.session_backend.core.conversation.backend import ChatBackend
from plugins.session_backend.core.conversation.chat_session import ChatSession
from tests.core.test_message_log import history, store as store


def _enqueue(messages):
    captured = []
    backend = SimpleNamespace(
        _history_manager=SimpleNamespace(writes_message_log=True),
        get_session_project=lambda sid: "",
        _queue_runner_session_persist=lambda hm, snapshot, event: captured.append(snapshot),
    )
    session = SimpleNamespace(session_id="test", messages=messages)
    ChatBackend._persist_runner_session(cast(ChatBackend, backend), session, asynchronous=True)
    return captured[0]["messages"]


def test_snapshot_preserves_shared_payload_and_separates_later_writes():
    shared = {"text": "已完成", "scores": [True, None, 2, 0.75], "blob": bytearray(b"abc")}
    messages = [
        {"role": "user", "content": [shared], "extra": defaultdict(list, {1: shared})},
        {"role": "assistant", "params": (shared,), "tool_calls": [{"function": {"name": "read"}}]},
    ]
    expected = copy.deepcopy(messages)
    snapshot = _enqueue(messages)
    shared["blob"][0] = 0
    shared["scores"].clear()
    messages[1]["tool_calls"][0]["function"]["name"] = "write"
    assert snapshot == expected
    assert snapshot[0]["content"][0] is snapshot[1]["params"][0] is snapshot[0]["extra"][1]
    assert snapshot[0]["extra"].default_factory is list


def test_snapshot_keeps_cycles_and_calls_custom_copier_once():
    calls = []

    class Payload(dict):
        def __deepcopy__(self, memo):
            calls.append(1)
            return {"original": copy.deepcopy(self["parent"], memo)}

    message: dict[str, object] = {"role": "assistant", "content": "结果"}
    extra = Payload(parent=message)
    message["links"] = [extra, message]
    snapshot = _enqueue([message, {"extension": extra}])
    assert calls == [1]
    assert snapshot[0] is not message
    assert snapshot[0]["links"][1] is snapshot[0]
    assert snapshot[0]["links"][0] is snapshot[1]["extension"]
    assert snapshot[1]["extension"]["original"] is snapshot[0]


@pytest.fixture
def waiting_writer(store, tmp_path, monkeypatch, qapp):
    """固定写入线程取下一条任务的时刻，提交和重读仍走真实 SQLite。"""
    manager = history(store, monkeypatch, tmp_path)
    backend = ChatBackend()
    backend._history_manager = manager
    monkeypatch.setattr(backend, "get_session_project", lambda sid: "")
    backend._runner_persist_worker_running = True

    def queue(sid, text, *, usage=None, request="", **fields):
        session = SimpleNamespace(
            session_id=sid, messages=[dict(role="user", content=text, **fields)], api_usage_dict=usage
        )
        backend._persist_runner_session(
            session, asynchronous=True, terminal_event="stream_finished" if request else "", request_id=request
        )

    def drain():
        backend._drain_runner_session_persists(manager)
        assert not backend._runner_persist_worker_running
        manager.flush()

    yield manager, queue, drain, backend
    backend._runner_persist_worker_running = False


def test_slow_snapshot_cannot_displace_newer_pending_write(store, waiting_writer):
    manager, queue, drain, _ = waiting_writer
    assert manager.save_session([dict(role="user", content="初始")], session_id="s")

    class Delayed:
        def __deepcopy__(self, memo):
            # 另一份新快照在旧消息复制结束前已完成入队。
            queue("s", "最新")
            return "旧数据"

    queue("s", "较早", extra=Delayed())
    drain()
    assert store.get_full_messages("s")[0]["content"] == "最新"


def test_failed_copy_does_not_invalidate_last_complete_snapshot(store, waiting_writer):
    manager, queue, drain, _ = waiting_writer

    class Broken:
        def __deepcopy__(self, memo):
            raise TypeError("无法复制")

    queue("s", "已完成")
    with pytest.raises(TypeError, match="无法复制"):
        queue("s", "未完成", extra=Broken())
    drain()
    assert [row["content"] for row in store.get_full_messages("s")] == ["已完成"]
    assert not manager._snapshot_state()[1]


def test_snapshot_commit_error_does_not_strand_other_sessions(store, waiting_writer, monkeypatch):
    manager, queue, drain, _ = waiting_writer
    original = manager.commit_snapshot

    def fail_one(sid, ticket, write):
        if sid == "one":
            raise OSError("提交被中断")
        return original(sid, ticket, write)

    monkeypatch.setattr(manager, "commit_snapshot", fail_one)
    queue("one", "写入中断")
    queue("two", "另一会话")
    drain()
    assert store.get_full_messages("two")[0]["content"] == "另一会话"
    assert not manager._snapshot_state()[1]


@pytest.mark.parametrize("operation", ["delete", "recreate", "clear", "update"])
def test_explicit_write_cancels_both_queued_and_still_copying_snapshots(store, waiting_writer, operation):
    manager, queue, drain, _ = waiting_writer
    assert manager.save_session([dict(role="user", content="原始")], session_id="s")
    queue("s", "已排队")

    class Delayed:
        def __deepcopy__(self, memo):
            latest = [dict(role="user", content="变更后")]
            if operation in ("delete", "recreate"):
                assert manager.delete_history_by_id("s")
                if operation == "recreate":
                    assert manager.save_session(latest, session_id="s")
            elif operation == "clear":
                assert manager.save_cleared_session("s")
            else:
                assert manager.update_session_by_id("s", latest)
            return "旧数据"

    queue("s", "复制中", extra=Delayed())
    drain()
    if operation == "delete":
        assert store.get_session_header("s") is None
    else:
        expected = [] if operation == "clear" else ["变更后"]
        assert [row["content"] for row in store.get_full_messages("s")] == expected
    assert not manager._snapshot_state()[1]
    assert not manager._building_snapshots


def test_unavailable_store_cannot_turn_a_released_conversation_into_an_empty_one(store, waiting_writer, monkeypatch):
    manager, _, _, _ = waiting_writer
    assert manager.save_session([dict(role="user", content="保留")], session_id="s")
    assert manager.remove_session("s", release_messages_only=True)
    with monkeypatch.context() as patch:
        # 从共同的完整读取入口模拟临时不可用，保留真实的消息列表和记录转换。
        patch.setattr(store.session_repo, "get_full_session", lambda sid: None)
        assert manager.get_session_messages("s") is None
        record = manager.get_session_by_session_id("s", cache_messages=False)
        assert ChatBackend._session_from_history_record("s", record) is None

    assert manager.get_session_messages("s")[0]["content"] == "保留"
    restored = manager.get_session_by_session_id("s")
    assert restored["messages"][0]["content"] == "保留"
    assert not restored.get("_messages_released")
    assert manager.save_cleared_session("s")
    assert manager.get_session_messages("s") == []


def test_newer_snapshot_submitted_while_reading_session_fields_wins(store, waiting_writer):
    manager, queue, drain, _ = waiting_writer

    def usage():
        queue("s", "更新后")
        return {}

    queue("s", "旧消息", usage=usage)
    drain()
    assert [row["content"] for row in store.get_full_messages("s")] == ["更新后"]
    assert not manager._building_snapshots


def test_overlapping_copies_preserve_terminal_receipts_and_unrelated_sessions(store, waiting_writer):
    manager, queue, drain, backend = waiting_writer
    started, release = threading.Event(), threading.Event()
    finished = []
    backend.set_session_terminal_hook(lambda sid, event, rid: finished.append((sid, rid)), include_request_id=True)

    class Delayed:
        def __deepcopy__(self, memo):
            started.set()
            assert release.wait(5)
            return "旧数据"

    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(queue, "s", "旧消息", extra=Delayed(), request="a")
        try:
            assert started.wait(5)
            queue("s", "新消息", request="b")
            queue("other", "其他会话")
        finally:
            release.set()
        first.result(timeout=5)
    assert not finished
    drain()
    assert finished == [("s", "a"), ("s", "b")]
    assert store.get_full_messages("s")[0]["content"] == "新消息"
    assert store.get_full_messages("other")[0]["content"] == "其他会话"
    assert not manager._building_snapshots


def test_commit_interrupted_before_or_after_acceptance_applies_once(store, waiting_writer, monkeypatch):
    manager, queue, drain, _ = waiting_writer
    original = manager.commit_snapshot
    committed = []

    def interrupted(sid, ticket, write):
        if sid == "before" and not committed:
            committed.append("interrupted")
            raise OSError("收到快照之前中断")

        def once():
            committed.append(sid)
            write()

        if original(sid, ticket, once) and sid == "after":
            raise OSError("收到快照之后中断")

    monkeypatch.setattr(manager, "commit_snapshot", interrupted)
    for sid in ("before", "after"):
        queue(sid, "仅写一次")
    drain()
    assert committed == ["interrupted", "before", "after"]
    for sid in ("before", "after"):
        assert [row["content"] for row in store.get_full_messages(sid)] == ["仅写一次"]
    assert not manager._snapshot_state()[1]


@pytest.mark.parametrize("event", ["stream_finished", "error"])
@pytest.mark.parametrize("previous", [True, False])
def test_bad_terminal_payload_still_finishes_the_request_after_pending_save(
    store, waiting_writer, monkeypatch, event, previous
):
    manager, queue, drain, backend = waiting_writer
    received = []
    backend.set_session_terminal_hook(lambda *args: received.append(args), include_request_id=True)
    if previous:
        queue("s", "可保存的进度")

    class Broken:
        def __deepcopy__(self, memo):
            raise TypeError("扩展字段无法复制")

    session = ChatSession(messages=[dict(role="assistant", content="完成")])
    session.session_id = "s"
    session.metadata["extension"] = Broken()
    runner = SimpleNamespace(session=session, busy=False, _run_started_at=1.0)
    backend._session_runners["s"] = runner
    monkeypatch.setattr(backend, "session_snapshot", lambda sid: {})
    published = []
    monkeypatch.setattr(backend, "_publish_service_event", lambda name, *a, **k: published.append(name))
    backend._make_service_bridge(event, "s", "req")("终态")
    assert published == [event]
    if previous:
        assert not received
    drain()
    assert received == [("s", event, "req")]
    assert runner._run_started_at is None
    assert not manager._building_snapshots and not manager._snapshot_state()[1]
    if previous:
        assert [row["content"] for row in store.get_full_messages("s")] == ["可保存的进度"]
    else:
        assert not store.get_full_messages("s")


def test_terminal_callback_cannot_erase_the_start_time_of_the_next_turn(waiting_writer, monkeypatch):
    _, _, _, backend = waiting_writer
    session = ChatSession(messages=[dict(role="assistant", content="完成")])
    session.session_id = "s"
    session.is_temp = True
    runner = SimpleNamespace(session=session, busy=False, _run_started_at=1.0)
    backend._session_runners["s"] = runner
    monkeypatch.setattr(backend, "session_snapshot", lambda sid: {})
    monkeypatch.setattr(backend, "_publish_service_event", lambda *a, **k: None)

    def start_next(*_):
        runner._run_started_at = 2.0

    backend.set_session_terminal_hook(start_next)
    backend._make_service_bridge("stream_finished", "s", "req")("终态")
    assert runner._run_started_at == 2.0
