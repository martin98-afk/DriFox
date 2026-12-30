import asyncio

import pytest

from fox_runtime import (
    AuditLevel,
    AgentCoordinator,
    AgentDefinition,
    AgentEngine,
    AssistantResponse,
    EventType,
    DelegationRequest,
    InMemoryTranscriptStore,
    PermissionDecision,
    RunStatus,
    ToolCall,
    ToolRegistry,
    ToolSpec,
)
from fox_runtime.context_audit import TokenSequence, build_ledger
from fox_runtime.hooks import HookEventName, HookRegistry, HookResult
from fox_runtime.approval import ApprovalBroker, ApprovalRequest
from fox_runtime.capabilities import CapabilityLease, LeasePermission
from fox_runtime.context import ContextPipeline, ContextStage
from fox_runtime.evidence import EvidenceGraph
from fox_runtime.models import Message
from fox_runtime.ports import ToolSpec


class FakeModel:
    def __init__(self):
        self.requests = []

    async def complete(self, request, *, cancel_event):
        self.requests.append(request)
        if len(self.requests) == 1:
            return AssistantResponse(tool_calls=[ToolCall("c1", "add", {"a": 2, "b": 3})])
        return AssistantResponse(content="done")


@pytest.mark.asyncio
async def test_runtime_runs_tool_loop_and_persists_transcript():
    model = FakeModel()
    tools = ToolRegistry([ToolSpec("add", "add numbers", execute=lambda args, **_: args["a"] + args["b"])])
    store = InMemoryTranscriptStore()
    engine = AgentEngine(model=model, tools=tools, store=store)
    session = await engine.create_session("s1")
    events = []
    result = await engine.run(session, user="calculate", on_event=events.append)
    assert result.status is RunStatus.COMPLETED
    assert result.text == "done"
    assert result.audits[0]["level"] == AuditLevel.ESTIMATED.value
    assert result.audits[0]["request_tokens"] > result.audits[0]["output_tokens"]
    assert any(route["transformation"] == "tool-schema" for route in result.audits[0]["request_routes"])
    assert [message.role for message in result.messages] == ["user", "assistant", "tool", "assistant"]
    assert any(event.type is EventType.TOOL_COMPLETED for event in events)
    restored = await engine.create_session("s1")
    assert [message.role for message in restored.messages] == ["user", "assistant", "tool", "assistant"]
    assert session.events_since(0)[0].type is EventType.RUN_STARTED
    assert session.events_since(session.events[1].sequence)[0].sequence == session.events[2].sequence


@pytest.mark.asyncio
async def test_context_port_runs_send_and_ingest_stages():
    stages = []

    class Context:
        def project(self, messages, *, stage, metadata):
            stages.append(stage)
            return messages

    engine = AgentEngine(
        model=FakeModel(), tools=ToolRegistry([ToolSpec("add", "add", execute=lambda args, **_: 5)]), context=Context()
    )
    session = await engine.create_session("context")
    await engine.run(session, user="calculate")
    assert "send" in stages
    assert "ingest" in stages


class Deny:
    def decide(self, tool_name, arguments, *, metadata):
        return PermissionDecision.DENY


class Ask:
    def decide(self, tool_name, arguments, *, metadata):
        return PermissionDecision.ASK


class OneShotModel:
    async def complete(self, request, *, cancel_event):
        return AssistantResponse(tool_calls=[ToolCall("c1", "danger", {})])


@pytest.mark.asyncio
async def test_permission_denial_returns_tool_error_and_respects_step_limit():
    engine = AgentEngine(
        model=OneShotModel(),
        tools=ToolRegistry([ToolSpec("danger", "danger", execute=lambda **_: "bad")]),
        permissions=Deny(),
        max_steps=1,
    )
    session = await engine.create_session("s2")
    result = await engine.run(session, user="run")
    assert result.status is RunStatus.MAX_STEPS
    assert session.messages[-1].metadata["is_error"] is True


@pytest.mark.asyncio
async def test_approval_request_resumes_same_run():
    broker = ApprovalBroker()

    class Model:
        calls = 0

        async def complete(self, request, *, cancel_event):
            self.calls += 1
            if self.calls == 1:
                return AssistantResponse(tool_calls=[ToolCall("c1", "write", {})])
            return AssistantResponse(content="approved")

    engine = AgentEngine(
        model=Model(),
        tools=ToolRegistry([ToolSpec("write", "write", execute=lambda args, **_: "ok")]),
        permissions=Ask(),
        approvals=broker,
    )
    session = await engine.create_session("approval")
    task = asyncio.create_task(engine.run(session, user="write"))
    while not broker.pending():
        await asyncio.sleep(0)
    assert broker.resolve(broker.pending()[0].request_id, PermissionDecision.ALLOW)
    result = await task
    assert result.status is RunStatus.COMPLETED
    assert result.text == "approved"


