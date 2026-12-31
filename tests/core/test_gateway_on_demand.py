"""通过真实能力池、会话调度器和 SQLite 验证 IM。模型出口用可控的离线回调。"""

from concurrent.futures import Future
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import im_services.gateway as im
from plugins.session_backend.core.conversation.backend import ChatBackend
from plugins.session_backend.core.conversation.chat_session import SessionManager
from plugins.session_backend.core.conversation.service import ConversationService
from plugins.integrations.gateway.base import MessageEvent
from drifox_zero.capabilities.bootstrap import ensure_registered
from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.storage_backend.utils.history_manager import HistoryManager
from im_services.core.commands import resolve
from im_services.core.session_manager import GatewaySessionManager


@pytest.fixture
def env(qapp, tmp_path, monkeypatch):
    from plugins.storage_backend.store.session_store import SessionStore
    from plugins.storage_backend.utils.db_manager import DatabaseManager
    from plugins.qt_frontend.capabilities import history_core
    from plugins.qt_frontend.capabilities import session_lifecycle
    from drifox_zero.sdk import pool_for

    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(SessionStore, "_instance", None)
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    store = SessionStore(str(tmp_path / "db"))
    monkeypatch.setattr("plugins.session_backend.core.conversation.backend.get_session_storage", lambda: store)
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr("plugins.storage_backend.dependencies.active", lambda: store)
    history = HistoryManager()
    monkeypatch.setattr(history, "get_project_list", lambda: ["默认项目", "项目 A"])
    monkeypatch.setattr(history_core, "_history", lambda: history)
    monkeypatch.setattr(ConversationService, "_instance", None)
    monkeypatch.setattr(im.GatewayService, "_instance", None)
    monkeypatch.setattr(session_lifecycle, "registered_windows", lambda: {})
    backend = ChatBackend()
    backend._history_manager = history
    backend._session_manager = SessionManager()
    current = backend._session_manager.create_new_session()
    backend._ui_session_id = current.session_id
    backend._memory_manager = SimpleNamespace(get_working_directory=lambda p: str(tmp_path / p))
    agents = [SimpleNamespace(name=name, description=name) for name in ("plan", "build")]
    backend._agent_manager = SimpleNamespace(list_primary_agents=lambda: agents, get_agent=lambda n: agents[1])
    configs = {k: {"provider_name": k, "模型名称": k + "1", "API密钥": "private-" + k} for k in ("a", "b")}
    host = SimpleNamespace(backend=backend, _valid_configs=configs, _current_provider_name="b",
        cfg=SimpleNamespace(llm_selected_model=SimpleNamespace(value="a")),
        _resolve_model_config_for=lambda k,n: {**configs[k], "config_id":k,"模型名称":n},
        _get_model_list_for_provider=lambda k: [k+"1",k+"2"], _resolve_service_provider=lambda k:k)
    reg = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "get_instance", lambda: reg)
    ensure_registered("ui")
    import json
    from pathlib import Path
    caps = json.loads((Path(im.__file__).parents[1] / ".drifox-plugin/plugin.json").read_text())["capabilities"]
    monkeypatch.setattr(reg, "resolve_declared", lambda plugin: frozenset(caps))
    pool = pool_for(plugin="system-im", host=host, surface="ui")
    monkeypatch.setattr(im, "_pool", lambda: pool)
    manager = GatewaySessionManager(tmp_path)
    route = manager.get_or_create_session(MessageEvent(user_id="me", platform="demo", chat_id="room"))
    svc = im.GatewayService()
    svc._manager = SimpleNamespace(session_manager=manager, get_adapter=lambda _: None)
    engines = {}
    def factory(session):
        engine = MagicMock(is_streaming=False)
        engine.send_message.return_value = True
        engine.callbacks = {}
        engine.set_callback.side_effect = engine.callbacks.__setitem__
        engines[session.session_id] = engine
        return engine
    backend._session_engine_factory = factory
    def dispatch(text, target=route, **extra):
        future = Future()
        svc._on_gateway_input(dict(session_id=target.session_id, platform=target.platform, chat_id=target.chat_id,
                                   user_id=target.user_id,text=text,future=future,**extra))
        return future
    yield SimpleNamespace(**locals())
    svc._disconnect_requests()
    reg.release_plugin("system-im")
    # cleanup 等待后台落盘队列退出，不能在 SQLite 仍写入时关闭连接。
    backend.cleanup()
    assert not backend._runner_persist_worker_running
    store.close()


