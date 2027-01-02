# -*- coding: utf-8 -*-
"""ChatBackend 会话级 runner（P2b）。

ConversationService.send(session_id, …) → SessionRuntime.runner.start → 该会话独立引擎；
引擎事件经服务桥按本会话 session_id 发布（订阅者 + 活动表）；切当前会话不停背景会话流，
stop/forget/冷却释放都落在对应会话的 runner/引擎上。
"""

from __future__ import annotations

import threading
import time

import pytest

from plugins.session_events import events as ev
from plugins.session_events.activity import ActivityState
from plugins.session_backend.core.conversation.backend import ChatBackend
from plugins.session_backend.core.conversation.chat_session import ChatSession, SessionManager


class _FakeEngine:
    """最小会话引擎：记录发送/停止/清理，回调可手动触发。"""

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.callbacks: dict = {}
        self.sent: list[tuple[str, dict]] = []
        self.stop_calls: list = []
        self.cleaned = False
        self._streaming = False

    @property
    def is_streaming(self) -> bool:
        return self._streaming

    def set_callback(self, name, cb):
        self.callbacks[name] = cb

    def clear_callbacks(self):
        self.callbacks.clear()

    def send_message(self, text, **kwargs):
        self.sent.append((text, dict(kwargs)))
        self._streaming = True
        self.emit("stream_started")
        return True

    def stop(self, timeout_ms=None):
        self.stop_calls.append(timeout_ms)
        self._streaming = False
        return []

    def cleanup(self):
        self.cleaned = True
        self._streaming = False

    def emit(self, name, *args):
        if name in ("stream_finished", "error"):
            self._streaming = False
        cb = self.callbacks.get(name)
        if cb is not None:
            return cb(*args)
        return None


pytestmark = pytest.mark.usefixtures("isolated_conversation_service")


def _make_backend():
    backend = ChatBackend(window_id="win-p2b")
    sm = SessionManager()
    backend._session_manager = sm
    session_a = sm.create_new_session()
    session_a.session_id = "sess-a"
    session_a.name = "会话A"
    session_b = ChatSession(name="会话B")
    session_b.session_id = "sess-b"
    sm.sessions.append(session_b)
    engines: dict[str, _FakeEngine] = {}

    def _factory(session):
        eng = _FakeEngine(session.session_id)
        engines[session.session_id] = eng
        return eng

    backend._session_engine_factory = _factory
    svc = backend.bind_service()
    return backend, svc, session_a, session_b, engines


def test_background_thread_requires_first_message_and_discards_rejected_start(qapp, monkeypatch):
    from types import SimpleNamespace

    from plugins.session_backend.capabilities import ui_core

    backend, _, source, _, engines = _make_backend()
    backend._history_manager = SimpleNamespace(peek_session_record=lambda sid: None)
    backend.set_current_session(source)
    client = SimpleNamespace(backend=backend, open_threads={}, _get_current_model_config=lambda: {})
    monkeypatch.setattr(ui_core, "_resolve_window_by_id", lambda wid: client)
    start = ui_core._session_thread(client)["start"]
    owned = set(backend._owned_session_ids)
    assert not start("win-p2b", source_id=source.session_id, text="   ")
    assert not client.open_threads and set(backend._owned_session_ids) == owned

    original = _FakeEngine.send_message
    monkeypatch.setattr(_FakeEngine, "send_message", lambda *a, **k: False)
    assert not start("win-p2b", source_id=source.session_id, text="首条消息未通过")
    assert not client.open_threads and set(backend._owned_session_ids) == owned
    monkeypatch.setattr(_FakeEngine, "send_message", original)

    result = start("win-p2b", source_id=source.session_id, text="首条消息")
    sid = result["session_id"]
    assert list(client.open_threads) == [sid]
    assert engines[sid].sent == [("首条消息", {})]
    assert backend._ui_session_id == source.session_id



