"""上下文工具结果层的触发条件与窗口预算回归。"""

import json
from importlib import import_module
from types import SimpleNamespace

from plugins.conversation_engine.core.context.view import ContextView


def test_json_shape_only_offloads_long_string_values(tmp_path, monkeypatch):
    shape = import_module("plugins.system-context.context_tiers.tool_shape")
    tier = shape.ToolResultShapeTier()
    monkeypatch.setattr(tier, "_limit", lambda: 8000)

    many_short_values = json.dumps({f"key{i}": "v" * 200 for i in range(500)})
    short_view = ContextView(
        [{"role": "tool", "name": "search", "tool_call_id": "short", "content": many_short_values}],
        stage="ingest",
        session_id="short-json",
        artifact_root=tmp_path,
    )
    assert not tier.should_apply(short_view)
    assert tier.apply(short_view).messages == short_view.messages

    long_value = "x" * 9000
    raw = json.dumps({"items": [{"id": 1, "payload": long_value}, {"id": 2, "payload": "short"}]})
    view = ContextView(
        [{"role": "tool", "name": "search", "tool_call_id": "long", "content": raw}],
        stage="ingest",
        session_id="long-json",
        artifact_root=tmp_path,
    )
    assert tier.should_apply(view)
    result = tier.apply(view).messages[0]["content"]
    shaped = json.loads(result)
    assert len(shaped["items"]) == 2
    assert shaped["items"][1] == {"id": 2, "payload": "short"}
    saved_path = next(tmp_path.rglob("*.txt"))
    assert saved_path.read_text(encoding="utf-8") == long_value[200:]
    assert str(saved_path) in shaped["items"][0]["payload"]


def test_large_json_with_short_values_skips_json_decode(monkeypatch):
    shape = import_module("plugins.system-context.context_tiers.tool_shape")
    text = json.dumps({f"key{i}": "v" * 200 for i in range(500)})
    monkeypatch.setattr(shape.json, "loads", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError()))

    assert shape._load_json(text, 8000) is None


def test_shape_memo_bypasses_non_default_threshold():
    shape = import_module("plugins.system-context.context_tiers.tool_shape")
    text = json.dumps({"payload": "x" * 6000})
    assert shape.shape_json_text(text, string_limit=5000) != text
    assert shape.shape_json_text(text, string_limit=7000) == text


def test_json_string_threshold_is_strictly_greater_than_8000():
    shape = import_module("plugins.system-context.context_tiers.tool_shape")
    at_limit = shape._load_json(json.dumps({"payload": "x" * 8000}), 8000)
    above_limit = shape._load_json(json.dumps({"payload": "x" * 8001}), 8000)
    assert at_limit is None
    assert above_limit is not None and above_limit[1]


def test_json_shape_handles_long_strings_beyond_six_nested_levels():
    shape = import_module("plugins.system-context.context_tiers.tool_shape")
    value = "x" * 9000
    for _ in range(12):
        value = {"nested": value}
    raw = json.dumps(value)

    result = shape.shape_json_with_save(raw, lambda _payload: "saved-output.txt")

    assert result is not None
    shaped = json.loads(result)
    for _ in range(12):
        shaped = shaped["nested"]
    assert "saved-output.txt" in shaped


def test_codex_tool_budget_scales_with_window_and_keeps_configured_cap():
    tier = import_module("plugins.system-context.context_tiers.codex_tool_output").CodexToolOutputTier
    small = SimpleNamespace(hard_limit=8192, llm_config={})
    medium = SimpleNamespace(hard_limit=32768, llm_config={})
    large = SimpleNamespace(hard_limit=128000, llm_config={})

    assert tier._budget_tokens(small, 10_000) == 512
    assert tier._budget_tokens(medium, 10_000) < tier._budget_tokens(large, 10_000)
    assert tier._budget_tokens(large, 10_000) == 10_000
    assert tier._budget_tokens(large, 1_000) == 1_000


def test_codex_tool_output_uses_dynamic_limit(monkeypatch):
    module = import_module("plugins.system-context.context_tiers.codex_tool_output")
    monkeypatch.setattr(module, "caps_for", lambda *args, **kwargs: lambda: {"codex_tool_tokens": 10_000})
    monkeypatch.setattr(module, "tool_registry_api", lambda *args, **kwargs: None)
    monkeypatch.setattr(module, "_make_persister", lambda view: None)
    view = ContextView(
        [{"role": "tool", "name": "search", "tool_call_id": "large", "content": "x" * 10_000}],
        stage="ingest",
        hard_limit=8192,
        llm_config={"context_limit": 8192},
    )

    outcome = module.CodexToolOutputTier().apply(view)

    assert outcome.applied
    assert len(outcome.messages[0]["content"]) < 10_000
    assert "tokens truncated" in outcome.messages[0]["content"]
