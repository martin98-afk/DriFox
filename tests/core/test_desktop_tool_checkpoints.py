"""桌面运行时中途退出，使用独立读连接核对每个工具批次和下一阶段的流式片段。"""

import os
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from plugins.runtime_bridge.connection import RuntimeConnection
from plugins.storage_backend.store import message_log
from tests.core.test_backend_ui_session import _make_backend
from tests.core.test_message_log import history, store as store


def _start(store, monkeypatch, tmp_path):
    backend, _, session, other, _ = _make_backend()
    backend._history_manager = history(store, monkeypatch, tmp_path)
    backend._session_engine_factory = None
    backend._get_model_config = dict
    backend._tool_resources = SimpleNamespace(_backend=backend)
    notifications = []
    backend.set_all_callbacks({"messages_updated": notifications.append})
    runner = backend.bind_ui_session(session.session_id, session)
    assert runner is not None
    engine = runner.engine
    session.messages.append({"role": "user", "content": "问题", "_turn_id": "turn", "timestamp": "2026-01-02 03:04:05"})
    engine._emit("user_added", session)
    # 只替换启动入口。模型与工具均由本地事件模拟，连接和执行端的信号、排序、存储用真实实现。
    monkeypatch.setattr(RuntimeConnection, "start", lambda self: None)
    engine._start_worker([], {}, [], runtime=SimpleNamespace(id="test"))
    port = engine.get_current_worker()
    port._session_events = SimpleNamespace(turn_id="turn", review=None, evidence=None, readback_only=False)
    port._runtime_audit = lambda: None

    def read():
        with closing(sqlite3.connect(store._db_path)) as db:
            sid = session.session_id
            raw = db.execute("SELECT messages FROM sessions WHERE session_id=?", (sid,)).fetchone()[0]
            return message_log.read_messages(db, sid, message_log.revision(raw), 16, full=True)

    return SimpleNamespace(
        port=port, engine=engine, session=session, other=other, backend=backend, read=read, notifications=notifications
    )


@pytest.fixture
def live(qapp, isolated_conversation_service, store, monkeypatch, tmp_path):
    run = _start(store, monkeypatch, tmp_path)
    try:
        yield run
    finally:
        run.port._closed.set()
        run.port.finished.emit()


def _ask(port, *ids, reasoning="过程"):
    port._emit({"type": "reasoning", "text": reasoning})
    calls = [{"id": cid, "name": "lookup", "arguments": {"item": cid}} for cid in ids]
    port._emit({"type": "assistant", "calls": calls, "reasoning": reasoning})


def _done(port, cid):
    port._emit({"type": "result", "id": cid, "text": f"结果-{cid}", "ok": True})


@pytest.mark.parametrize("background", [False, True])
def test_each_batch_is_durable_before_the_next_stream_piece(live, background):
    if background:
        live.backend.bind_ui_session(live.other.session_id, live.other)
    for i in range(3):
        cid = f"call-{i}"
        _ask(live.port, cid, reasoning=f"步骤-{i}")
        _done(live.port, cid)
        saved = live.read()
        assert [m["role"] for m in saved] == ["user", *(["assistant", "tool"] * (i + 1))]
        assert saved[-2]["reasoning_content"] == f"步骤-{i}"
        assert saved[-2]["tool_calls"][0]["id"] == saved[-1]["tool_call_id"] == cid
        assert saved[-1]["content"] == f"结果-{cid}"
    live.port._emit({"type": "reasoning", "text": "还在生成"})
    saved = live.read()
    assert len(saved) == 8
    assert saved[-1]["_partial"] and saved[-1]["reasoning_content"] == "还在生成"
    assert not live.notifications
    assert live.other.messages == []