def test_background_thread_explicit_model_is_set_before_runner(qapp, monkeypatch):
    from types import SimpleNamespace
    from plugins.session_backend.capabilities import ui_core

    backend, _, source, _, engines = _make_backend()
    backend._history_manager = SimpleNamespace(peek_session_record=lambda sid: None)
    backend.set_current_session(source)
    source.metadata["model"] = {"config_id": "p1", "model_name": "m1"}
    selection = SimpleNamespace(
        _valid_configs={"p2": {"capability_type": "chat"}, "embed": {"capability_type": "embedding"}},
        _get_model_list_for_provider=lambda p: ["m2"],
        _resolve_model_config_for=lambda p, m: {"provider_name": "Provider 2"},
    )
    client = SimpleNamespace(
        backend=backend, open_threads={}, _get_current_model_config=lambda: {}, selection=lambda: selection
    )
    monkeypatch.setattr(ui_core, "_resolve_window_by_id", lambda wid: client)
    original_factory = backend._session_engine_factory
    configured = []

    def factory(session):
        configured.append(dict(session.metadata["model"]))
        return original_factory(session)

    backend._session_engine_factory = factory
    start = ui_core._session_thread(client)["start"]
    owned = set(backend._owned_session_ids)
    for provider, model in (("bad", "m2"), ("p2", "bad"), ("embed", "m2"), ("p2", "")):
        assert "error" in start("win-p2b", source_id=source.session_id, text="first", provider=provider, model=model)
    assert set(backend._owned_session_ids) == owned
    assert not configured
    result = start("win-p2b", source_id=source.session_id, text="first", provider="p2", model="m2")
    assert configured == [{"config_id": "p2", "model_name": "m2", "provider_name": "Provider 2"}]
    assert engines[result["session_id"]].sent == [("first", {})]
    assert source.metadata["model"] == {"config_id": "p1", "model_name": "m1"}
    assert backend._ui_session_id == source.session_id



def test_remote_message_actions_use_owned_versioned_rounds(qapp, monkeypatch):
    from copy import deepcopy
    from types import SimpleNamespace
    from plugins.session_backend.capabilities import ui_core
    from plugins.session_backend.capabilities.chat_projection import chat_page, message_version

    backend, service, source, other, engines = _make_backend()
    backend.set_current_session(source)
    source.set_messages([
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c", "type": "function", "function": {"name": "read", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c", "content": "fixture"},
        {"role": "assistant", "content": "answer"},
        {"role": "user", "content": "second"},
        {"role": "assistant", "content": "reply"},
    ])
    other.set_messages([{"role": "user", "content": "unchanged"}])
    writes = []
    backend._history_manager = SimpleNamespace(
        update_session_by_id=lambda sid, messages, **kwargs: writes.append((sid, deepcopy(messages))) or True,
        save_cleared_session=lambda sid, **kwargs: writes.append((sid, [])) or True,
    )
    client = SimpleNamespace(backend=backend)
    monkeypatch.setattr(ui_core, "_resolve_window_by_id", lambda wid: client if wid == "win-p2b" else None)
    monkeypatch.setattr(backend, "_publish_session_activity", lambda *args: None)
    action = ui_core._session_message_action(client)
    sid = source.session_id
    page = chat_page(source, 20)
    version = page["message_version"]
    assert [m["content"] for m in page["messages"]] == ["first", "answer", "second", "reply"]
    assert not action("wrong", sid, "delete", 0, version)["ok"]
    assert not action("win-p2b", sid, "delete", 1, version)["ok"]  # assistant row
    assert not action("win-p2b", sid, "delete", 0, "stale")["ok"]
    assert not writes
    assert action("win-p2b", sid, "delete", 0, version)["ok"]
    assert [m["content"] for m in source.messages] == ["second", "reply"]
    assert writes[-1][0] == sid and len(writes[-1][1]) == 2
    assert other.messages[0]["content"] == "unchanged"
    assert not action("win-p2b", sid, "undo", 0, version)["ok"]
    result = action("win-p2b", sid, "undo", 0, message_version(source))
    assert result["ok"] and result["draft"] == "second"
    assert not source.messages and writes[-1] == (sid, [])
    assert backend._ui_session_id == sid


