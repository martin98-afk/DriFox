"""审批在发出通知前就应可回复，回合退出前必须撤回尚未处理的请求。"""

import asyncio

import pytest

from fox_runtime import (
    AgentEngine,
    AgentSession,
    ApprovalBroker,
    AssistantResponse,
    EngineEvent,
    EventType,
    PermissionDecision,
    RunStatus,
    ToolCall,
    ToolRegistry,
    ToolSpec,
)


class _Ask:
    def decide(self, *args, **kwargs):
        return PermissionDecision.ASK


class _Model:
    async def complete(self, request, *, cancel_event):
        if request.messages[-1].role == "tool":
            return AssistantResponse("done")
        return AssistantResponse(tool_calls=[ToolCall("c1", "example")])


def _engine(broker, calls, *, max_steps=2):
    return AgentEngine(
        model=_Model(),
        tools=ToolRegistry([ToolSpec("example", "", execute=lambda args, **kw: calls.append(args))]),
        permissions=_Ask(),
        approvals=broker,
        max_steps=max_steps,
    )


@pytest.mark.asyncio
async def test_immediate_approval_from_request_event_is_not_lost():
    broker, calls, received = ApprovalBroker(), [], []
    engine = _engine(broker, calls)
    session = await engine.create_session("s")

    def reply(event):
        if event.type is EventType.PERMISSION_REQUESTED:
            received.append(broker.resolve(event.data["request_id"], "allow"))

    result = await engine.run(session, user="start", on_event=reply, timeout=0.5)
    assert received == [True]
    assert result.ok and calls == [{}]
    assert not broker.pending()


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["timeout", "task", "session"])
async def test_pending_approval_is_released_before_run_returns(stop):
    registered = asyncio.Event()

    class Broker(ApprovalBroker):
        def begin(self, request):
            future = super().begin(request)
            registered.set()
            return future

    broker, calls = Broker(), []
    engine = _engine(broker, calls, max_steps=1)
    session = await engine.create_session("s")
    task = asyncio.create_task(engine.run(session, user="start", timeout=0.1 if stop == "timeout" else None))
    await asyncio.wait_for(registered.wait(), timeout=2)
    if stop == "task":
        task.cancel()
    elif stop == "session":
        session.cancel()
    result = await asyncio.wait_for(task, timeout=2)
    assert result.status is (RunStatus.TIMED_OUT if stop == "timeout" else RunStatus.CANCELLED)
    assert not calls and not session.busy
    assert not broker.pending()
    assert not broker.resolve(f"{result.run_id}:c1", "allow")


def test_reconnecting_event_cursor_respects_gaps_and_returns_a_copy():
    session = AgentSession("replay")
    session.events = [EngineEvent(EventType.MODEL_STARTED, "replay", "r", i) for i in (5, 9, 10, 22)]
    for cursor in (-1, 0, 5, 8, 10, 22, 23):
        batch = session.events_since(cursor)
        assert [event.sequence for event in batch] == [i for i in (5, 9, 10, 22) if i > cursor]
        batch.clear()
        assert len(session.events) == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("event_type", [EventType.RUN_STARTED, EventType.PERMISSION_REQUESTED])
async def test_observer_failure_releases_run_and_waiters(event_type):
    broker, calls = ApprovalBroker(), []
    engine = _engine(broker, calls)
    session = await engine.create_session("s")

    def fail(event):
        if event.type is event_type:
            raise RuntimeError("observer failed")

    result = await engine.run(session, user="start", on_event=fail)
    assert result.status is RunStatus.FAILED and result.error == "observer failed"
    assert session.events[-1].type is EventType.RUN_FAILED
    assert not calls and not broker.pending() and not session.busy
    assert session._cancel_event is None


@pytest.mark.asyncio
async def test_model_timeout_preserves_provider_reason_without_engine_deadline():
    class Model:
        async def complete(self, request, *, cancel_event):
            raise TimeoutError("provider timed out")

    engine = AgentEngine(model=Model())
    session = await engine.create_session("s")
    result = await engine.run(session, user="start")
    assert result.status is RunStatus.TIMED_OUT
    assert result.error == "provider timed out"
    assert session.events[-1].data["error"] == result.error


@pytest.mark.asyncio
@pytest.mark.parametrize("interrupt", ["cancel", "unload", "started"])
async def test_interruption_after_approval_never_reports_spurious_execution(interrupt):
    broker, calls = ApprovalBroker(), []
    engine = _engine(broker, calls)
    session = await engine.create_session("s")

    def reply(event):
        if event.type is EventType.PERMISSION_REQUESTED:
            assert broker.resolve(event.data["request_id"], "allow")
        elif event.type is (EventType.TOOL_STARTED if interrupt == "started" else EventType.PERMISSION_RESOLVED):
            if interrupt == "cancel":
                session.cancel()
            else:
                spec = engine.tools.get("example")
                assert spec is not None
                spec.execute = None

    result = await engine.run(session, user="start", on_event=reply, timeout=1)
    assert result.status is (RunStatus.CANCELLED if interrupt == "cancel" else RunStatus.COMPLETED)
    assert not calls and not broker.pending()
    assert any(event.type is EventType.TOOL_STARTED for event in session.events) == (interrupt == "started")
    completed = [event for event in session.events if event.type is EventType.TOOL_COMPLETED]
    assert len(completed) == 1 and completed[0].data["is_error"]
    assert completed[0].data["call_id"] == "c1"
