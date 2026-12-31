"""长历史投影要保留边界，避免重复解析步骤与服务。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.context_pipeline import dependencies
from plugins.context_pipeline.contracts.context_policy import prefix_digest
from plugins.context_pipeline.core.context import session_reference, usage
from plugins.context_pipeline.registries.context_policy_registry import ContextPolicyRegistry, ordered_tiers


def test_reference_caps_single_parallel_batch_and_stops_before_tail(monkeypatch):
    hint = Mock(return_value="执行" * 25)
    monkeypatch.setattr(session_reference, "_tool_args_hint", hint)
    calls = [{"function": {"name": "batch"}}] * 5000
    messages = [{"role": "assistant", "tool_calls": calls}]
    excerpt = session_reference.condense_history_session({"messages": messages})
    assert excerpt.startswith("助手: [工具] batch（执行")
    assert excerpt.endswith("…（后续内容已省略）")
    assert len(excerpt) <= session_reference._MAX_SESSION_CHARS
    assert hint.call_count < 200


def test_reference_counts_prefixes_separators_and_omission_marker():
    messages = [{"role": "user", "content": "文" * 1599}] * 5
    excerpt = session_reference.condense_history_session({"messages": messages})
    assert len(excerpt) <= session_reference._MAX_SESSION_CHARS
    assert excerpt.endswith("…（后续内容已省略）")
    assert excerpt.count("用户: ") == 5


@pytest.mark.parametrize("tail", ["   ", "    狐", "🦊", ""])
def test_reference_skips_long_whitespace_without_losing_truncation_boundary(tail):
    padded = " \t" * 10000 + "文" * 1599 + " " + tail
    full = padded.strip()
    expected = full[:1600] + " …" if len(full) > 1600 else full
    for value in (padded, [padded], [{"text": padded}]):
        assert session_reference._content_to_text(value, 1600) == expected


def test_checkpoint_binds_normalizer_once_per_batch_and_refreshes_next_time(monkeypatch):
    class Source:
        reads = 0

        @property
        def normalize_tool_call(self):
            self.reads += 1
            return lambda call: {"function": {"name": "test", "arguments": "{}"}}

    source = Source()
    monkeypatch.setattr(dependencies, "message_content_api", source)
    plain = [{"role": "user", "content": "任务"}]
    history = plain + [{"role": "assistant", "tool_calls": [{}, {}]}] * 4
    prefix_digest(plain, 1)
    assert source.reads == 0
    first = prefix_digest(history, len(history))
    assert source.reads == 1
    assert prefix_digest(history, len(history)) == first
    assert source.reads == 2


def test_custom_tier_placement_merges_phases_without_reordering_pinned_steps():
    rows = (("a", 9, 1), ("b", 7, -1), ("c", 2, 0), ("d", 3, 0), ("e", 4, 1), ("f", 1, 0))
    tiers = [SimpleNamespace(id=key, order=order, pipeline_phase=phase) for key, order, phase in rows]
    ordered = ordered_tiers(tiers, ("missing", "d", "a", "b", "a"))
    assert [t.id for t in ordered] == ["d", "f", "c", "a", "b", "e"]


def test_usage_key_resolves_policy_and_session_runner_only_once(monkeypatch):
    registry = ContextPolicyRegistry()
    describe = Mock(wraps=registry.describe)
    monkeypatch.setattr(registry, "describe", describe)
    monkeypatch.setattr(ContextPolicyRegistry, "get_instance", lambda: registry)
    session = SimpleNamespace(session_id="test", messages=[])
    builder = SimpleNamespace(get_context_budget=lambda cfg: 100)
    engine = SimpleNamespace(_conversation_core=SimpleNamespace(context_builder=builder), _tools_snapshot_key=str)
    runner = Mock(return_value=SimpleNamespace(engine=engine))
    backend = SimpleNamespace(session_runner=runner)
    key = usage._unified_snapshot_key(session, {"model": "first"}, backend, ratio=1)
    describe.assert_called_once_with("ui")
    runner.assert_called_once_with("test")
    assert key != usage._unified_snapshot_key(session, {"model": "second"}, backend, ratio=1)


@pytest.mark.parametrize("snapshot", [lambda: {}, lambda: 1 / 0])
def test_bad_resolver_key_disables_cache_instead_of_failing_usage(monkeypatch, snapshot):
    class Resolver:
        id = "builtin"
        snapshot_key = staticmethod(snapshot)

        def resolve(self, llm_config, system_content=""):
            raise AssertionError("已传入预算，无需重新解析")

    registry = ContextPolicyRegistry()
    registry.register_budget_resolver(Resolver())
    monkeypatch.setattr(ContextPolicyRegistry, "get_instance", lambda: registry)
    session = SimpleNamespace(messages=[])
    first = usage._unified_snapshot_key(session, {}, budget_tokens=8192, ratio=1)
    second = usage._unified_snapshot_key(session, {}, budget_tokens=8192, ratio=1)
    assert second not in {first}


def test_ui_lookup_keeps_recent_snapshot_when_hooks_evict_a_cold_one(monkeypatch):
    cache = usage._unified_snap_store
    monkeypatch.setattr(usage, "_UNIFIED_STORE_MAX", 2)
    cache.clear()
    try:
        usage._store_snapshot(("ui",), {"used_tokens": 1})
        usage._store_snapshot(("cold",), {"used_tokens": 2})
        assert cache.get(("ui",)) == {"used_tokens": 1}
        usage._store_snapshot(("hook",), {"used_tokens": 3})
        assert list(cache) == [("ui",), ("hook",)]
    finally:
        cache.clear()


@pytest.mark.parametrize("messages", [[], [{"role": "user", "content": "hi"}]])
def test_detached_session_ignores_measurements_past_current_history(messages):
    from plugins.session_backend.core.conversation.chat_session import ChatSession

    session = ChatSession.from_dict(
        {
            "messages": messages,
            "last_api_prompt_tokens": 72000,
            "last_api_message_count": 200,
            "last_api_prompt_from_usage": True,
        }
    )
    backend = SimpleNamespace(get_context_usage_snapshot=lambda *args, **kwargs: {})
    snapshot = usage.session_usage(backend, session, {"model": "gpt-4o"})
    assert 0 <= snapshot["used_tokens"] < 100
    assert bool(snapshot["used_tokens"]) == bool(messages)
    assert snapshot["prompt_tokens"] == 0


@pytest.mark.parametrize("count", [1, 120, 121, 122, 123, 124, 16000])
def test_hint_collapses_whitespace_even_when_split_at_chunk_boundary(count):
    text = "  " * count + "cmd  " + "x" * 25 + "  " * count + "\n 🦊" * 500
    assert session_reference._clip_text(text, 60) == " ".join(text.split())[:60] + " …"


def test_noop_projection_only_measures_tokens_when_a_consumer_asks(monkeypatch):
    from importlib import import_module

    from plugins.context_pipeline.core.context import view
    from plugins.context_pipeline.core.context.pipeline import ContextPipeline

    counter = Mock(return_value=4)
    monkeypatch.setattr(view, "base_tokens", SimpleNamespace(per_message_tokens=counter))
    tier = import_module("plugins.system-context.context_tiers.codex_normalize").CodexNormalizeTier()
    messages = [{"role": "user", "content": "继续"}] * 100
    projected = ContextPipeline().run(view.ContextView(messages), [tier])
    assert projected.messages == messages and projected.stats == []
    counter.assert_not_called()
    assert projected.used_tokens == 400
    assert counter.call_count == len(messages)


def test_oversized_transform_invalidates_only_its_previous_cached_value():
    from plugins.context_pipeline.core.context.text_memo import TextTransformMemo

    memo = TextTransformMemo(max_entries=2, max_bytes=1024)
    source, other = "需要重新投影", "其他文本"
    memo.put(source, "旧投影")
    memo.put(other, other)
    large = "长结果" * 1000
    assert memo.put(source, large) is large
    assert memo.get(source) is None
    assert memo.get(other) is other


@pytest.mark.parametrize("entries", [0, -1])
def test_zero_or_negative_transform_capacity_disables_storage(entries):
    from plugins.context_pipeline.core.context.text_memo import TextTransformMemo

    memo = TextTransformMemo(max_entries=entries, max_bytes=1024)
    assert memo.put("原文", "结果") == "结果"
    assert len(memo) == 0