def test_remote_message_actions_reject_busy_and_protected_rounds(qapp, monkeypatch):
    from types import SimpleNamespace
    from plugins.session_backend.capabilities import ui_core
    from plugins.session_backend.capabilities.chat_projection import message_version

    backend, _, source, _, _ = _make_backend()
    backend.set_current_session(source)
    backend._history_manager = SimpleNamespace(
        update_session_by_id=lambda *a, **k: pytest.fail("拒绝操作不能写入历史"),
        save_cleared_session=lambda *a, **k: pytest.fail("拒绝操作不能清空历史"),
    )
    client = SimpleNamespace(backend=backend)
    monkeypatch.setattr(ui_core, "_resolve_window_by_id", lambda wid: client)
    action = ui_core._session_message_action(client)
    source.set_messages([{"role": "user", "content": "first", "_input_attachments": ["fixture.txt"]}])
    sid = source.session_id
    assert not action("win-p2b", sid, "undo", 0, message_version(source))["ok"]
    source.set_messages([{"role": "user", "content": "mail", "_hook_event": "TeamMail", "_turn_id": "m"}])
    assert not action("win-p2b", sid, "delete", 0, message_version(source))["ok"]
    source.set_messages([{"role": "user", "content": "first"}])
    monkeypatch.setattr(backend, "session_removal_busy", lambda sid: True)
    assert not action("win-p2b", sid, "delete", 0, message_version(source))["ok"]



def test_remote_message_actions_persist_to_sqlite(qapp, monkeypatch, tmp_path):
    from plugins.session_backend.capabilities.chat_projection import message_version
    from plugins.session_backend.services.message_actions import edit_round
    from plugins.storage_backend.store.session_store import SessionStore
    from plugins.storage_backend.utils.db_manager import DatabaseManager
    from tests.core.test_message_log import history

    monkeypatch.setattr(SessionStore, "_instance", None)
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    monkeypatch.setattr(SessionStore, "_start_background_maintenance", lambda *args: None)
    store = SessionStore(str(tmp_path))
    assert store.is_initialized
    try:
        hm = history(store, monkeypatch, tmp_path)
        backend, _, source, other, _ = _make_backend()
        backend._history_manager = hm
        backend.set_current_session(source)
        messages = [
            {"role": "user", "content": "first"}, {"role": "assistant", "content": "reply1"},
            {"role": "user", "content": "second"}, {"role": "assistant", "content": "reply2"},
        ]
        source.set_messages(messages)
        other.set_messages([{"role": "user", "content": "neighbor"}])
        assert hm.save_session(source.messages, session_id=source.session_id, title="target")
        assert hm.save_session(other.messages, session_id=other.session_id, title="neighbor")
        hm.flush()
        monkeypatch.setattr(backend, "_publish_session_activity", lambda *args: None)
        assert edit_round(backend, source.session_id, "delete", 0, message_version(source))["ok"]
        hm.flush()
        assert [m["content"] for m in store.get_full_messages(source.session_id)] == ["second", "reply2"]
        assert [m["content"] for m in store.get_full_messages(other.session_id)] == ["neighbor"]
        assert edit_round(backend, source.session_id, "undo", 0, message_version(source))["ok"]
        hm.flush()
        assert store.get_full_messages(source.session_id) == []
        assert [m["content"] for m in store.get_full_messages(other.session_id)] == ["neighbor"]
    finally:
        store.close()


def test_send_to_session_creates_runner_and_drives_engine(qapp):
    backend, svc, sa, sb, engines = _make_backend()

    rid = backend.send_to_session("sess-a", "hello", session=sa, title="会话A")

    assert rid
    engine = engines["sess-a"]
    assert engine.sent == [("hello", {})]
    row = svc.activity("sess-a")
    assert row is not None and row.state is ActivityState.RUNNING and row.title == "会话A"
    runner = svc.runner_of("sess-a")
    assert runner is not None and runner.engine is engine
    # 幂等：再次获取不重建引擎
    assert backend.ensure_session_runner("sess-a", sa) is runner
    assert len(engines) == 1


def test_session_engine_events_route_to_own_subscriber(qapp):
    backend, svc, sa, sb, engines = _make_backend()
    got_a: list[str] = []
    got_b: list[str] = []
    svc.subscribe("sess-a", lambda sid, e: got_a.append(e["type"]))
    svc.subscribe("sess-b", lambda sid, e: got_b.append(e["type"]))

    backend.send_to_session("sess-a", "hi", session=sa)
    engine = engines["sess-a"]
    engine.emit("content_received", "Hello")
    engine.emit("stream_finished", "Hello")

    assert got_a == [ev.RUN_STARTED, ev.STREAM_STARTED, ev.STREAM_CHUNK, ev.RUN_FINISHED]
    assert got_b == []
    assert svc.activity("sess-a") is None


