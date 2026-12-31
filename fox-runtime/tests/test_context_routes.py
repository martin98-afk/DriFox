"""上下文审计应保留原始匹配和来源，估算数量无需产生占位 token。"""

from unittest.mock import patch

import pytest

from fox_runtime import (
    AgentEngine,
    AssistantResponse,
    AuditLevel,
    ContextProjection,
    HeuristicTokenizer,
    Message,
    ToolRegistry,
    ToolSpec,
)
from fox_runtime.context_audit import TokenSequence, build_ledger


def _ledger(before, after, tokenizer=None):
    return build_ledger(
        before, after, session_id="s", stage="send", policy_id="compact", model="m", tokenizer=tokenizer
    )


def test_inserted_messages_do_not_steal_later_exact_matches():
    before = [Message("user", "a"), Message("user", "a"), Message("assistant", "b")]
    after = [Message("system", "new"), *(Message.from_dict(row.to_dict()) for row in before)]
    ledger = _ledger(before, after)
    assert [route.transformation for route in ledger.routes] == ["generated", "identity", "identity", "identity"]
    assert [route.sources[0].segment_id for route in ledger.routes] == [
        "generated:compact",
        "before:0",
        "before:1",
        "before:2",
    ]


def test_repeated_messages_stay_distinct_with_changes_drops_and_reordering():
    before = [Message("user", text) for text in ("same", "old", "newer", "same", "gone")]
    after = [Message("user", text) for text in ("same", "edit", "same", "newer")]
    ledger = _ledger(before, after)
    assert [route.transformation for route in ledger.routes] == [
        "identity",
        "legacy-transform",
        "identity",
        "identity",
        "dropped",
    ]
    assert [route.sources[0].segment_id for route in ledger.routes] == [
        "before:0",
        "before:1",
        "before:3",
        "before:2",
        "before:4",
    ]
    raw = ledger.to_dict()
    raw["routes"][0]["destinations"][0]["end"] = 99
    assert raw["request_routes"][0]["sources"][0]["end"] == 1
    assert ledger.routes[0].destinations[0].end == 1


def test_custom_tokenizer_and_empty_messages_keep_exactness():
    class CountCharacters(HeuristicTokenizer):
        identity = "count-characters"

        def tokenize(self, text, *, model=""):
            assert model == "m"
            return TokenSequence(tuple(text))

    rows = [Message("user", "多语言..."), Message("assistant", "")]
    ledger = _ledger(rows, list(rows), CountCharacters())
    assert ledger.input_tokens == ledger.output_tokens == len(rows[0].content)
    assert ledger.level is AuditLevel.EXACT
    empty = _ledger(rows[1:], rows[1:])
    assert empty.input_tokens == empty.output_tokens == 0
    assert empty.level is AuditLevel.EXACT


@pytest.mark.asyncio
async def test_default_model_and_tools_can_be_audited_without_placeholder_ids():
    class Model:
        async def complete(self, request, *, cancel_event):
            return AssistantResponse("done")

    text = "消息" * 100_001
    explicit = HeuristicTokenizer().tokenize("12345")
    assert explicit.ids == ("estimate:0", "estimate:1")
    tools = ToolRegistry([ToolSpec("large", text, execute=lambda *_: None)])
    engine = AgentEngine(model=Model(), tools=tools)
    session = await engine.create_session("s")
    with patch("fox_runtime.context_audit.TokenSequence", side_effect=AssertionError("allocated token ids")):
        result = await engine.run(session, user=text)
    assert result.ok, result.error
    audit = result.audits[0]
    assert audit["input_tokens"] == audit["output_tokens"] == (len(text) + 3) // 4
    assert audit["request_tokens"] > audit["output_tokens"]
    assert audit["level"] == AuditLevel.ESTIMATED.value


@pytest.mark.asyncio
async def test_reused_context_does_not_accumulate_tool_schema_routes():
    rows = [Message("user", "cached")]
    projection = ContextProjection(rows, _ledger(rows, rows))

    class CachedContext:
        def project(self, messages, *, stage, metadata):
            return projection

    class Model:
        async def complete(self, request, *, cancel_event):
            return AssistantResponse("done")

    engine = AgentEngine(model=Model(), context=CachedContext())
    first = await engine.run(await engine.create_session("a"), user="start")
    second = await engine.run(await engine.create_session("b"), user="start")
    assert first.ok and second.ok
    assert first.audits == second.audits
    assert len(first.audits[0]["request_routes"]) == 2
    assert len(projection.to_dict()["request_routes"]) == 1
