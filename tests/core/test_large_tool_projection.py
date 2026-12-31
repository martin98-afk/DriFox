"""大工具输出裁剪、引用和会话预算的边界。"""

import json
from importlib import import_module
from types import SimpleNamespace

import pytest

from plugins.context_pipeline.core.context.view import ContextView


def test_equal_length_prompts_do_not_share_counts_on_reused_id(monkeypatch):
    builtin = import_module("plugins.system-context.budget_resolvers.builtin")
    monkeypatch.setattr(builtin, "id", lambda _: 1, raising=False)
    monkeypatch.setattr(builtin, "count_messages_tokens", lambda rows: rows[0]["content"].count("x"))
    resolver = builtin.BuiltInBudgetResolver()
    assert resolver._cached_system_tokens("xxx") == 3
    assert resolver._cached_system_tokens("xyy") == 1
    assert resolver._cached_system_tokens("xxx") == 3


def test_oversized_prompt_is_not_pinned_by_fast_lookup(monkeypatch):
    from weakref import ref

    class Prompt(str):
        pass

    builtin = import_module("plugins.system-context.budget_resolvers.builtin")
    monkeypatch.setattr(builtin, "count_messages_tokens", lambda _: 10)
    resolver = builtin.BuiltInBudgetResolver()
    prompt = Prompt("系统" * 100000)
    weak = ref(prompt)
    assert resolver._cached_system_tokens(prompt) == 10
    del prompt
    assert weak() is None


@pytest.mark.parametrize("prefix", ["{missing}", "{{literal}}", "foo {path} bar", "unmatched {"])
def test_json_prefix_is_literal_when_inserting_saved_path(prefix):
    shape = import_module("plugins.system-context.context_tiers.tool_shape")
    value = prefix + "内容" * 4500
    saved = []
    path = 'folder/{path}/"result".txt'
    result = shape.shape_json_with_save(
        json.dumps([value], ensure_ascii=False), lambda text: saved.append(text) or path
    )
    assert saved == [value[200:]]
    assert json.loads(result) == [value[:200] + f"…(共 {len(value)} 字符，其余内容：{path})"]


def test_only_new_tool_messages_are_written_to_disk(monkeypatch, tmp_path):
    module = import_module("plugins.system-context.context_tiers.tool_offload")
    monkeypatch.setattr(module, "cfg_int", lambda _, default: default)
    monkeypatch.setattr(module, "offload_skip_tools", frozenset)
    monkeypatch.setattr(module, "_tool_api", lambda _: {})
    tier = module.ToolOffloadTier()
    keep = [
        {"role": "user", "content": "U" * 50001},
        {"role": "tool", "content": "I" * 50001, "_context_ingested": True},
    ]
    view = ContextView(keep, stage="ingest", artifact_root=tmp_path)
    assert not tier.should_apply(view)
    raw = {"role": "tool", "content": "OK\n" * 20000, "tool_call_id": "new"}
    view = ContextView([*keep, raw], stage="ingest", artifact_root=tmp_path)
    assert tier.should_apply(view)
    result = tier.apply(view).messages
    assert result[:2] == keep and result[2] != raw
    (path,) = tmp_path.rglob("*.txt")
    assert str(path) in result[2]["content"] and path.read_text(encoding="utf-8") == raw["content"]


def test_unavailable_registry_is_checked_once_per_batch(monkeypatch):
    module = import_module("plugins.system-context.context_tiers.tool_offload")
    monkeypatch.setattr(module, "cfg_int", lambda _, default: default)
    monkeypatch.setattr(module, "offload_skip_tools", lambda: frozenset({"skip"}))
    calls = []
    monkeypatch.setattr(module, "_tool_api", lambda kind: calls.append(kind))
    rows = [{"role": "tool", "name": "search", "content": "ok"} for _ in range(100)]
    rows.append({"role": "tool", "name": "skip", "content": "x" * 51000})
    assert not module.ToolOffloadTier().should_apply(ContextView(rows, stage="ingest"))
    assert calls == ["read"]


def test_excerpt_preserves_original_if_save_returns_no_path(monkeypatch, tmp_path):
    module = import_module("plugins.system-context.context_tiers.tool_excerpt")
    monkeypatch.setattr(module, "cfg_int", lambda _, default: default)
    monkeypatch.setattr(module, "offload_skip_tools", frozenset)
    monkeypatch.setattr(module, "prune_skip_tools", frozenset)
    monkeypatch.setattr(module, "tool_registry_api", lambda *a, **k: None)
    persister = SimpleNamespace(persist_original=lambda *args: "")
    monkeypatch.setattr(module, "tool_result_persister", SimpleNamespace(ToolResultPersister=lambda *a, **k: persister))
    tier = module.ExcerptTier()
    messages = tier.preview_sample("ingest")["messages"]
    view = ContextView(messages, stage="ingest", artifact_root=tmp_path)
    assert tier.apply(view).messages == messages


def test_excerpt_keeps_line_numbers_and_order_after_dense_prefix():
    excerpt = import_module("plugins.system-context.context_tiers.tool_excerpt").excerpt
    text = "匹配文件: a\r\n" + "1:row\u2028" * 300 + "2:warning\v匹配文件: b\r3:error\n4:tail\n"
    assert excerpt(text, "grep", 5) == "1 │ 匹配文件: a\n2 │ 1:row\n302 │ 2:warning\n303 │ 匹配文件: b\n304 │ 3:error"
    assert excerpt("ERROR\n" * 16, "bash", 16) == ""
    assert excerpt("ERROR\n" * 17, "bash", 16).splitlines()[-1] == "16 │ ERROR"


@pytest.mark.parametrize("ending", ["\n", "\r", "\r\n", "\u2028"])
def test_excerpt_handles_chunk_boundaries_and_last_unterminated_line(ending):
    excerpt = import_module("plugins.system-context.context_tiers.tool_excerpt").excerpt
    text = ("x" * 2048 + ending) * 12 + "WARN then ERROR"
    assert excerpt(text, "bash", 1) == "13 │ WARN then ERROR"
    assert excerpt(text, "bash", 13) == ""


@pytest.mark.parametrize("tokens", [1, 2000, 12000])
def test_large_utf8_clip_keeps_byte_edges_and_block_budget(tokens):
    module = import_module("plugins.system-context.context_tiers.codex_tool_output")
    text = ("A汉é🦊\n" * 30000) + "尾"
    raw = text.encode("utf-8")
    head = raw[: 2 * tokens].decode("utf-8", "ignore")
    tail = raw[-2 * tokens :].decode("utf-8", "ignore")
    expected = f"{head}…{(len(raw) + 3) // 4 - tokens} tokens truncated…{tail}"
    assert module.truncate_middle(text, tokens) == expected
    blocks = [{"type": "text", "text": text}, {"type": "output_text", "text": "next"}]
    result = module._truncate_content(blocks, tokens, 0)
    assert result[0]["text"] == expected
    assert result[1]["text"] == "[omitted 1 text items ...]"
    assert blocks[0]["text"] is text
