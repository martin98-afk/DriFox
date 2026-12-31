"""关窗前保存仍可读取会话。已撤销的回调和定时器不再唤醒旧窗口。"""

import sqlite3
import time
from contextlib import closing
from threading import Event, Thread, current_thread
from types import SimpleNamespace
from weakref import ref

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QObject, QTimer
from PyQt5.QtGui import QCloseEvent
from PyQt5.QtWidgets import QApplication, QWidget

from plugins.qt_frontend import session_client, session_events
from plugins.qt_frontend.dispatch import QtDispatcher
from plugins.qt_frontend.session_client import SessionClient
from tests.widgets.test_message_card_renderer_pid import deferred_history, history  # noqa: F401


class _Transport:
    def __init__(self):
        self.events = []
        self.session = SimpleNamespace(session_id="live", messages=[{"role": "user", "content": "问题"}])

    def command(self, token, name, *args, **kwargs):
        self.events.append(name)
        if name == "attach":
            return "token"
        assert token == "token"
        if name == "persist_session":
            return self.session.session_id, False

    def state(self, token, name, *args):
        assert token == "token"
        self.events.append(name)
        return {"session_ids": ("live",), "get_current_session": self.session, "memory_ready": True}.get(name)

    def subscribe(self, token, name, callbacks):
        assert token == "token" and name == "notices"
        self.notices = callbacks
        return lambda: None


def _closing_window(client):
    from plugins.qt_frontend import main_widget as mw

    win = mw.OpenAIChatToolWindow.__new__(mw.OpenAIChatToolWindow)
    QWidget.__init__(win)
    win._window_id = "isolated-close-event"
    win.backend = client
    client.setParent(win)
    win.session_manager = win.backend.session_manager
    win._initialization_in_progress = False
    win._response_start_time = None
    win._session_dirty = True
    win._rendered_card_count = 0
    win._current_project = "project"
    win._current_workdir = {"project": "workdir"}
    win._last_known_worktree = ""
    win._sync_active_windows_to_team_manager = lambda: None
    win._notify_history_data_changed = lambda broadcast=True: None
    win._team_kwargs_for_session = lambda session: {}
    win._disconnect_command_shortcut_cleanup = lambda: None
    win._publish_request_activity = lambda kind, summary="", call_id="", session=None: None
    return win


@pytest.mark.parametrize(
    "writes_log,starting,fail",
    [(False, False, False), (True, False, False), (False, True, False), (False, False, True)],
)
def test_close_uses_live_client_for_save_and_release(qapp, monkeypatch, writes_log, starting, fail):
    from plugins.qt_frontend import main_widget as mw

    transport = _Transport()
    win = _closing_window(SessionClient("isolated-close-event", None, transport=transport))
    win._initialization_in_progress = starting
    win._launch_background_finalize = lambda: transport.events.append("finalize")
    transport.session._has_user_message_cached = True
    releases, directories = [], []

    def flush():
        if fail:
            raise OSError("写盘失败")
        return "pending"

    win.history_manager = SimpleNamespace(
        writes_message_log=writes_log,
        flush_pending_async=flush,
        release_messages_except=lambda owned, extra_skip: releases.append((owned, extra_skip)),
    )
    monkeypatch.setattr(mw.window_registry, "alive_window_instances", lambda: [object()] if fail else [])
    monkeypatch.setattr(
        session_client, "engine_memory", lambda: SimpleNamespace(set_working_directory=lambda *a: directories.append(a))
    )
    try:
        win.closeEvent(QCloseEvent())
        assert transport.events[-1] == "detach"
        assert transport.events.count("detach") == 1
        save = not (writes_log or starting)
        assert transport.events.count("persist_session") == int(save)
        assert releases == ([] if fail else [({"live"}, {"pending"} if save else None)])
        assert directories == ([] if starting or fail else [("project", "workdir")])
    finally:
        sip.delete(win)