def test_startup_has_no_conversation_components(monkeypatch, qapp):
    import im_services.core.manager as manager
    monkeypatch.setattr(im.GatewayService, "_instance", None)
    fake = MagicMock()
    monkeypatch.setattr(manager, "create_platform_manager", lambda *_: fake)
    svc = im.GatewayService()
    svc.ensure_started()
    svc.ensure_started()
    fake.start_all_async.assert_called_once()
    assert not any(hasattr(svc, k) for k in ("_engine", "_tool_resources", "_agent_manager", "_components_lock"))
    svc.shutdown()
    fake.shutdown.assert_called_once()


def test_project_model_agent_and_restore(env, tmp_path, qtbot):
    e = env
    def command(text):
        return resolve(e.pool, e.manager, e.route, text)[1]
    assert "a1" in command("/model")
    assert "b2" in command("/model b")
    assert "✅" in command("/model b b2")
    assert "✅" in command("/agent build")
    assert "项目 A" in command("/project")
    old = e.route.metadata["chat_session_id"]
    assert "项目 A" in command("/project 2")
    sid = e.route.metadata["chat_session_id"]
    assert old != sid and old[:12] in command("/session")
    assert "b2" in command("/status")
    future = e.dispatch("hello")
    assert not future.done()
    engine = e.engines[sid]
    cfg = engine.send_message.call_args.kwargs["_llm_config"]
    assert cfg["模型名称"] == "b2" and cfg["API密钥"] == "private-b"
    assert e.backend.get_session_workdir(sid) == str(tmp_path / "项目 A")
    assert e.backend.get_session_project(sid) == "项目 A"
    assert e.backend.get_current_session(sid).metadata["agent"] == "build"
    assert e.backend.get_current_session() is e.current
    assert e.backend._ui_session_id == e.current.session_id
    engine.callbacks["messages_updated"]([{"role":"user","content":"hello"},{"role":"assistant","content":"world"}])
    engine.callbacks["stream_finished"]("world")
    assert future.result(timeout=1)["response"] == "world"
    qtbot.waitUntil(lambda: not e.backend.session_removal_busy(sid))
    assert e.backend.bind_service().release_runtime(sid)
    restored = GatewaySessionManager(tmp_path)
    route = restored.get_session(e.route.session_id)
    assert route.metadata["chat_session_id"] == sid
    for part in tmp_path.glob("routes.sqlite3*"):
        index = part.read_bytes()
        assert b"private-" not in index and b"hello" not in index and b"world" not in index
    assert not (tmp_path / "sessions.json").exists()
    assert e.store.get_session(sid)["metadata"]["model"]["model_name"] == "b2"
    assert len(e.store.get_full_messages(sid)) == 2
    assert "2 条" in command("/status")
    assert "✅" in command(f"/session {old[:12]}")
    assert e.route.metadata["chat_session_id"] == old
    assert "✅" in command("/new")
    assert len(e.route.metadata["sessions"]) == 3


def test_scoped_delivery_queue_stop_and_answer(env):
    e = env
    api, _ = resolve(e.pool,e.manager,e.route,"hi")
    sid = api["info"]()["session_id"]
    assert api["info"]()["model_name"] == "a1"
    with pytest.raises(PermissionError):
        e.pool["session.background"]("other",sid)
    with pytest.raises(PermissionError):
        e.pool["session.background"](e.route.session_id,e.current.session_id)
    first, second = [], []
    api["send"]("one",first.append)
    api["send"]("two",second.append)
    engine = e.engines[sid]
    engine.callbacks["content_received"]("first")
    engine.callbacks["tool_call_started"]("tool", "read", {}, 1)
    engine.callbacks["question_asked"]("q1",[{"question":"choose"}],{})
    assert not api["answer"]("stale","wrong")
    assert api["answer"]("q1","yes")
    engine.provide_question_answer.assert_called_once_with("yes")
    assert not second
    engine.callbacks["stream_finished"]("done")
    assert first[-1]["response"]=="done"
    assert engine.send_message.call_count == 2
    engine.callbacks["content_received"]("second")
    assert second[-1]["text"] == "second"
    assert api["stop"]()
    assert second[-1]["type"] == "run_stopped"
    assert e.backend.bind_service().release_runtime(sid)