def test_switching_current_session_keeps_background_runner_streaming(qapp):
    backend, svc, sa, sb, engines = _make_backend()

    backend.send_to_session("sess-a", "hi", session=sa)
    backend.set_current_session(sb)  # 视图切到 B

    engine_a = engines["sess-a"]
    assert engine_a.is_streaming  # 背景会话不停流
    assert svc.activity("sess-a").state is ActivityState.RUNNING

    got: list[str] = []
    svc.subscribe("sess-a", lambda sid, e: got.append(e["type"]))
    engine_a.emit("content_received", "more")
    assert got == [ev.STREAM_CHUNK]

    # B 独立运行，互不影响
    backend.send_to_session("sess-b", "yo", session=sb)
    assert engines["sess-b"].sent == [("yo", {})]
    assert engine_a.is_streaming


def test_service_stop_routes_to_session_runner(qapp):
    backend, svc, sa, sb, engines = _make_backend()
    backend.send_to_session("sess-a", "hi", session=sa)
    backend.send_to_session("sess-b", "yo", session=sb)

    assert svc.stop("sess-a") is True

    assert engines["sess-a"].stop_calls and not engines["sess-b"].stop_calls
    assert svc.activity("sess-a") is None
    assert svc.activity("sess-b").state is ActivityState.RUNNING


def test_same_session_requests_queue_and_continue_after_finish(qapp):
    backend, svc, sa, sb, engines = _make_backend()
    backend.send_to_session("sess-a", "one", session=sa)
    backend.send_to_session("sess-a", "two", session=sa)
    engine = engines["sess-a"]
    assert [t for t, _ in engine.sent] == ["one"]

    engine.emit("stream_finished", "done")

    assert [t for t, _ in engine.sent] == ["one", "two"]


def test_forget_session_stops_runner_and_cleans_engine(qapp):
    backend, svc, sa, sb, engines = _make_backend()
    backend.send_to_session("sess-a", "hi", session=sa)
    engine = engines["sess-a"]

    svc.forget_session("sess-a")

    assert engine.stop_calls
    assert svc.runner_of("sess-a") is None
    assert "sess-a" not in backend._session_runners
    assert engine.cleaned


def test_sweep_release_cleans_runner_engine(qapp):
    backend, svc, sa, sb, engines = _make_backend()
    backend.send_to_session("sess-a", "hi", session=sa)
    engine = engines["sess-a"]
    engine.emit("stream_finished", "done")

    freed = svc.sweep(now=10**12)

    assert "sess-a" in freed
    assert engine.cleaned
    assert svc.runner_of("sess-a") is None
    assert "sess-a" not in backend._session_runners


def test_bind_service_registers_single_release_hook(qapp):
    backend, svc, sa, sb, engines = _make_backend()
    backend.bind_service(svc)
    backend.bind_service(svc)
    assert svc._release_hooks.count(backend._on_service_release_runtime) == 1


def test_cleanup_forgets_runners_and_unhooks_service(qapp):
    backend, svc, sa, sb, engines = _make_backend()
    backend.send_to_session("sess-a", "hi", session=sa)
    engine = engines["sess-a"]

    backend.cleanup()

    assert engine.cleaned
    assert engine.stop_calls
    assert backend._session_runners == {}
    assert svc.runner_of("sess-a") is None
    assert svc.activity("sess-a") is None
    assert backend._on_service_release_runtime not in svc._release_hooks