def _read_committed(manager, sid):
    from plugins.storage_backend.store import message_log
    from plugins.storage_backend.store.session_repository import revive_vision_image_refs

    assert manager._wait_inflight_saves(timeout=5.0)
    with closing(sqlite3.connect(manager._session_store._db_path)) as reader:
        row = reader.execute(
            "SELECT messages, project, worktree_path FROM sessions WHERE session_id=?", (sid,)
        ).fetchone()
        if row is None:
            return [], None, None
        messages = message_log.read_messages(reader, sid, message_log.revision(row[0]), 0, full=True)
        return revive_vision_image_refs(messages), row[1], row[2]


@pytest.mark.parametrize(
    "action",
    [
        "close",
        "pending",
        "updated",
        "deleted",
        "switched",
        "truncated",
        "temporary",
        "log",
        "previous-turn",
        "interjected",
        "empty",
    ],
)
def test_close_persists_worker_result_after_detach(qapp, request, action):
    """关窗后才返回的快照只能更新本轮已保存的旧存储记录。"""
    from plugins.session_backend.core.conversation.chat_session import SessionManager
    from plugins.session_backend.core.conversation.config import ConversationConfig
    from plugins.session_backend.core.conversation.core import ConversationCore
    from plugins.session_backend.core.conversation.execution import SessionExecution
    from plugins.session_backend.services import clients

    manager = request.getfixturevalue("history" if action == "log" else "deferred_history")
    client = SessionClient("isolated-close-event", None)
    owner = clients.by_scope("isolated-close-event")
    assert owner is not None
    backend = owner.backend
    backend._history_manager = manager
    backend._session_manager = SessionManager()
    session = backend._session_manager.create_new_session()
    question = [
        {"type": "text", "text": "问题"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,QQ=="}},
    ]
    session.add_user_message(question, _turn_id="this-turn")
    session.is_temp = action == "temporary"
    sid = session.session_id
    backend._ui_session_id = sid
    interrupted = [
        *session.messages,
        {"role": "assistant", "reasoning_content": "最后的推理", "content": "最后一段"},
    ]
    if action == "previous-turn":
        interrupted[0] = dict(session.messages[0], content="旧问题", _turn_id="another-turn")
    if action == "empty":
        interrupted.clear()
        session.add_assistant_message("已有片段")
    if action == "interjected":
        session.add_user_message("稍后发送", _interject_pending=True)
    if action == "log":
        assert manager.save_session(session.messages, session_id=sid)
    waiting, resume = Event(), Event()
    threads = []

    def wait(timeout):
        threads.append(current_thread())
        waiting.set()
        return resume.wait(timeout / 1000)

    core = ConversationCore.create(lambda: {}, None, backend, backend._session_manager)
    executor = SessionExecution(core, ConversationConfig(), None, None)
    executor._is_streaming = True
    executor._current_worker = SimpleNamespace(
        isRunning=lambda: not resume.is_set(),
        cancel=lambda: None,
        wait=wait,
        requestInterruption=lambda: None,
        get_interrupted_messages=lambda: interrupted,
        cleanup=lambda: None,
    )
    backend._chat_engine = SimpleNamespace(
        is_streaming=False,
        conversation_executor=executor,
        cancel_streaming=executor.cancel_worker,
        clear_callbacks=lambda: None,
        cleanup_worker=executor.cleanup,
    )
    win = _closing_window(client)
    win.history_manager = manager
    win._reply_token = object()
    win._finalized_reply = win._truncation_sentinel = None
    win._current_assistant_card = SimpleNamespace(_turn_id="this-turn", _provider_config_id="original-config")
    win._current_provider_name = "test-provider"
    win._current_model_name = "test-model"
    win._current_session_id = sid
    win._current_workdir = {}
    win._is_streaming = True
    win._session_switched = action == "switched"
    if action == "truncated":
        win._truncation_sentinel = {"session_id": sid}
    win._last_known_worktree = "old-workdir"
    win._response_start_time = time.time() - 5
    try:
        if action in ("pending", "switched"):
            client.cancel_streaming()
            win._launch_background_finalize()
            assert waiting.wait(1)
        if action == "switched":
            other = backend._session_manager.create_new_session()
            other.add_user_message("另一个项目")
            sid = win._current_session_id = backend._ui_session_id = other.session_id
            win._current_project = "other-project"
            win._last_known_worktree = "new-workdir"

        win.closeEvent(QCloseEvent())
        assert waiting.wait(1)
        assert not client._key and backend._session_manager is None
        assert win._stop_elapsed is not None
        elapsed = round(win._stop_elapsed, 1)
        assert elapsed >= 5
        window = ref(win)
        sip.delete(win)
        del win
        assert window() is None
        messages, _, _ = _read_committed(manager, sid)
        before: list[object] = [] if action == "temporary" else [question]
        if action == "switched":
            before = ["另一个项目"]
        elif action == "empty":
            before.append("已有片段")
        elif action == "interjected":
            before.append("稍后发送")
        assert [m["content"] for m in messages] == before
        if action == "updated":
            assert manager.update_session_by_id(
                sid, [{"role": "user", "content": "新对话"}], worktree_path="new-workdir"
            )
            manager.flush()
        if action == "deleted":
            assert manager.delete_history_by_id(sid)
    finally:
        if not sip.isdeleted(client):
            client.cleanup()
        resume.set()
        for thread in threads:
            thread.join(5)
            assert not thread.is_alive()
    assert len(threads) == 1
    assert not manager._snapshot_state()[1]
    messages, project, directory = _read_committed(manager, sid)
    contents = [m["content"] for m in messages]
    if action in ("close", "pending", "interjected", "empty"):
        expected = [question, "已有片段" if action == "empty" else "最后一段"]
        if action == "interjected":
            expected.append("稍后发送")
        assert contents == expected
        assert messages[1]["elapsed"] == elapsed
        assert messages[1]["config_id"] == "original-config"
        if action != "empty":
            assert messages[1]["reasoning_content"] == "最后的推理"
        assert (project, directory) == ("project", "old-workdir")
    elif action == "switched":
        assert contents == ["另一个项目"] and (project, directory) == ("other-project", "new-workdir")
    elif action == "updated":
        assert contents == ["新对话"] and directory == "new-workdir"
    elif action in ("deleted", "temporary"):
        assert not messages and project is None
    else:
        assert contents == [question]


def test_server_logged_stream_does_not_read_or_update_the_mirror(qapp):
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
    from plugins.session_backend.services.clients import _NOTICES

    transport = _Transport()
    client = SessionClient("scope", None, transport=transport)
    try:
        assert set(transport.notices) == _NOTICES
        window = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
        window._is_streaming = True
        window._session_switched = False
        window.backend = client
        window.session_manager = client.session_manager
        window.history_manager = SimpleNamespace(writes_message_log=True)
        transport.session._has_user_message_cached = True
        for field in ("reasoning_content", "content"):
            window._persist_stream_piece(field, "新片段")
        assert transport.events == ["attach"]
    finally:
        client.cleanup()


def test_late_notice_after_cleanup_and_shutdown(qapp):
    transport = _Transport()
    client = SessionClient("scope", None, transport=transport)
    seen = []
    deliver = transport.notices["stream_finished"]
    deliver("无人订阅")
    client.stream_finished.connect(seen.append)
    deliver("正文" * 8000)
    client.cleanup()
    deliver("关闭后")
    sip.delete(client)
    deliver("销毁后")
    assert transport.events.count("detach") == 1
    assert seen == ["正文" * 8000]


class _IdleWindow(QObject):
    _is_streaming = False
    _deferred_send_pending = False
    _is_destroyed = False
    _pending_message_queue: tuple[str, ...] = ()
    _window_id = "scope"
    busy = True

    def __init__(self):
        super().__init__()
        self._reply_token = object()
        self.session_manager = SimpleNamespace(get_current_session=lambda: SimpleNamespace(session_id="s"))
        self.sent = []

    def _worker_actually_busy(self):
        return self.busy

    def _on_send_clicked(self, command, **kwargs):
        self._is_streaming = True
        self.sent.append(kwargs["session_ticket"][-1])


@pytest.fixture
def idle(monkeypatch):
    state = SimpleNamespace(key=1, calls=[])

    def invoke(cb, event, **kwargs):
        state.calls.append(event)
        return {"key": state.key} if event == "pending" else {"text": "继续"}

    def listeners():
        yield "task", invoke, {"session.send"}

    def valid(ticket, sid):
        state.calls.append("validate")
        return ticket[-1] == state.key

    events = SimpleNamespace(
        listeners=listeners,
        invoke=invoke,
        valid=valid,
        context_messages=lambda *a: [],
    )
    monkeypatch.setattr(session_events, "engine_session_events", events)
    actions = SimpleNamespace(get_action_queue=lambda: SimpleNamespace(peek=lambda _: []))
    monkeypatch.setattr(session_events, "action_queue", actions)
    return state


def test_repeated_idle_wake_keeps_one_retry_and_uses_latest_ticket(idle, qapp):
    win = _IdleWindow()
    for _ in range(50):
        session_events.schedule(win)
    qapp.processEvents()
    assert idle.calls.count("pending") == 50
    assert idle.calls.count("validate") == 1
    idle.key = 2
    session_events.schedule(win)
    win.busy = False
    qapp.processEvents()
    assert win.sent == [2]
    assert idle.calls.count("idle") == 1


def test_queued_idle_does_not_retain_window_or_wake_dead_qobject(idle, qapp):
    win = _IdleWindow()
    win.busy = False
    session_events.schedule(win)
    win._is_destroyed = True
    sip.delete(win)
    qapp.processEvents()
    assert win.sent == []
    win = _IdleWindow()
    session_events.schedule(win)
    qapp.processEvents()
    owner = ref(win)
    del win
    assert owner() is None


def test_idle_skips_stale_reply_and_busy_queue(idle, qapp):
    win = _IdleWindow()
    win.busy = False
    session_events.schedule(win)
    win._reply_token = object()
    qapp.processEvents()
    assert win.sent == []
    session_events.schedule(win)
    win._pending_message_queue = ("用户输入",)
    qapp.processEvents()
    assert "idle" not in idle.calls
    assert win.sent == []


def test_zero_delay_from_worker_is_queued_once_in_order(qapp):
    bridge = QtDispatcher(None)
    callbacks = []

    def queue():
        bridge.schedule(0, lambda: callbacks.append(("timer", current_thread())))
        bridge.post(lambda: callbacks.append(("post", current_thread())))

    worker = Thread(target=queue)
    worker.start()
    worker.join(3)
    assert callbacks == []
    qapp.processEvents()
    assert callbacks == [("timer", current_thread()), ("post", current_thread())]


def test_dispatcher_destroyed_before_and_during_callbacks(qapp, monkeypatch):
    bridge = QtDispatcher(None)
    timers, calls = [], []
    monkeypatch.setattr(QTimer, "singleShot", lambda delay, fn: timers.append(fn))
    bridge.schedule(100, lambda: calls.append("stale"))
    bridge._run(lambda: sip.delete(bridge))
    timers.pop()()
    assert not calls


def test_dispatcher_wait_consumes_one_shot_condition_once(qapp):
    bridge = QtDispatcher(None)
    checks = iter((False, True, False))
    bridge.post(lambda: None)
    assert bridge.wait(lambda: next(checks), 500)


def test_dispatcher_wait_propagates_predicate_exception(qapp, qtbot):
    bridge = QtDispatcher(None)
    calls = []

    def ready():
        if calls:
            raise ValueError("已撤销的等待")
        return False

    bridge.post(lambda: calls.append("event"))
    with qtbot.captureExceptions() as errors, pytest.raises(ValueError, match="已撤销的等待"):
        bridge.wait(ready, 50)
    assert not errors
    assert bridge.receivers(bridge.delivered) == 0


def test_shortcuts_do_not_touch_gui_when_only_core_event_loop_exists(qapp, monkeypatch):
    from plugins.qt_frontend import tray_manager

    calls = []
    with monkeypatch.context() as context:
        context.setattr(QApplication, "instance", lambda: QObject())
        context.setattr(tray_manager.TrayManager, "get_instance", lambda: calls.append("tray"))
        session_events._rebind_command_shortcuts(None)
    assert not calls


def test_shutdown_during_nested_wait_releases_loop(qapp):
    bridge = QtDispatcher(None)
    bridge.post(lambda: sip.delete(bridge))
    assert not bridge.wait(lambda: False, 1000)
    assert sip.isdeleted(bridge)