def test_questions_and_stop_are_isolated_by_chat(env):
    e=env
    other = e.manager.get_or_create_session(MessageEvent(user_id="you", platform="demo",chat_id="room2"))
    f1 = e.dispatch("one")
    f2 = e.dispatch("two",other)
    a = e.engines[e.route.metadata["chat_session_id"]]
    b = e.engines[other.metadata["chat_session_id"]]
    for engine in (a,b):
        engine.callbacks["question_asked"]("id",[{"question":"choose"}],{})
    assert e.dispatch("/status").done()
    assert e.dispatch("yes").done()
    a.provide_question_answer.assert_called_once()
    b.provide_question_answer.assert_not_called()
    assert "已停止" in e.dispatch("/stop",other).result(timeout=1)
    assert f2.done() and not f1.done()
    a.callbacks["error"]("offline")
    assert f1.done() and not e.svc._requests and not e.svc._pending_questions


def test_window_release_and_start_failure_complete_future(env):
    e = env
    f = e.dispatch("hello")
    sid=e.route.metadata["chat_session_id"]
    e.backend.bind_service().forget_session(sid)
    assert f.done()
    e.backend._session_engine_factory = lambda _: None
    assert e.dispatch("again").done()
    assert not e.svc._requests


def test_unstarted_and_cleared_sessions_survive_maintenance(env):
    import sqlite3
    from threading import Event

    e = env
    assert "✅" in e.dispatch("/model b b2").result()
    sid = e.route.metadata["chat_session_id"]
    for command in ("/status", "/clear"):
        assert not e.dispatch(command).result().startswith("❌")
        with sqlite3.connect(e.store._db_path) as db:
            e.store._clean_empty_sessions(db, Event())
            assert db.execute("SELECT 1 FROM sessions WHERE session_id=?", (sid,)).fetchone()
        saved = e.store.get_session(sid)
        assert saved and saved["metadata"]["model"]["model_name"] == "b2"
        assert saved["metadata"]["background_owner"] == ["system-im", e.route.session_id]


@pytest.mark.parametrize("streaming", [False, True])
async def test_platform_message_reaches_host_and_returns_once(env, streaming):
    import asyncio
    from unittest.mock import AsyncMock
    from drifox_zero.sdk import SendResult
    from im_services.core.message_handler import MessageHandler

    e = env
    adapter = SimpleNamespace(
        supports_streaming=lambda chat_id: streaming,
        start_stream=AsyncMock(return_value="card"),
        update_stream=AsyncMock(return_value=True),
        finish_stream=AsyncMock(return_value=SendResult(success=True)),
        send=AsyncMock(return_value=SendResult(success=True)),
    )
    e.svc._manager.get_adapter = lambda _: adapter
    handler = MessageHandler(e.manager, e.svc._process_message, e.svc._send_message)
    message = MessageEvent(text="hi", platform="demo", user_id="me", chat_id="room", message_id="001")
    task = asyncio.create_task(handler.handle(message))
    await asyncio.sleep(0)
    await handler.handle(message)
    engine = e.engines[e.route.metadata["chat_session_id"]]
    engine.send_message.assert_called_once()
    engine.callbacks["content_received"]("partial")
    engine.callbacks["stream_finished"]("final")
    await asyncio.wait_for(task, timeout=2)
    if streaming:
        adapter.update_stream.assert_awaited_once_with("card", "partial")
        adapter.finish_stream.assert_awaited_once_with("card", "final")
        adapter.send.assert_not_awaited()
    else:
        adapter.start_stream.assert_not_awaited()
        assert [c.args[1] for c in adapter.send.await_args_list] == ["🤔 正在思考，请稍候...", "final"]
    await handler.handle(MessageEvent(text="/status", platform="demo", user_id="me", chat_id="room"))
    assert "会话状态" in adapter.send.await_args.args[1]
    assert adapter.start_stream.await_count == int(streaming)


