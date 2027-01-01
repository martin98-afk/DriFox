"""真实 UIEngine 发送路径的预处理、取消与 Qt 延迟信号回归。"""

import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5.QtCore import QObject, Qt, pyqtSignal

from plugins.session_backend.core.engines.ui import engine as engine_module
from plugins.session_backend.core.engines.ui.engine import UIEngine


class _Signals(QObject):
    entered = pyqtSignal()
    content = pyqtSignal(str)
    activity = pyqtSignal(dict)
    finished = pyqtSignal(str)
    messages = pyqtSignal(list)
    error = pyqtSignal(str)


@pytest.fixture
def engine(monkeypatch):
    session = Mock(session_id="first", metadata={})
    manager = Mock()
    manager.get_current_session.return_value = session
    result = UIEngine(manager, lambda: {"model": "test"}, backend=Mock(tool_resources=None))
    result._backend.hook_manager.trigger_event.return_value = []
    result._backend._build_worktree_context_dict.return_value = {}
    monkeypatch.setattr(result._adapter, "build_messages", lambda session, *a, **kw: [session.session_id])
    monkeypatch.setattr(result, "get_session_tools_schema", lambda sid, llm_config=None: [])
    monkeypatch.setattr(result.conversation_executor, "execute", Mock(return_value=True))
    return result


@pytest.mark.parametrize("action", ["cancel", "timeout"])
def test_presend_interrupt_then_send_in_new_session(engine, monkeypatch, qtbot, action):
    entered = _Signals()
    release = threading.Event()
    old_session = engine.get_current_session()
    workers = []
    observed = []
    errors = []
    engine.set_callback("error", errors.append)

    def while_preparing():
        workers.extend(engine._presend_workers)
        observed.extend([engine.is_streaming, engine.send_message("reentrant")])
        if action == "cancel":
            engine.cancel_streaming()

    entered.entered.connect(while_preparing, Qt.QueuedConnection)

    def hook(event, **kwargs):
        if event == "UserPromptSubmit" and kwargs["current_message"] == "old":
            entered.entered.emit()
            release.wait(5)
            return [SimpleNamespace(success=True, output="late", status_message="")]
        return []

    assert engine_module._PRESEND_TIMEOUT_MS == 30_000
    monkeypatch.setattr(engine_module, "_PRESEND_TIMEOUT_MS", 250 if action == "timeout" else 3000)
    engine._backend.hook_manager.trigger_event.side_effect = hook
    try:
        assert not engine.send_message("old")
        assert observed == [True, False]
        assert bool(errors) == (action == "timeout")
        assert not engine.is_streaming
        engine.conversation_executor.execute.assert_not_called()

        # 被取消的 hook 此刻仍未返回；新会话应该能够完成正常预处理并启动。
        session = Mock(session_id="second", metadata={})
        engine.session_manager.get_current_session.return_value = session
        assert engine.send_message("new")
        session.add_user_message.assert_called_once_with(content="new")
        assert engine.conversation_executor.execute.call_args.kwargs["messages"] == ["second"]
    finally:
        release.set()
        for worker in workers:
            assert worker._done.wait(5)
        # _done 早于 finished 通知，必须等原引擎收到清理回调。
        qtbot.waitUntil(lambda: not engine._presend_workers, timeout=5000)
    old_session.add_user_message.assert_not_called()
    assert not old_session.method_calls


def test_queued_old_worker_callbacks_do_not_reach_new_reply(engine, monkeypatch, qapp):
    events = []
    for name in ("content_received", "messages_updated", "stream_finished", "error", "context_activity"):
        engine.set_callback(name, lambda data, key=name: events.append((key, data)))
    assert engine.send_message("old")
    callbacks = engine.conversation_executor.execute.call_args.kwargs["callbacks"]
    signals = _Signals()
    for signal, key, payload in (
        (signals.content, "content_received", "old"),
        (signals.activity, "context_activity", {"kind": "running"}),
        (signals.messages, "messages_updated", [{"role": "assistant"}]),
        (signals.error, "error", "old error"),
        (signals.finished, "finished", "old done"),
    ):
        signal.connect(callbacks[key], Qt.QueuedConnection)
        signal.emit(payload)
    engine.cancel_streaming()
    assert engine._start_worker([], {"model": "test"}, [])
    engine.conversation_executor._is_streaming = True
    current = engine.conversation_executor.execute.call_args.kwargs["callbacks"]
    qapp.processEvents()
    assert engine.is_streaming
    assert not events
    current["content_received"]("new")
    current["messages_updated"]([])
    current["finished"]("done")
    assert events == [("content_received", "new"), ("messages_updated", []), ("stream_finished", "done")]
    assert not engine.is_streaming


