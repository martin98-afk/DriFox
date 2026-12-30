"""运行时选择与真实主工作线程行为。仅替换网络请求，审批、收尾和消息组装走宿主。"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from benchmarks.harness.reference_driver import ReferenceLoop
from fox_runtime import AgentEngine, EventType, RunStatus
from plugins.conversation_engine.contracts.agent_runtime import AgentStep, AgentTurn
from plugins.conversation_engine.core.workers.chat_worker import OpenAIChatWorker
from plugins.conversation_engine.registries import agent_runtime_registry as runtimes
from plugins.extension_host.loaders.runtime_component_loader import RuntimeComponentLoader
from plugins.foundation.utils.config import Settings
from tools.eol_guard import write_text_keep_eol


@pytest.fixture
def drivers():
    assert "fox-runtime" in {row["value"] for row in runtimes.runtime_options()}
    return runtimes.AgentRuntimeRegistry.get_instance().drivers()


def test_session_overrides_global_and_missing_runtime_keeps_history(drivers, monkeypatch):
    cfg = Settings.get_instance()
    monkeypatch.setattr(cfg.llm_agent_runtime, "value", "fox-runtime")
    a = SimpleNamespace(metadata={})
    b = SimpleNamespace(metadata={"agent_runtime": "builtin"})
    assert runtimes.resolve_runtime(a) is drivers["fox-runtime"]
    assert runtimes.resolve_runtime(b) is drivers["fox-runtime"]
    a.metadata["agent_runtime"] = "missing"
    assert runtimes.resolve_runtime(a) is drivers["fox-runtime"]
    assert a.metadata["agent_runtime"] == "missing"
    with pytest.raises(ValueError):
        runtimes.AgentRuntimeRegistry().register(SimpleNamespace(id="builtin"))


def test_runtime_refresh_rollback_and_unload(tmp_path, plugin_enabled):
    restore = plugin_enabled("probe-runtime")
    registry = runtimes.AgentRuntimeRegistry()
    loader = RuntimeComponentLoader("agent_runtimes", registry)
    entry = tmp_path / "probe-runtime" / "agent_runtimes" / "driver.py"
    entry.parent.mkdir(parents=True)
    source = (
        "class Driver:\n    id='probe'\n    label='first'\n    def run(self, turn): pass\n"
        "def register(registry): registry.register(Driver())\n"
    )
    try:
        write_text_keep_eol(entry, source)
        assert loader.scan_roots([tmp_path]) == {"probe-runtime"}
        pinned = registry.drivers()["probe"]
        write_text_keep_eol(entry, source.replace("first", "second"))
        assert loader.reload_plugin("probe-runtime")
        assert pinned.label == "first" and registry.drivers()["probe"].label == "second"
        write_text_keep_eol(entry, source.replace("id='probe'", "id='builtin'"))
        assert not loader.reload_plugin("probe-runtime")
        assert registry.drivers()["probe"].label == "second"
        loader.unload_plugin("probe-runtime")
        assert registry.drivers() == {}
    finally:
        restore()


def test_one_tool_batch_cannot_be_replayed():
    batch = Mock(return_value=True)
    turn = AgentTurn("probe", lambda: AgentStep("tools"), batch, lambda: False, lambda: False)
    with pytest.raises(RuntimeError):
        turn.execute_tools()
    turn.infer()
    with pytest.raises(RuntimeError):
        turn.infer()
    assert turn.execute_tools()
    with pytest.raises(RuntimeError):
        turn.execute_tools()
    batch.assert_called_once()
    turn.close()
    with pytest.raises(RuntimeError):
        turn.infer()


def test_fox_native_loop_and_nested_event_loop(drivers, monkeypatch):
    engine_run = AgentEngine.run
    trace = []

    async def watch(engine, session, **kwargs):
        result = await engine_run(engine, session, **kwargs)
        trace.append((result.status, result.steps, [event.type for event in session.events]))
        return result

    monkeypatch.setattr(AgentEngine, "run", watch)
    actions = iter([AgentStep("retry"), AgentStep("tools", (("a", "probe"),)), AgentStep("answer")])

    def tools():
        return asyncio.run(asyncio.sleep(0, result=True))

    turn = AgentTurn("probe", actions.__next__, tools, lambda: False, lambda: False)
    drivers["fox-runtime"].run(turn)
    status, steps, events = trace[0]
    assert turn.done and len(trace) == 1 and status == RunStatus.COMPLETED and steps == 3
    assert events.count(EventType.MODEL_STARTED) == 3
    assert events.count(EventType.TOOL_COMPLETED) == 1
    assert events[-1] == EventType.RUN_COMPLETED


def _worker(driver):
    messages = [{"role": "user", "content": "hello"}]
    worker = OpenAIChatWorker(
        messages,
        messages,
        {"模型名称": "local-test"},
        session_id="runtime-check",
        agent_runtime=driver,
        tool_executor=SimpleNamespace(_backend=None, _get_required_args=lambda name: []),
        permission_check_callback=lambda *_: "ask",
    )
    worker._trigger_worker_hook = lambda *a, **kw: None
    worker._sandbox_verdict = Mock(return_value="allow")
    worker._execute_tool = Mock(
        return_value=(SimpleNamespace(content="tool result", success=True), "tool result", True)
    )
    return worker


def _replay(driver, case):
    worker = _worker(driver)
    if case == "limit":
        worker._check_loop_round_limit = lambda: True
    events = []
    histories = []
    requests = []
    worker.error_occurred.connect(lambda msg: events.append(("error", msg)))
    worker.finished_with_content.connect(lambda msg: events.append(("finish", msg)))
    worker.finished_with_messages.connect(lambda messages: histories.append(list(messages)))
    worker.content_received.connect(lambda text: events.append(("text", text)))
    worker.reasoning_content_received.connect(lambda text: events.append(("reasoning", text)))
    worker.output_phase_finished.connect(lambda phase: events.append(("phase", phase)))

    def permission(call_id, name, args):
        events.append(("approval", call_id))
        if case == "reject":
            worker.deny_permission(call_id, "declined")
        elif case == "stop_approval":
            worker.cancel()
        else:
            worker.approve_permission(call_id)

    def question(*args):
        events.append(("question", args[0]))
        worker.provide_answer("yes")

    def hook(event, messages, session, **kwargs):
        if event == "Stop" and len(requests) == 1:
            messages.append({"role": "user", "content": "continue"})

    if case == "stop_hook":
        worker._trigger_worker_hook = Mock(side_effect=hook)
    worker.permission_approval_requested.connect(permission)
    worker.question_asked.connect(question)

    def reply(messages, use_cache):
        requests.append([m.get("role") for m in messages])
        if len(requests) == 1:
            if case in ("approve", "reject", "stop_approval", "question", "interject"):
                name = "question" if case == "question" else "read"
                args = {"question": "ok?"} if name == "question" else {"path": "example.txt"}
                worker._current_tool_calls["call"] = {
                    "type": "function",
                    "id": "call",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
                if case == "interject":
                    worker._has_pending_interject = lambda: True
                return True, False
            if case == "pending":
                return True, True
        worker._emit_with_callback("reasoning_content_received", worker.reasoning_content_received, "reasoning")
        for piece in ("答", "案"):
            worker._response_chunks.append(piece)
            worker._response_content_blocks.append({"type": "text", "text": piece})
            worker._emit_with_callback("content_received", worker.content_received, piece)
        if case == "cancel":
            worker.cancel()
        elif case == "failure":
            raise ValueError("provider failed")
        return False, False

    worker._make_api_call = Mock(side_effect=reply)
    worker.run()
    history = [(m["role"], m.get("content"), m.get("tool_call_id")) for m in histories[-1]] if histories else []
    assert isinstance(worker._execute_tool, Mock)
    return events, history, requests, worker._execute_tool.call_count


@pytest.mark.timeout(12)
@pytest.mark.parametrize(
    "case",
    [
        "text",
        "pending",
        "approve",
        "reject",
        "question",
        "stop_hook",
        "interject",
        "cancel",
        "stop_approval",
        "failure",
    ],
)
def test_same_worker_semantics(drivers, case):
    native = _replay(ReferenceLoop(), case)
    fox = _replay(drivers["fox-runtime"], case)
    assert native == fox
    events, history, requests, calls = fox
    assert calls == int(case == "approve")
    if case == "failure":
        assert events[-1][0] == "error" and "provider failed" in events[-1][1]
    elif case in ("cancel", "stop_approval"):
        assert len(requests) == 1 and not any(e[0] == "error" for e in events)
    else:
        assert len(requests) == (1 if case == "text" else 2)
        assert events[-1] == ("finish", "答案答案" if case == "stop_hook" else "答案")
        assert ("text", "答") in events and ("reasoning", "reasoning") in events
        if case in ("reject", "approve", "question", "interject"):
            pairs = [row for row in history if row[0] == "tool"]
            assert len(pairs) == 1 and pairs[0][2] == "call"
            assert (("approval", "call") in events) == (case in ("approve", "reject", "question"))
            if case == "question":
                assert ("question", "call") in events and pairs[0][1] == "yes"


def test_late_runtime_error_does_not_repeat_terminal_signal(drivers):
    class FaultyRuntime:
        id = "test-late-error"

        def run(self, turn):
            ReferenceLoop().run(turn)
            raise RuntimeError("after completion")

    assert _replay(FaultyRuntime(), "approve") == _replay(ReferenceLoop(), "approve")


def test_budget_exhaustion_preserves_host_error_and_no_model_call(drivers):
    native = _replay(ReferenceLoop(), "limit")
    fox = _replay(drivers["fox-runtime"], "limit")
    assert fox == native
    events, _, requests, calls = fox
    assert not requests and not calls and len(events) == 1
    assert events[0][0] == "error" and "budget_exhausted" in events[0][1]


def test_driver_failure_after_tool_cannot_replay_or_fall_back():
    class FailingRuntime:
        id = "test-after-tool"

        def run(self, turn):
            assert turn.infer().kind == "tools"
            assert turn.execute_tools()
            raise RuntimeError("driver failed")

    events, history, requests, calls = _replay(FailingRuntime(), "approve")
    assert len(requests) == calls == 1
    assert sum(row[0] == "tool" for row in history) == 1
    assert events[-1][0] == "error" and "driver failed" in events[-1][1]
    assert not any(e[0] == "finish" for e in events)


def test_driver_cancellation_has_one_fox_terminal_event(drivers, monkeypatch):
    done = False
    events = []
    actual = AgentEngine.run

    async def watch(engine, session, **kwargs):
        result = await actual(engine, session, **kwargs)
        events.extend(e.type for e in session.events)
        return result

    def stop():
        nonlocal done
        done = True

    monkeypatch.setattr(AgentEngine, "run", watch)
    turn = AgentTurn("probe", stop, lambda: False, lambda: False, lambda: done)
    drivers["fox-runtime"].run(turn)
    assert events.count(EventType.RUN_CANCELLED) == 1
    assert not ({EventType.RUN_FAILED, EventType.RUN_COMPLETED} & set(events))


def test_default_and_plugin_absence_preserve_user_choice(drivers, monkeypatch):
    setting = Settings.get_instance().llm_agent_runtime
    assert setting.defaultValue == "fox-runtime"
    monkeypatch.setattr(setting, "value", "")
    session = SimpleNamespace(metadata={})
    assert runtimes.resolve_runtime(session) is drivers["fox-runtime"]
    monkeypatch.setattr(setting, "value", "builtin")
    assert runtimes.resolve_runtime(session) is drivers["fox-runtime"]
    assert runtimes.resolve_runtime(session, override="fox-runtime") is drivers["fox-runtime"]
    monkeypatch.setattr(setting, "value", "fox-runtime")
    assert "builtin" not in drivers
    monkeypatch.setattr(runtimes, "_available", lambda: {})
    with pytest.raises(RuntimeError, match="Fox Runtime"):
        runtimes.resolve_runtime(session)
    assert setting.value == "fox-runtime" and session.metadata == {}


@pytest.mark.parametrize(
    "global_id,override,expected",
    [
        ("fox-runtime", "", "fox-runtime"),
        ("fox-runtime", "builtin", "fox-runtime"),
        ("builtin", "", "fox-runtime"),
        ("builtin", "fox-runtime", "fox-runtime"),
    ],
)
def test_isolated_plugin_session_respects_policy(drivers, monkeypatch, global_id, override, expected):
    from plugins.conversation_engine.core.conversation.engine_session import EngineSessionImpl

    monkeypatch.setattr(Settings.get_instance().llm_agent_runtime, "value", global_id)
    session = EngineSessionImpl(
        "example", lambda: {"模型名称": "local-test"}, permission_strategy="auto_deny", agent_runtime=override
    )
    seen = []

    def reply(worker, messages, use_cache):
        seen.append(
            (
                worker.agent_runtime.id,
                worker.runtime_temporary,
                worker.runtime_isolated,
                worker._hook_policy_id,
                worker.permission_check_callback("write", {}),
            )
        )
        worker._response_chunks.append("完成")
        worker._response_content_blocks.append({"type": "text", "text": "完成"})
        return False, False

    monkeypatch.setattr(OpenAIChatWorker, "_make_api_call", reply)
    monkeypatch.setattr(OpenAIChatWorker, "start", lambda worker: worker.run())
    try:
        result = session.turn(user="开始", timeout=2)
        assert result.ok and result.text == "完成"
        assert seen == [(expected, True, True, "none", "deny")]
    finally:
        session.cleanup()


def test_missing_default_reports_error_without_inference(monkeypatch):
    from plugins.conversation_engine.core.conversation.engine_session import EngineSessionImpl

    monkeypatch.setattr(runtimes, "_available", lambda: {})
    monkeypatch.setattr(OpenAIChatWorker, "start", lambda worker: worker.run())
    infer = Mock()
    monkeypatch.setattr(OpenAIChatWorker, "_make_api_call", infer)
    session = EngineSessionImpl("example", lambda: {"模型名称": "local-test"}, permission_strategy="auto_deny")
    try:
        result = session.turn(user="开始", timeout=2)
        assert result.error and "Fox Runtime" in result.error
        infer.assert_not_called()
    finally:
        session.cleanup()


def test_selection_and_unloaded_plugin_share_resolution(monkeypatch):
    from plugins.qt_frontend.dependencies import agent_runtimes as service

    drivers = {"fox-runtime": SimpleNamespace(label="Fox Runtime", id="fox-runtime")}
    monkeypatch.setattr(runtimes, "_available", lambda: drivers)
    session = SimpleNamespace(session_id="a", metadata={"agent_runtime": "builtin"})
    assert service.selection("builtin", session.metadata)["value"] == "fox-runtime"
    assert not service.set_session_choice(session, "b", "")
    with pytest.raises(ValueError):
        service.set_session_choice(session, "a", "removed")
    drivers["third"] = SimpleNamespace(label="Third", id="third")
    assert service.set_session_choice(session, "a", "third")
    assert runtimes.resolve_runtime(session) is drivers.pop("third")
    assert "Fox Runtime" in service.selection("builtin", session.metadata)["labels"]["third"]
    assert session.metadata["agent_runtime"] == "third"
    assert service.set_session_choice(session, "a", "")
    assert not session.metadata