def test_tool_location_uses_live_index_without_loading_streamed_messages(qapp, tmp_path):
    backend, _, _, _, _ = _make_backend()
    full_reads = []
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    index = {"sess-a": {"project": "A", "worktree_path": str(first), "messages": []}}

    class History:
        def peek_session_record(self, sid):
            return index.get(sid)

        def get_session_by_session_id(self, sid, *, cache_messages):
            full_reads.append((sid, cache_messages))
            return {"project": "B", "workdir": str(second)}

    backend._history_manager = History()
    assert backend.get_session_workdir("sess-a") == str(first)
    assert backend.get_session_project("sess-a") == "A"
    # 工作树切换立即生效，不按轮次缓存目录。未接管的会话不能走历史兜底。
    index["sess-a"] = {"worktree_path": str(second), "project": "A2", "messages": []}
    assert backend.get_session_workdir("sess-a") == str(second)
    assert backend.get_session_project("sess-a") == "A2"
    assert backend.get_session_project("foreign") == "默认项目"
    assert not full_reads
    assert backend.get_session_project("sess-b") == "B"
    assert backend.get_session_workdir("sess-b") == str(second)
    assert full_reads == [("sess-b", False), ("sess-b", False)]


def test_tool_location_outside_index_reads_only_current_header(qapp, tmp_path):
    backend, _, _, _, _ = _make_backend()
    path = tmp_path / "worktree"
    path.mkdir()
    header = {"project": "first", "worktree_path": str(path)}
    calls = []

    class History:
        def peek_session_record(self, sid):
            return None

        def get_session_header(self, sid):
            calls.append(sid)
            return header.copy()

        def get_session_by_session_id(self, *args, **kwargs):
            pytest.fail("工具定位不应加载消息")

    backend._history_manager = History()
    assert backend.get_session_workdir("sess-b") == str(path)
    header.update(project="second", worktree_path="", workdir=str(tmp_path))
    assert backend.get_session_workdir("sess-b") == str(tmp_path)
    assert backend.get_session_project("sess-b") == "second"
    assert backend.get_session_project("foreign") == "默认项目"
    assert calls == ["sess-b"] * 3


class _FakeHistory:
    def __init__(self) -> None:
        self.updated: list = []
        self.saved: list = []

    def update_session_by_id(self, sid, messages, **kwargs):
        self.updated.append((sid, list(messages), kwargs))
        return True

    def save_session(self, messages, **kwargs):
        self.saved.append((list(messages), kwargs))
        return True


def _wait_until(predicate, timeout: float = 2.0) -> bool:
    from PyQt5.QtWidgets import QApplication

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    QApplication.processEvents()
    return predicate()


@pytest.mark.parametrize("existing", [True, False])
def test_runner_context_usage_is_session_owned_and_survives_without_ui(qapp, existing):
    backend, service, foreground, background, engines = _make_backend()
    history = _FakeHistory()
    if not existing:
        history.update_session_by_id = lambda *a, **k: False
    backend._history_manager = history
    sid = background.session_id
    seen = []
    service.subscribe(sid, lambda _, event: seen.append(event))
    backend.send_to_session(sid, "start", session=background)
    engine = engines[sid]
    background.add_user_message("start")
    engine.emit("context_updated", 342189, 522500, True)
    assert seen[-1]["type"] == ev.CONTEXT_UPDATED and seen[-1]["from_api"]
    engine.emit("context_updated", 125, 522500, False)
    engine.emit("context_updated", 0, 522500, True)
    assert background.last_api_prompt_tokens == 342189
    assert background.last_api_message_count == 1 and background.last_api_prompt_from_usage
    assert foreground.last_api_prompt_tokens == 0
    engine.emit("context_activity", {"kind": "running", "model": "test", "token": "private"})
    assert seen[-1]["type"] == ev.CONTEXT_ACTIVITY
    assert service.frontend_snapshot(sid)["context_activity"] == {"kind": "running", "model": "test"}
    engine.emit("context_activity", {"kind": "model", "trigger": "window", "content": "private"})
    assert "content" not in seen[-1] and seen[-1]["kind"] == "model"
    engine.emit("context_updated", 14125, 522500, True)
    engine.emit("stream_finished", "done")
    assert service.frontend_snapshot(sid)["context_activity"] is None
    saved = history.updated[-1][-1] if existing else history.saved[-1][-1]
    assert saved["last_api_prompt_tokens"] == 14125 and saved["last_api_prompt_from_usage"] is True