def test_error_hook_keeps_originating_session_and_user_text(engine, monkeypatch):
    from tests.runtime_probe import model_probe,drive
    messages=[{"role":"user","content":"original"}]
    model=model_probe(messages,messages,{},session_id="first",tool_resources=SimpleNamespace(_backend=engine._backend))
    model._owner._hook_context_usage=lambda *_:(0,0)
    model._owner._should_run_hook=lambda *_:True
    def failure(*args,**kwargs):
        engine.session_manager.get_current_session.return_value=Mock(session_id="later")
        raise RuntimeError("network error")
    model._make_api_call=failure
    drive(model)
    (event,)=[c for c in engine._backend.hook_manager.trigger_event.call_args_list if c.args[0]=="PostAssistantMessage"]
    assert "network error" in event.kwargs["context"]["error"]
    assert event.kwargs["context"]["session_id"] == "first"
    assert event.kwargs["current_message"] == "original"


def test_context_activity_only_reaches_original_session(engine):
    events = []
    engine.set_callback("context_activity", events.append)
    assert engine._start_worker([], {"model": "test"}, [])
    deliver = engine.conversation_executor.execute.call_args.kwargs["callbacks"]["context_activity"]
    deliver({"kind": "running"})
    engine._session_manager.get_current_session.return_value = Mock(session_id="second")
    deliver({"kind": "model"})
    assert events == [{"kind": "running"}]


def test_late_usage_cannot_overwrite_new_session_ring(engine):
    events = []
    engine.set_callback("context_updated", lambda *args: events.append(args))
    assert engine._start_worker([], {"model": "test"}, [])
    callbacks = engine.conversation_executor.execute.call_args.kwargs["callbacks"]
    callbacks["context_updated"](400, 1000, True)
    engine._session_manager.get_current_session.return_value = Mock(session_id="second")
    callbacks["context_updated"](950, 1000, True)
    assert events == [(400, 1000, True)]


def test_cancelled_worker_cannot_replace_new_checkpoint(engine, monkeypatch):
    from plugins.session_backend.core.conversation.execution import SessionExecution

    executor = engine.conversation_executor
    session = engine.get_current_session()
    worker = Mock()
    monkeypatch.setattr("plugins.runtime_bridge.connection.RuntimeConnection", lambda **kwargs: worker)
    assert SessionExecution.execute(executor, [], {"model": "test"}, [])
    deliver = worker.context_checkpoint.connect.call_args.args[0]
    deliver({"active": True})
    executor.cancel_worker()
    deliver({"active": False})
    session.install_context_checkpoint.assert_called_once_with({"active": True})


def test_ui_engine_forwards_context_checkpoint_callback(engine):
    events = []
    engine.set_callback("context_checkpoint", lambda checkpoint: events.append(checkpoint))
    assert engine._start_worker([], {"model": "test"}, [])

    callbacks = engine.conversation_executor.execute.call_args.kwargs["callbacks"]
    checkpoint = {"active": True, "state": {"note": "session compacted"}}
    callbacks["context_checkpoint"](checkpoint)

    assert events == [checkpoint]


def test_user_added_precedes_network_request(engine, qapp):
    order = []
    engine.set_callback("user_added", lambda session: order.append(("user", session.session_id)))
    engine.conversation_executor.execute.side_effect = lambda **kwargs: order.append(("network", "first")) or True
    assert engine.send_message("持久化问题")
    assert order == [("user", "first"), ("network", "first")]


def test_first_output_logged_once_per_visible_channel(engine, monkeypatch, qapp):
    log = Mock()
    monkeypatch.setattr(engine_module, "logger", log)
    assert engine.send_message("计时")
    callbacks = engine.conversation_executor.execute.call_args.kwargs["callbacks"]
    callbacks["content_received"](" ")
    callbacks["reasoning_content_received"]("思考")
    callbacks["content_received"]("首")
    callbacks["content_received"]("字")
    marks = [c.args for c in log.info.call_args_list if c.args[0].startswith("[FirstOutput]")]
    assert [m[2] for m in marks] == ["reasoning_content_received", "content_received"]
    assert all(m[1] == "first" and 0 <= m[3] <= m[4] for m in marks)