def _run_until_killed(root, mid_batch):
    from concurrent.futures import ThreadPoolExecutor

    from plugins.foundation.infra import dispatch
    from plugins.storage_backend.store.session_store import SessionStore

    assert os.environ["QT_QPA_PLATFORM"] == "offscreen"
    patch = pytest.MonkeyPatch()
    patch.setattr(SessionStore, "_start_background_maintenance", lambda *args: None)
    live = _start(SessionStore(str(root)), patch, root)
    if not mid_batch:
        live.backend.bind_ui_session(live.other.session_id, live.other)

    def generate():
        _ask(live.port, "a", "b", reasoning="并行查找")
        _done(live.port, "b")
        if mid_batch:
            return
        _done(live.port, "a")
        _ask(live.port, "c", reasoning="核对")
        _done(live.port, "c")
        live.port._emit({"type": "reasoning", "text": "还在生成"})
        live.port._emit({"type": "delta", "text": "半段正文"})

    # 用真实工作线程向主循环排队。最后一个已展示的片段一送达就杀进程，绝不进正常收尾。
    received = []
    if mid_batch:
        live.port.tool_result_received.connect(lambda cid, *_: received.append(cid))
    else:
        live.port.content_received.connect(received.append)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(generate)
        assert dispatch.wait_for(lambda: bool(received) or (future.done() and future.exception()), 8000)
        future.result(timeout=3)
        assert received == (["b"] if mid_batch else ["半段正文"])
        if hasattr(signal, "SIGKILL"):
            os.kill(os.getpid(), signal.SIGKILL)
        os._exit(73)


@pytest.mark.parametrize("mid_batch", [False, True])
def test_kill_then_reopen_and_continue(tmp_path, monkeypatch, mid_batch):
    from plugins.storage_backend.store.session_store import SessionStore
    from plugins.storage_backend.utils.db_manager import DatabaseManager

    code = """
import sys
from pathlib import Path
from drifox_zero import configure
configure(Path.cwd())
from tests.core.test_desktop_tool_checkpoints import _run_until_killed
_run_until_killed(Path(sys.argv[1]), sys.argv[2] == "True")
"""
    env = dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path), DRIFOX_DATA_DIR=str(tmp_path))
    result = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path), str(mid_batch)], env=env, cwd=Path(__file__).parents[2], timeout=30
    )
    assert result.returncode == (-signal.SIGKILL if hasattr(signal, "SIGKILL") else 73)
    monkeypatch.setattr(SessionStore, "_instance", None)
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    monkeypatch.setattr(SessionStore, "_start_background_maintenance", lambda *args: None)
    reopened = SessionStore(str(tmp_path))
    try:
        record = reopened.get_session("sess-a")
        # 普通读取按需加载旧思考。另取完整历史核对原文，继续时仍使用普通读取结果。
        repo = reopened.session_repo
        assert record is not None and repo is not None
        full = repo.get("sess-a", full=True)
        assert full is not None
        rows = full["messages"]
        roles = ["user", "assistant", "tool"]
        reasoning = ["并行查找"]
        if not mid_batch:
            roles.extend(["tool", "assistant", "tool", "assistant"])
            reasoning.extend(["核对", "还在生成"])
            assert rows[-1]["_partial"] and rows[-1]["content"] == "半段正文"
        ids = ["b"] if mid_batch else ["a", "b", "c"]
        assert [m["role"] for m in rows] == roles
        assert [m["reasoning_content"] for m in rows if m["role"] == "assistant"] == reasoning
        assert [c["id"] for m in rows for c in m.get("tool_calls", [])] == ids
        assert [(m["tool_call_id"], m["content"]) for m in rows if m["role"] == "tool"] == [
            (cid, f"结果-{cid}") for cid in ids
        ]
        assert not reopened.get_session("sess-b")
        more = {"role": "user", "content": "继续"}
        record["messages"].append(more)
        assert reopened.save_session(record)
        updated = repo.get("sess-a", full=True)
        assert updated is not None
        continued = updated["messages"]
        for message in (*rows, *continued):
            message.pop("_x_idx", None)
        assert continued == [*rows, more]
        with closing(sqlite3.connect(reopened._db_path)) as db:
            assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        reopened.close()