def test_runner_messages_updated_merges_and_persists_session(qapp):
    backend, svc, sa, sb, engines = _make_backend()
    hm = _FakeHistory()
    backend._history_manager = hm
    backend.send_to_session("sess-a", "hi", session=sa)
    engine = engines["sess-a"]

    # 并发插话：worker 快照之外的新用户消息必须保留
    sa.messages.append({"role": "user", "content": "插话", "_turn_id": "t-2"})
    engine.emit(
        "messages_updated",
        [
            {"role": "user", "content": "hi", "_turn_id": "t-1"},
            {"role": "assistant", "content": "done"},
        ],
    )

    contents = [m.get("content") for m in sa.messages]
    assert "插话" in contents and "done" in contents
    assert hm.updated and hm.updated[-1][0] == "sess-a"

    # stream_finished 再落盘一次最终会话
    n = len(hm.updated)
    engine.emit("stream_finished", "done")
    assert len(hm.updated) == n + 1


def test_runner_persist_falls_back_to_save_session(qapp):
    backend, svc, sa, sb, engines = _make_backend()
    hm = _FakeHistory()
    hm.update_session_by_id = lambda *a, **k: False
    backend._history_manager = hm
    backend.send_to_session("sess-a", "hi", session=sa)
    engine = engines["sess-a"]

    engine.emit("messages_updated", [{"role": "assistant", "content": "done"}])

    assert hm.saved and hm.saved[-1][1].get("session_id") == "sess-a"


@pytest.mark.parametrize("include_request_id", [False, True])
def test_runner_persistence_runs_off_ui_thread_and_coalesces_snapshots(qapp, include_request_id):
    backend, svc, sa, sb, engines = _make_backend()

    class _BlockingHistory(_FakeHistory):
        writes_message_log = True

        def __init__(self):
            super().__init__()
            self.first_write_started = threading.Event()
            self.release_first_write = threading.Event()
            self.write_threads: list[int] = []

        def update_session_by_id(self, sid, messages, **kwargs):
            self.write_threads.append(threading.get_ident())
            if not self.first_write_started.is_set():
                self.first_write_started.set()
                self.release_first_write.wait(timeout=2)
            return super().update_session_by_id(sid, messages, **kwargs)

    hm = _BlockingHistory()
    setattr(backend, "_history_manager", hm)
    backend.send_to_session("sess-a", "hi", session=sa)
    engine = engines["sess-a"]
    rid = svc.snapshot("sess-a")["request_id"]
    assert rid
    terminal_events = []
    if include_request_id:
        backend.set_session_terminal_hook(lambda sid, event, request: terminal_events.append((sid, event, request)),
                                          include_request_id=True)
    else:
        backend.set_session_terminal_hook(lambda sid, event: terminal_events.append((sid, event)))

    ui_thread_id = threading.get_ident()
    started = time.monotonic()
    engine.emit("messages_updated", [{"role": "assistant", "content": "first"}])
    assert time.monotonic() - started < 0.2, "runner callback must return without waiting for SQLite"
    assert hm.first_write_started.wait(timeout=1)

    engine.emit("messages_updated", [{"role": "assistant", "content": "intermediate"}])
    engine.emit("messages_updated", [{"role": "assistant", "content": "latest"}])
    engine.emit("stream_finished", "latest")
    assert terminal_events == [], "terminal callback must wait for the final snapshot to persist"

    hm.release_first_write.set()
    expected = ("sess-a", "stream_finished", rid) if include_request_id else ("sess-a", "stream_finished")
    assert _wait_until(lambda: terminal_events == [expected])
    assert [thread_id for thread_id in hm.write_threads if thread_id == ui_thread_id] == []
    assert len(hm.updated) == 2, "queued intermediate snapshots should collapse to the newest session state"
    assert hm.updated[-1][1][-1]["content"] == "latest"


def test_send_to_session_reloads_background_session_from_history(qapp):
    """统一会话：后台会话切走且 runner 已回收，定向发送从历史重建会话。"""
    backend, svc, sa, sb, engines = _make_backend()

    class _History:
        def get_session_by_session_id(self, sid, *, cache_messages=True):
            if sid != "sess-gone":
                return None
            return {
                "session_id": "sess-gone",
                "title": "后台会话",
                "messages": [{"role": "user", "content": "旧问题"}],
                "project": "项目X",
                "metadata": {},
            }

    backend._history_manager = _History()
    backend._owned_session_ids.add("sess-gone")
    assert backend._session_by_id("sess-gone") is None

    rid = backend.send_to_session("sess-gone", "定时提醒")

    assert rid
    engine = engines["sess-gone"]
    assert engine.sent == [("定时提醒", {})]
    runner = backend.session_runner("sess-gone")
    assert runner is not None and runner.session.name == "后台会话"
    assert runner.session.originating_project == "项目X"