@pytest.mark.asyncio
async def test_cancel_before_model_response():
    gate = asyncio.Event()

    class BlockingModel:
        async def complete(self, request, *, cancel_event):
            await gate.wait()
            return AssistantResponse(content="late")

    engine = AgentEngine(model=BlockingModel())
    session = await engine.create_session("s3")
    task = asyncio.create_task(engine.run(session, user="stop"))
    await asyncio.sleep(0)
    session.cancel()
    gate.set()
    result = await task
    assert result.status is RunStatus.CANCELLED


@pytest.mark.asyncio
async def test_model_failure_is_structured():
    class BrokenModel:
        async def complete(self, request, *, cancel_event):
            raise RuntimeError("provider offline")

    engine = AgentEngine(model=BrokenModel())
    session = await engine.create_session("s4")
    result = await engine.run(session, user="hello")
    assert result.status is RunStatus.FAILED
    assert result.error == "provider offline"


@pytest.mark.asyncio
async def test_parallel_tool_specs_run_as_one_batch():
    class ParallelModel:
        def __init__(self):
            self.calls = 0

        async def complete(self, request, *, cancel_event):
            self.calls += 1
            if self.calls == 1:
                return AssistantResponse(tool_calls=[ToolCall("a", "one", {}), ToolCall("b", "two", {})])
            return AssistantResponse(content="parallel")

    started = 0
    both_started = asyncio.Event()

    async def parallel_tool(args, **kwargs):
        nonlocal started
        started += 1
        if started == 2:
            both_started.set()
        await asyncio.wait_for(both_started.wait(), timeout=0.5)
        return "ok"

    tools = ToolRegistry(
        [
            ToolSpec("one", "one", execute=parallel_tool, execution_mode="parallel"),
            ToolSpec("two", "two", execute=parallel_tool, execution_mode="parallel"),
        ]
    )
    engine = AgentEngine(model=ParallelModel(), tools=tools)
    session = await engine.create_session("parallel")
    result = await engine.run(session, user="run")
    assert result.status is RunStatus.COMPLETED
    assert started == 2


def test_token_ledger_covers_every_output_token_and_marks_legacy_transform():
    class Characters:
        identity = "test-char"

        def tokenize(self, text, *, model=""):
            return TokenSequence(tuple(text), exact=True)

    before = [Message("user", "abc"), Message("assistant", "old")]
    after = [Message("user", "abc"), Message("assistant", "new")]
    ledger = build_ledger(before, after, session_id="s", stage="send", policy_id="tier", tokenizer=Characters())
    ledger.validate()
    assert ledger.output_tokens == 6
    assert ledger.routed_output_tokens == 6
    assert ledger.level is AuditLevel.DERIVED
    assert any(route.transformation == "identity" for route in ledger.routes)
    assert any(route.transformation == "legacy-transform" for route in ledger.routes)


@pytest.mark.asyncio
async def test_host_tokenizer_can_upgrade_audit_to_exact():
    class Characters:
        identity = "test-char"

        def tokenize(self, text, *, model=""):
            return TokenSequence(tuple(text), exact=True)

    class TextModel:
        async def complete(self, request, *, cancel_event):
            return AssistantResponse(content="ok")

    engine = AgentEngine(model=TextModel(), tokenizer=Characters())
    session = await engine.create_session("exact")
    result = await engine.run(session, user="abc")
    assert result.audits[0]["level"] == AuditLevel.EXACT.value
    assert result.audits[0]["tokenizer"] == "test-char"


@pytest.mark.asyncio
async def test_hooks_can_patch_and_block_without_breaking_optional_extensions():
    hooks = HookRegistry()
    calls = []

    async def patch_model(context):
        calls.append(context.event)
        return HookResult(patch={"metadata": {"hooked": True}})

    def broken_hook(context):
        raise RuntimeError("optional hook failed")

    hooks.register(HookEventName.BEFORE_MODEL, patch_model, source="patcher")
    hooks.register(HookEventName.BEFORE_TOOL, lambda context: HookResult.block("policy blocked"), source="policy")
    hooks.register(HookEventName.AFTER_TOOL, broken_hook, source="optional")

    class Model:
        def __init__(self):
            self.calls = 0

        async def complete(self, request, *, cancel_event):
            assert request.metadata["hooked"] is True
            self.calls += 1
            if self.calls == 1:
                return AssistantResponse(tool_calls=[ToolCall("blocked", "x", {})])
            return AssistantResponse(content="ok")

    engine = AgentEngine(
        model=Model(), hooks=hooks, tools=ToolRegistry([ToolSpec("x", "x", execute=lambda args, **_: "bad")])
    )
    session = await engine.create_session("hooked")
    result = await engine.run(session, user="hello")
    assert result.status is RunStatus.COMPLETED
    assert HookEventName.BEFORE_MODEL in calls