def test_long_turn_survives_log_compaction_and_final_save(live):
    for i in range(40):
        live.port._emit({"type": "reasoning", "text": f"第{i}步"})
        live.port._emit({"type": "assistant", "calls": [{"id": str(i), "name": "lookup", "arguments": {}}]})
        _done(live.port, str(i))
    rows = live.read()
    assert len(rows) == 81
    assert [m["reasoning_content"] for m in rows[1::2]] == [f"第{i}步" for i in range(40)]
    assert [m["tool_call_id"] for m in rows[2::2]] == [str(i) for i in range(40)]
    live.port._emit({"type": "delta", "text": "已完成"})
    live.port._emit({"type": "assistant", "text": "已完成"})
    live.port.finished_with_messages.emit(live.port.get_interrupted_messages())
    condition = live.backend._runner_persist_condition
    with condition:
        assert condition.wait_for(lambda: not live.backend._runner_persist_worker_running, 5)
    assert len(live.notifications) == 1
    final = live.read()
    assert len(final) == 82 and final[-1]["content"] == "已完成" and not final[-1].get("_partial")
    assert [m["tool_call_id"] for m in final[2:-1:2]] == [str(i) for i in range(40)]


@pytest.mark.parametrize("body", ["", "半段正文"])
def test_stop_does_not_replace_last_streamed_reasoning_with_empty_snapshot(live, body):
    _ask(live.port, "a")
    _done(live.port, "a")
    live.port._emit({"type": "reasoning", "text": "仍在核对"})
    if body:
        live.port._emit({"type": "delta", "text": body})
    interrupted = live.port.get_interrupted_messages()
    assert len(interrupted) == 4
    assert interrupted[-1]["reasoning_content"] == "仍在核对"
    assert interrupted[-1]["content"] == body
    live.port.finished_with_messages.emit(interrupted)
    condition = live.backend._runner_persist_condition
    with condition:
        assert condition.wait_for(lambda: not live.backend._runner_persist_worker_running, 5)
    rows = live.read()
    assert len(rows) == 4 and rows[-2]["tool_call_id"] == "a"
    assert rows[-1].get("content", "") == body and rows[-1]["reasoning_content"] == "仍在核对"
    assert rows[-1]["_partial"]


@pytest.mark.parametrize("retire", ["worker", "request", "terminal", "temporary"])
def test_retired_checkpoint_cannot_replace_the_session(live, retire):
    _ask(live.port, "a")
    before = live.read()
    if retire == "worker":
        live.engine._invalidate_request()
    elif retire == "request":
        live.backend.session_runner(live.session.session_id).interjections = SimpleNamespace(request_id="next")
    elif retire == "terminal":
        live.backend._logged_turns.discard(live.session.session_id)
    else:
        live.session.is_temp = True
    _done(live.port, "a")
    assert live.read() == before and not live.notifications
    assert len(live.session.messages) == 1


def test_parallel_recovery_saves_only_matched_results_until_completion(live):
    _ask(live.port, "a", "b", "c")
    _done(live.port, "c")
    rows = live.read()
    assert [m["role"] for m in rows] == ["user", "assistant", "tool"]
    assert [call["id"] for call in rows[1]["tool_calls"]] == ["c"]
    assert rows[-1]["tool_call_id"] == "c" and rows[-1]["content"] == "结果-c"
    assert rows[-1]["_context_ingested"]
    live.port._emit({"type": "result", "id": "a", "ok": False, "text": "本地失败"})
    rows = live.read()
    assert [call["id"] for call in rows[1]["tool_calls"]] == ["a", "c"]
    assert [m["tool_call_id"] for m in rows[2:]] == ["a", "c"]
    assert rows[2]["success"] is False
    # 恢复副本不能修改运行中的上下文、向模型提前交付或触发界面收尾。
    assert len(live.session.messages) == 1
    assert len(live.port._current_session_messages) == 2
    assert live.port.context_preview()[0] is None and not live.notifications
    _done(live.port, "b")
    rows = live.read()
    assert [call["id"] for call in rows[1]["tool_calls"]] == ["a", "b", "c"]
    assert [m["tool_call_id"] for m in rows[2:]] == ["a", "b", "c"]
    assert len(live.session.messages) == 5 and not live.notifications