def test_real_ui_engine_applies_background_request_options(env, monkeypatch):
    from importlib import import_module

    from plugins.runtime_service.registries import agent_runtime_registry
    from plugins.session_backend.core.conversation.adapters.ui import UIConversationAdapter
    from plugins.session_backend.core.engines.ui.engine import UIEngine

    fox = import_module("plugins.fox-runtime.agent_runtimes.fox").FoxRuntime()
    monkeypatch.setattr(agent_runtime_registry, "_available", lambda: {fox.id: fox})

    e = env
    e.backend._session_engine_factory = None
    e.backend._tool_resources = SimpleNamespace(_builtin_tools=None)
    captured = []
    tools = [{"type":"function","function":{"name":n}} for n in ("read", "todowrite")]
    monkeypatch.setattr(UIEngine, "_model_tools_snapshot", lambda *_: tools)
    monkeypatch.setattr(UIConversationAdapter, "build_messages",
                        lambda self, session, *a, **kw: [{"role":"system","content":"base"}, *session.messages])
    def capture(engine, messages, config, schemas, *, runtime):
        assert callable(runtime.create_session)
        captured.append((engine, messages, config, schemas))
        return True
    monkeypatch.setattr(UIEngine, "_start_worker", capture)
    assert "✅" in e.dispatch("/model b b2").result()
    future = e.dispatch("hello")
    assert captured, future.result(timeout=1)
    engine, messages, config, schemas = captured[0]
    assert config["模型名称"] == "b2"
    assert engine._current_agent == "plan"
    assert "即时通讯" in messages[0]["content"]
    assert messages[-1]["content"] == "hello"
    assert schemas == tools[:1]
    assert not engine._interactive_permissions
    assert engine._check_tool_permission("todowrite", {}) == "deny"
    engine._emit("stream_finished", "ok")
    assert future.result(timeout=1)["response"] == "ok"


def test_detach_cancels_only_own_requests(env):
    e = env
    api, _ = resolve(e.pool, e.manager, e.route, "hi")
    sid = api["info"]()["session_id"]
    cancel = api["send"]("first", lambda event: None)
    other = []
    api["send"]("second", other.append)
    cancel()
    assert other[0]["type"] == "run_started"
    cancel()
    assert api["info"]()["running"]
    pending = e.dispatch("third")
    assert not pending.done()
    assert e.backend.bind_service().pending_count(sid) == 1
    e.svc._disconnect_requests()
    assert pending.done()
    assert api["info"]()["running"] and not api["info"]()["queued"]
    e.reg.release_plugin("system-im")
    assert not e.backend.bind_service().snapshot(sid)["running"]
    with pytest.raises(PermissionError):
        api["send"]("after unload", other.append)


def test_numbered_choices_and_stopped_reply(env):
    def command(text):
        return env.dispatch(text).result(timeout=1)

    assert "1." in command("/model")
    assert "2. `b2`" in command("/model 2")
    assert "✅" in command("/model 2 2")
    assert "b2" in command("/status")
    assert "❌" in command("/model 3 2")
    assert "❌" in command("/model 2 0")
    assert "build" in command("/agent 2")
    assert "❌" in command("/agent 0")
    original = env.route.metadata["chat_session_id"]
    command("/new")
    assert "#2" in command("/session")
    assert "❌" in command("/session #0")
    assert "✅" in command("/session #2")
    assert env.route.metadata["chat_session_id"] == original
    pending = env.dispatch("请回复")
    assert "已停止" in command("/stop")
    assert pending.result(timeout=1) == ""


def test_background_preparation_error_reaches_client_and_releases_slot(env, monkeypatch):
    from plugins.runtime_service.registries import agent_runtime_registry

    env.backend._session_engine_factory = None
    env.backend._tool_resources = SimpleNamespace(_builtin_tools=None, cleanup=lambda: None)
    monkeypatch.setattr(agent_runtime_registry, "_available", lambda: {})
    result = env.dispatch("hello").result(timeout=1)
    assert not result["ok"] and "未加载" in result["error"]
    sid = env.route.metadata["chat_session_id"]
    assert not env.backend.bind_service().snapshot(sid)["running"]


def test_browsing_commands_do_not_create_empty_history(env, monkeypatch):
    save = MagicMock(wraps=env.history.save_session)
    monkeypatch.setattr(env.history, "save_session", save)
    preview = env.pool["session.background"](env.route.session_id, defaults_only=True)
    assert preview == {"model_name": "a1", "config_id": "a"}
    for command in ("/help", "/session", "/status", "/model", "/model b", "/model 3 2", "/agent", "/agent 0",
                    "/project", "/stop", "/clear"):
        reply = env.dispatch(command).result(timeout=1)
        assert reply
        if command in ("/model", "/status"):
            assert "a1" in reply
    save.assert_not_called()
    assert not env.route.metadata
    assert "✅" in env.dispatch("/agent 2").result(timeout=1)
    assert "build" in env.dispatch("/status").result(timeout=1)
    assert len(env.route.metadata["sessions"]) == 1


def test_rejected_host_save_never_advances_route(env, monkeypatch):
    assert "✅" in env.dispatch("/new").result(timeout=1)
    before = dict(env.route.metadata)
    monkeypatch.setattr(env.history, "save_session", lambda *a, **k: False)
    assert env.dispatch("/new").result(timeout=1).startswith("❌")
    assert env.route.metadata == before