def test_background_session_emits_session_scoped_callback_event(qapp):
    """后台会话（非 UI 绑定）的引擎回调也要发带 session_id 的事件信号。

    system-timer 的事件任务靠该信号判定 watch=agent/会话，原 trace 信号只在
    UI 绑定会话发出且不带 session_id，后台团队成员的事件任务收不到。
    """
    backend, svc, sa, sb, engines = _make_backend()
    backend.bind_ui_session("sess-a", sa)
    backend.send_to_session("sess-b", "做题", session=sb)
    engine_b = engines["sess-b"]
    assert engine_b is not None

    events = []
    backend.session_event.connect(lambda sid, name, payload: events.append((sid, name, payload)))

    engine_b.emit("stream_started")
    engine_b.emit("stream_finished", "完成")

    got = [(sid, name) for sid, name, _payload in events if sid == "sess-b"]
    assert ("sess-b", "stream_started") in got, events
    assert ("sess-b", "stream_finished") in got, events
    fin = next(p for sid, name, p in events if sid == "sess-b" and name == "stream_finished")
    assert fin.get("response") == "完成"


def test_independent_thread_tools_use_sidebar_session_and_keep_parent_running(qapp, tmp_path, monkeypatch):
    from pathlib import Path
    from shutil import copyfile

    from plugins.tool_backend.execution.resources import ToolResources
    from drifox_zero.capabilities.registry import CapabilityRegistry
    from plugins.tool_backend.loaders.plugin_tool_loader import PluginToolWatcher
    from plugins.extension_host.managers.plugin_manager import PluginManager
    from plugins.tool_backend.toolkit.registry import ToolRegistry
    from plugins.storage_backend.utils.history_manager import HistoryManager

    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(HistoryManager, "_init_storage", lambda self: None)
    backend, service, source, other, engines = _make_backend()
    backend._history_manager = HistoryManager()
    backend.set_current_session(source)
    assert backend.send_to_session(source.session_id, "父会话", session=source)

    plugin_name = "system-subagent"
    source_path = Path(__file__).resolve().parents[2] / "plugins" / plugin_name
    root = tmp_path / "plugin-root"
    plugin_path = root / plugin_name
    tool_path = plugin_path / "tools/session_tools.py"
    for relative_path in (".drifox-plugin/plugin.json", "tools/session_tools.py"):
        target_path = plugin_path / relative_path
        target_path.parent.mkdir(parents=True, exist_ok=True)
        copyfile(source_path / relative_path, target_path)
    manager = PluginManager()
    plugin = manager._scan_one_plugin_dir(plugin_path, "system", activate=False)
    assert plugin is not None
    manager._plugins[plugin_name] = plugin
    manager._initialized = True
    monkeypatch.setattr(manager, "is_enabled", lambda _name: True)
    monkeypatch.setattr(PluginManager, "_instance", manager)
    monkeypatch.setattr(CapabilityRegistry, "_instance", CapabilityRegistry())

    registry = ToolRegistry()
    monkeypatch.setattr(ToolRegistry, "_instance", registry)
    watcher = PluginToolWatcher(registry, roots=[root])
    assert watcher.reload_plugin(plugin_name)
    assert {tool.name for tool in registry.list()} == {"create_thread", "read_thread", "wait_threads"}
    executor = ToolResources(workdir=str(tmp_path), backend=backend)

    def invoke(name, owner=source, **kwargs):
        tool = registry.get(name)
        assert tool is not None and tool.group == "子代理"
        return executor.bind(name, context={"session_id": owner.session_id, "_expected_entry": tool, "_cancelled": lambda: False})(kwargs)

    created = invoke("create_thread", title="独立验证", prompt="检查日志")
    assert created.success
    target = created.content["thread_id"]
    assert created.content["status"] == "submitted"
    assert backend.history_manager.peek_session_record(target)["title"] == "独立验证"
    wait_schema = registry.get("wait_threads").schema["function"]["parameters"]["properties"]["timeout"]
    assert wait_schema["default"] == wait_schema["maximum"] == 120
    assert invoke("wait_threads", thread_ids=[target], timeout=0).content["status"] == "timeout"
    assert not invoke("wait_threads", thread_ids=[target], timeout=121).success
    qapp.processEvents()

    assert backend.get_current_session() is source
    assert engines[source.session_id].is_streaming
    assert engines[target].sent == [("检查日志", {})]
    assert not invoke("read_thread", owner=other, thread_id=target).success
    with service._lock:
        assert not service._runtimes[target].subscriptions

    subscribed = threading.Event()
    original_subscribe = service.subscribe

    def subscribe(sid, sink):
        subscription = original_subscribe(sid, sink)
        subscribed.set()
        return subscription

    monkeypatch.setattr(service, "subscribe", subscribe)
    result = []
    waiter = threading.Thread(target=lambda: result.append(invoke("wait_threads", thread_ids=[target], timeout=120)))
    waiter.start()
    assert subscribed.wait(2)
    service.publish(target, ev.QUESTION_REQUESTED, {"question": "验证？"})
    waiter.join(timeout=2)
    assert not waiter.is_alive()
    assert result[0].content["status"] == "needs_attention"
    engines[target].emit(
        "stream_finished", "通过", [{"role": "user", "content": "检查日志"}, {"role": "assistant", "content": "通过"}]
    )
    finished = invoke("wait_threads", thread_ids=[target])
    assert finished.content["status"] == "idle"
    page = invoke("read_thread", thread_id=target, offset=1)
    assert page.content["messages"] == [{"role": "assistant", "content": "通过"}]
    service.release_runtime(target)
    assert invoke("read_thread", thread_id=target, offset=1).content["messages"] == page.content["messages"]

    follow_up = invoke("create_thread", prompt="等待中卸载插件")
    assert follow_up.success
    follow_up_id = follow_up.content["thread_id"]
    qapp.processEvents()
    subscribed.clear()
    result.clear()
    waiter = threading.Thread(target=lambda: result.append(invoke("wait_threads", thread_ids=[follow_up_id])))
    waiter.start()
    assert subscribed.wait(2)
    capabilities = CapabilityRegistry.get_instance()
    original_plugin = tool_path.read_bytes()
    assert b"_WAIT_TIMEOUT_SECONDS = 120" in original_plugin
    tool_path.write_bytes(original_plugin.replace(b"_WAIT_TIMEOUT_SECONDS = 120", b"_WAIT_TIMEOUT_SECONDS = 121"))
    assert watcher.reload_plugin(plugin_name)
    waiter.join(timeout=2)
    assert not waiter.is_alive()
    assert not result[0].success
    with service._lock:
        assert not service._runtimes[follow_up_id].subscriptions
    assert service.snapshot(follow_up_id)["running"]
    reloaded_schema = registry.get("wait_threads").schema["function"]["parameters"]["properties"]["timeout"]
    assert reloaded_schema["default"] == reloaded_schema["maximum"] == 121
    assert invoke("wait_threads", thread_ids=[follow_up_id], timeout=0).content["status"] == "timeout"

    capabilities.unregister("session.thread", surface="tool")
    unavailable = invoke("wait_threads", thread_ids=[target])
    assert not unavailable.success and "请重启应用" in unavailable.error


def test_independent_worktree_uses_source_head_and_leaves_source_changes(tmp_path):
    import subprocess

    from plugins.session_backend.core.conversation.delegated_threads import _create_worktree

    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], text=True).strip()

    git("init", "--quiet")
    source_file = tmp_path / "input.txt"
    source_file.write_bytes(b"committed")
    git("add", "input.txt")
    git(
        "-c",
        "user.name=DriFox",
        "-c",
        "user.email=tests@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "base",
    )
    source_file.write_bytes(b"unsaved")
    source_branch = git("branch", "--show-current")

    from pathlib import Path

    worktree_path = Path(_create_worktree(str(tmp_path), "fixture"))
    assert (worktree_path / "input.txt").read_bytes() == b"committed"
    assert source_file.read_bytes() == b"unsaved"
    assert git("branch", "--show-current") == source_branch
    assert git("rev-parse", "drifox/session-fixture") == git("rev-parse", "HEAD")