def test_late_partial_parallel_result_cannot_revert_completed_batch(live, qapp):
    from concurrent.futures import ThreadPoolExecutor

    _ask(live.port, "a", "b")
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(_done, live.port, "b").result(timeout=5)
    # 子线程先入队，当前线程先完成最后一个工具。旧回调要丢弃。
    _done(live.port, "a")
    live.port._emit({"type": "delta", "text": "后续正文"})
    qapp.processEvents()
    rows = live.read()
    assert [m["tool_call_id"] for m in rows[2:-1]] == ["a", "b"]
    assert rows[-1]["content"] == "后续正文" and rows[-1]["_partial"]


@pytest.mark.parametrize("at", ["before_user", "during_reasoning", "before_first_result", "before_full", "after_full"])
def test_busy_database_retries_the_snapshot_before_newer_pieces(live, store, monkeypatch, at):
    hm = live.backend._history_manager
    monkeypatch.setattr(hm, "_retry_later", lambda: None)
    db = store._db._conn
    db.execute("PRAGMA busy_timeout=1")
    locker = sqlite3.connect(store._db_path)
    try:
        if at == "before_user":
            locker.execute("BEGIN IMMEDIATE")
            live.engine._emit("user_added", live.session)
        if at == "during_reasoning":
            locker.execute("BEGIN IMMEDIATE")
        _ask(live.port, "a", "b", reasoning="已知")
        if at == "before_first_result":
            locker.execute("BEGIN IMMEDIATE")
        _done(live.port, "b")
        if at == "before_full":
            locker.execute("BEGIN IMMEDIATE")
        _done(live.port, "a")
        if at == "after_full":
            locker.execute("BEGIN IMMEDIATE")
        live.port._emit({"type": "reasoning", "text": "第2段"})
        live.port._emit({"type": "delta", "text": "正文2"})
    finally:
        locker.close()
        db.execute("PRAGMA busy_timeout=5000")
    live.port._emit({"type": "delta", "text": "结尾"})
    assert hm.flush_for_exit()
    rows = live.read()
    assert [m["role"] for m in rows] == ["user", "assistant", "tool", "tool", "assistant"]
    assert rows[-1]["content"] == "正文2结尾"
    assert [m["reasoning_content"] for m in rows if m["role"] == "assistant"] == ["已知", "第2段"]
    assert [m["tool_call_id"] for m in rows[2:-1]] == ["a", "b"]


@pytest.mark.parametrize("what", ["clear", "newer", "remove", "editor", "reload_newer", "reload_remove"])
@pytest.mark.parametrize("step", ["mid", "after"])
def test_turn_cannot_revive_deleted_or_replaced_history(live, store, what, step):
    hm = live.backend._history_manager
    sid = live.session.session_id
    _ask(live.port, "a", "b")
    if step == "after":
        _done(live.port, "b")
    other = [{"role": "user", "content": "另一个问题"}]
    reload = what.startswith("reload_")
    what = what.removeprefix("reload_")
    if what == "clear":
        assert hm.save_cleared_session(sid)
    elif what == "newer":
        assert store.save_session({"session_id": sid, "messages": other})
    elif what == "remove":
        assert store.delete_session(sid)
    elif what == "editor":
        assert hm.update_session_by_id(sid, other)
    if reload:
        hm._db_signature_stored = None
        hm._reload_if_db_changed()
    if step == "mid":
        _done(live.port, "b")
    _done(live.port, "a")
    live.port._emit({"type": "delta", "text": "迟到"})

    def check():
        got = store.get_full_messages(sid)
        if what == "remove":
            assert store.get_session_header(sid) is None
        elif what == "clear":
            assert got == []
        else:
            assert len(got) == 1 and got[0]["content"] == "另一个问题"

    check()
    live.port.finished_with_messages.emit(live.port.get_interrupted_messages())
    condition = live.backend._runner_persist_condition
    with condition:
        assert condition.wait_for(lambda: not live.backend._runner_persist_worker_running, 5)
    check()