@pytest.mark.asyncio
async def test_coordinator_delegates_to_isolated_child_sessions():
    class Model:
        async def complete(self, request, *, cancel_event):
            return AssistantResponse(content=request.messages[-1].content)

    coordinator = AgentCoordinator(
        [AgentDefinition("worker", model=Model())],
        max_concurrency=2,
    )
    results = await coordinator.delegate_many(
        [
            DelegationRequest("worker", "one", parent_session_id="root"),
            DelegationRequest("worker", "two", parent_session_id="root"),
        ]
    )
    assert [item.result.text for item in results] == ["one", "two"]
    assert results[0].session_id != results[1].session_id


def test_capability_lease_scopes_agent_and_run():
    lease = CapabilityLease.issue(agent_id="a", run_id="r", tools={"read"}, ttl=60)
    assert lease.allows("read", agent_id="a", run_id="r")
    assert not lease.allows("write", agent_id="a", run_id="r")
    assert not lease.allows("read", agent_id="b", run_id="r")


def test_evidence_graph_rejects_unknown_edges():
    graph = EvidenceGraph()
    source = graph.add("tool", {"ok": True}, run_id="r")
    target = graph.add("answer", "done", run_id="r")
    graph.link(source, target, relation="supports", run_id="r")
    assert graph.export()["edges"][0]["relation"] == "supports"
    with pytest.raises(KeyError):
        graph.link(source.node_id, "missing", relation="supports", run_id="r")


@pytest.mark.asyncio
async def test_approval_broker_pauses_and_resumes():
    broker = ApprovalBroker()
    request = None

    async def wait_for_request():
        nonlocal request
        result = await broker.request(ApprovalRequest("q", "write", {}, {}))
        return result

    task = asyncio.create_task(wait_for_request())
    await asyncio.sleep(0)
    request = broker.pending()[0]
    assert request.request_id == "q"
    assert broker.resolve("q", PermissionDecision.ALLOW)
    assert await task is PermissionDecision.ALLOW


@pytest.mark.asyncio
async def test_context_pipeline_returns_projection_ledger():
    pipeline = ContextPipeline([ContextStage("trim", lambda messages, **_: messages[:-1], order=1)])
    projection = await pipeline.project(
        [Message("user", "one"), Message("assistant", "two")], stage="send", metadata={"session_id": "s"}
    )
    assert len(projection.messages) == 1
    assert projection.ledger is not None
    assert any(route.transformation == "dropped" for route in projection.ledger.routes)


def test_approval_broker_has_one_winner_across_threads():
    from concurrent.futures import ThreadPoolExecutor

    broker = ApprovalBroker()
    req = ApprovalRequest("approval", "read", {}, {})
    future = broker.begin(req)
    with pytest.raises(ValueError):
        broker.begin(req)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda value: broker.resolve(req.request_id, value), ("allow", "deny")))
    assert sum(results) == 1
    assert future.result().decision.value == ("allow" if results[0] else "deny")
    assert not broker.pending()
    assert not broker.resolve("approval", "allow")


@pytest.mark.asyncio
async def test_cancelled_async_request_does_not_consume_next_decision():
    broker = ApprovalBroker()
    req = ApprovalRequest("approval", "read", {}, {})
    task = asyncio.create_task(broker.request(req))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not broker.pending()
    future = broker.begin(req)
    assert broker.cancel("approval")
    assert future.cancelled() and not broker.pending()


@pytest.mark.asyncio
async def test_default_sync_tools_overlap_and_explicit_sequential_tool_waits():
    from threading import Barrier, Event

    gate = Barrier(2, timeout=3)
    finished = Event()
    order = []

    class Model:
        async def complete(self, request, *, cancel_event):
            if len(request.messages) > 1:
                return AssistantResponse(content="done")
            return AssistantResponse(
                tool_calls=[
                    ToolCall("first", "sync", {}),
                    ToolCall("missing", "unknown", {}),
                    ToolCall("second", "sync", {}),
                    ToolCall("third", "exclusive", {}),
                ]
            )

    def sync(args, *, metadata, cancel_event):
        gate.wait()
        if metadata["call_id"] == "first":
            assert finished.wait(2)
        order.append(metadata["call_id"])
        finished.set()
        return metadata["call_id"]

    def exclusive(*args, **kwargs):
        order.append("third")
        return "final"

    engine = AgentEngine(
        model=Model(),
        tools=ToolRegistry(
            [
                ToolSpec("sync", "", execute=sync),
                ToolSpec("exclusive", "", execute=exclusive, execution_mode="sequential"),
            ]
        ),
    )
    session = await engine.create_session("mixed")
    result = await engine.run(session, user="test")
    assert result.ok
    assert order == ["second", "first", "third"]
    rows = [m for m in session.messages if m.role == "tool"]
    assert [m.tool_call_id for m in rows] == ["first", "missing", "second", "third"]
    assert rows[1].metadata["is_error"]
    assert [rows[i].content for i in (0, 2, 3)] == ["first", "second", "final"]