@pytest.mark.parametrize("when", ["early", "late"])
def test_pending_interject_at_checkpoint(live, when):
    item = {"role": "user", "content": "待处理", "_interject_pending": True, "_interject": True, "_turn_id": "more"}
    _ask(live.port, "1", "2")
    if when == "early":
        live.session.messages.append(item)
    _done(live.port, "2")
    if when == "late":
        live.session.messages.append(item)
    _done(live.port, "1")
    live.port._emit({"type": "reasoning", "text": "等待插话"})
    rows = live.read()
    assert [m.get("content") for m in rows if m.get("role") == "user"] == ["问题", "待处理"]
    assert sum(bool(m.get("_interject_pending")) for m in rows) == 1
    assert [m.get("tool_call_id") for m in rows if m.get("role") == "tool"] == ["1", "2"]
    assert rows[-1]["reasoning_content"] == "等待插话"


@pytest.mark.parametrize("release", ["none", "messages", "reload"])
def test_pending_interject_and_title_do_not_stop_the_live_turn(live, store, release):
    hm = live.backend._history_manager
    sid = live.session.session_id
    _ask(live.port, "a")
    if release == "messages":
        assert hm.remove_session(sid)
    elif release == "reload":
        hm._db_signature_stored = None
        hm._reload_if_db_changed()
    assert hm.rename_session(sid, "手动标题")
    assert hm.set_session_pinned(sid, True)
    pending = {"role": "user", "content": "插入", "_turn_id": "more", "_interject": True, "_interject_pending": True}
    live.session.messages.append(pending)
    assert hm.update_session_by_id(sid, list(live.session.messages))
    _done(live.port, "a")
    live.port._emit({"type": "delta", "text": "后续回答"})
    saved = live.read()
    assert [m.get("tool_call_id") for m in saved if m["role"] == "tool"] == ["a"]
    assert sum(bool(m.get("_interject_pending")) for m in saved) == 1
    assert saved[-1]["content"] == "后续回答"
    header = store.get_session_header(sid)
    assert header["title"] == "手动标题" and header["pinned"]


def test_clear_then_new_question_can_save_again(live):
    hm = live.backend._history_manager
    sid = live.session.session_id
    _ask(live.port, "old")
    assert hm.save_cleared_session(sid)
    _done(live.port, "old")
    assert not live.read()
    live.session.set_messages([{"role": "user", "content": "新提问", "_turn_id": "next"}])
    live.engine._emit("user_added", live.session)
    live.port._emit({"type": "delta", "text": "新回答"})
    assert [r["content"] for r in live.read()] == ["新提问", "新回答"]


def test_background_reply_cannot_rebind_after_refresh(live, store):
    hm = live.backend._history_manager
    sid = live.session.session_id
    live.backend.bind_ui_session(live.other.session_id, live.other)
    _ask(live.port, "a")
    _done(live.port, "a")
    assert store.save_session({"session_id": sid, "messages": [{"role": "user", "content": "另一个问题"}]})
    hm._db_signature_stored = None
    hm._reload_if_db_changed()
    live.port._emit({"type": "delta", "text": "迟到的正文"})
    assert [m["content"] for m in live.read()] == ["另一个问题"]
    live.engine._emit("error", "中断")
    condition = live.backend._runner_persist_condition
    with condition:
        assert condition.wait_for(lambda: not live.backend._runner_persist_worker_running, 5)
    assert [m["content"] for m in live.read()] == ["另一个问题"]


def test_history_refresh_waiting_for_write_cannot_deadlock_checkpoint(live):
    # 刷新已经取得加载锁，下一步要进入历史锁。已加载的保存路径不能持历史锁反向等它。
    import threading

    hm = live.backend._history_manager
    _ask(live.port, "a")
    assert hm._history_loaded
    started, release = threading.Event(), threading.Event()

    def hold():
        with hm._history_load_lock:
            started.set()
            release.wait(5)

    worker = threading.Thread(target=hold)
    worker.start()
    assert started.wait(3)
    blocked = threading.Event()

    def unblock():
        blocked.set()
        release.set()

    timer = threading.Timer(1, unblock)
    timer.start()
    try:
        _done(live.port, "a")
    finally:
        release.set()
        timer.cancel()
        worker.join(3)
    assert not blocked.is_set()
    assert live.read()[-1]["tool_call_id"] == "a"


def test_idle_plugin_save_does_not_inherit_the_cancelled_writer(live):
    hm = live.backend._history_manager
    sid = live.session.session_id
    _ask(live.port, "old")
    assert hm.save_cleared_session(sid)
    _done(live.port, "old")
    live.backend._handle_runner_event(sid, "stream_finished", ())
    assert sid not in live.backend._logged_turns
    messages = [{"role": "user", "content": "插件任务"}]
    assert live.backend.save_messages_to_session(messages, session_id=sid)
    assert [r["content"] for r in live.read()] == ["插件任务"]


def test_new_turn_owns_writes_even_when_an_old_snapshot_is_still_queued(live, monkeypatch):
    hm = live.backend._history_manager
    sid = live.session.session_id
    queue = []
    monkeypatch.setattr(
        live.backend, "_queue_runner_session_persist", lambda _, snapshot, *args: queue.append(snapshot)
    )
    _ask(live.port, "old")
    _done(live.port, "old")
    live.port.finished_with_messages.emit(live.port.get_interrupted_messages())
    assert len(queue) == 1
    assert hm.save_cleared_session(sid)
    live.session.set_messages([{"role": "user", "content": "再次发送", "_turn_id": "new"}])
    live.engine._emit("user_added", live.session)
    live.backend._write_runner_session_snapshot(hm, queue.pop())
    assert [m["content"] for m in live.read()] == ["再次发送"]


def test_active_mail_prewrite_keeps_later_tool_results_and_stream(live):
    session = live.session
    _ask(live.port, "a")
    _done(live.port, "a")
    session.add_user_message(
        "处理中",
        _hook_injected=True,
        _hook_event="SubagentMail",
        _delivery_id="evt",
        _subagent_mail={"event_id": "evt", "pending": True},
    )
    assert live.backend._persist_internal_delivery(session)
    assert live.read()[-1]["_delivery_id"] == "evt"
    _ask(live.port, "b")
    _done(live.port, "b")
    live.port._emit({"type": "delta", "text": "处理进展"})
    rows = live.read()
    assert [r["tool_call_id"] for r in rows if r["role"] == "tool"] == ["a", "b"]
    assert rows[-1]["content"] == "处理进展"


def test_idle_mail_reusing_persisted_input_starts_its_own_turn(live):
    backend = live.backend
    session = live.session
    sid = session.session_id
    backend._handle_runner_event(sid, "stream_finished", ())
    session.add_user_message(
        "空闲汇报",
        _hook_injected=True,
        _hook_event="SubagentMail",
        _delivery_id="idle",
        _subagent_mail={"event_id": "idle", "pending": True, "starts_reply": True},
    )
    assert backend._persist_internal_delivery(session)
    backend._set_mail_pending(session, "idle", False)
    runner = backend.session_runner(sid)
    runner.bind_callbacks(sid, live.engine)
    # 来信早已入库，执行端不会再添加一次用户消息。
    backend._handle_runner_event(sid, "messages_updated", (list(session.messages),), request_id="next")
    backend._handle_runner_event(sid, "stream_started", (), request_id="next")
    assert backend._persist_internal_delivery(session)
    backend.bind_ui_session(live.other.session_id, live.other)
    backend.bind_ui_session(sid, session)
    backend._handle_runner_event(sid, "content_received", ("收到汇报",), request_id="next")
    saved = live.read()
    assert sum(m.get("_delivery_id") == "idle" for m in saved) == 1
    assert saved[-1]["content"] == "收到汇报" and saved[-1]["_partial"]
    assert backend._history_manager.save_cleared_session(sid)
    backend._handle_runner_event(sid, "content_received", ("迟到片段",), request_id="next")
    assert not live.read()


def test_idle_subagent_reply_footer_subscribes_to_the_delivery_not_previous_turn(live, qtbot, monkeypatch):
    from importlib import import_module
    from unittest.mock import Mock

    from PyQt5.QtWidgets import QWidget

    from plugins.runtime_service.services.observations import Observations

    live.engine.cleanup()
    session = live.session
    sid = session.session_id
    live.backend._handle_runner_event(sid, "stream_finished", ())
    monkeypatch.setattr(live.engine._adapter, "build_messages", lambda *args, **kwargs: [])
    for delivery, boundary in (("mail-head", {"starts_reply": True}), ("mail-tail", {"reply_group": "mail-head"})):
        session.add_user_message(
            "完成", _hook_event="SubAgentFinished", _hook_injected=True, _delivery_id=delivery,
            _subagent_mail=dict(kind="final", body="完成", event_id=delivery, **boundary),
        )
    assert live.engine.send_message(
        "完成", _hook_event="SubAgentFinished", _hook_injected=True, _delivery_id="mail-head",
        _llm_config={"model": "test"},
    )
    port = live.engine.get_current_worker()
    assert port is not None and port is not live.port
    store = Observations(Mock(return_value={}))
    runtime = SimpleNamespace(id="test", label="Test")
    old = store.begin(runtime, dict(session_id=sid, message_turn_id="turn", temporary=True))
    old.finish("completed")
    observed = store.begin(runtime, dict(session_id=sid, message_turn_id=port.message_turn_id, temporary=True))
    plugin = import_module("plugins.runtime-insights.ui").Insights({
        "runtime.turn.subscribe": store.subscription(None, SimpleNamespace(scope=None)),
        "runtime.turn.metrics": store.metrics,
    })
    card = QWidget()
    qtbot.addWidget(card)
    updates = []
    ctx = dict(card=card, role="assistant", streaming=True, session_id=sid, turn_id="mail-head")
    ctx["refresh_stats"] = lambda: updates.append(plugin.footer(ctx)["text"])
    try:
        assert store.metrics(sid, "mail-head") is not None
        assert store.metrics(sid, "turn")["status"] == "completed"
        assert store.metrics(sid, "mail-tail") is None
        plugin.footer(ctx)
        observed.request()
        observed.stream_usage(dict(completion_tokens=24, cost_usd=0.25, cost_reported=True), 700, 200)
        qtbot.waitUntil(lambda: any("48.0 t/s" in text and "$0.25" in text for text in updates))
    finally:
        plugin.close()
        live.engine.cleanup()


@pytest.mark.parametrize("finish", ["continue", "retire", "cancel"])
def test_worker_waits_for_the_queued_batch_before_next_request(live, qtbot, finish):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    _ask(live.port, "a")
    posted = Event()
    returned = Event()
    live.port.tool_checkpoint.connect(lambda *_: posted.set(), mode="direct")

    def generate():
        _done(live.port, "a")
        returned.set()
        # 模拟模型下一次请求立即到达。此处从独立连接读取，不能再等下一段输出。
        return live.read()

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(generate)
        try:
            assert posted.wait(3)
            # 保持主线程队列暂停，确认仅投递恢复副本不会让运行时提前继续。
            assert not returned.wait(0.1)
            if finish == "cancel":
                live.engine._invalidate_request()
                live.port.cancel()
            else:
                if finish == "retire":
                    live.engine._invalidate_request()
                qtbot.waitUntil(future.done, timeout=3000)
            rows = future.result(timeout=1)
        finally:
            live.port._closed.set()
    if finish == "continue":
        assert rows[-1].get("tool_call_id") == "a"
    else:
        assert all(m["role"] != "tool" for m in rows)
