"""预览、实际落盘文件与多模态内容必须一致。"""

from importlib import import_module
from pathlib import Path

import pytest

from plugins.context_pipeline.core.context.view import ContextView
from plugins.tool_backend.execution.tool_result_persister import ToolResultPersister


@pytest.fixture
def store(tmp_path):
    return ToolResultPersister("integrity", app_data_root=tmp_path)


def test_same_call_different_output_in_batch(store):
    contents = ["same\n" * 12000 + tail for tail in ("first", "other")]
    rows, stats = store.process([{"tool_call_id": "id", "content": text} for text in contents])
    assert len(set(stats.file_paths)) == 2
    for row, text, path in zip(rows, contents, stats.file_paths, strict=True):
        assert path in row["content"]
        assert Path(path).read_text(encoding="utf-8") == text


def test_frozen_budget_applies_only_to_same_content_and_restores_missing_file(store):
    row = {"tool_call_id": "id", "content": "text\n" * 2000}
    original, stats = store.process([row.copy()], total_threshold=5000)
    path = Path(stats.file_paths[0])
    path.unlink()
    replay, _ = store.process([row.copy()])
    assert original == replay
    assert path.read_text(encoding="utf-8") == row["content"]
    short = {**row, "content": "ok"}
    assert store.process([short.copy()])[0] == [short]


def test_short_retry_with_reused_id_is_not_replaced(store):
    store.process([{"tool_call_id": "id", "content": "long\n" * 12000}])
    rows, stats = store.process([{"tool_call_id": "id", "content": "done"}])
    assert rows[0]["content"] == "done" and stats.persisted_count == 0


def test_mixed_batch_preserves_image_and_text_blocks(tmp_path, monkeypatch):
    module = import_module("plugins.system-context.context_tiers.tool_offload")
    monkeypatch.setattr(module, "cfg_int", lambda _, default: default)
    monkeypatch.setattr(module, "offload_skip_tools", frozenset)
    monkeypatch.setattr(module, "_tool_api", lambda _: {})
    tier = module.ToolOffloadTier()
    blocks = [{"type": "text", "text": "caption"}, {"type": "image_url", "image_url": {"url": "data:..."}}]
    mixed = {"role": "tool", "content": blocks, "tool_call_id": "media"}
    large = {"role": "tool", "content": "log\n" * 15000, "tool_call_id": "large"}
    view = ContextView([mixed, large], stage="ingest", artifact_root=tmp_path)
    assert tier.should_apply(view)
    items = tier.apply(view).messages
    assert items[0] == mixed and items[0]["content"] is blocks
    assert items[1]["content"].startswith("<persisted-output>")
    assert large["content"] == "log\n" * 15000


@pytest.mark.parametrize("prefix", ["logging <persisted-output>", "<persisted-output> example"])
def test_text_mentioning_preview_tag_is_still_limited(prefix, tmp_path, monkeypatch):
    module = import_module("plugins.system-context.context_tiers.codex_tool_output")
    monkeypatch.setattr(module, "caps_for", lambda *args, **kwargs: None)
    monkeypatch.setattr(module, "tool_registry_api", lambda *args, **kwargs: None)
    monkeypatch.setattr(module, "prune_skip_tools", frozenset)
    text = prefix + "\n" + "more\n" * 12000
    view = ContextView([{"role": "tool", "content": text}], stage="ingest", artifact_root=tmp_path, hard_limit=8192)
    outcome = module.CodexToolOutputTier().apply(view)
    assert outcome.applied
    (path,) = tmp_path.rglob("*.txt")
    assert str(path) in outcome.messages[0]["content"] and path.read_text(encoding="utf-8") == text


def test_incomplete_tag_is_not_a_persisted_block(store):
    text = "<persisted-output>\n" + "line\n" * 12000
    rows, stats = store.process([{"content": text}])
    assert stats.persisted_count == 1
    assert Path(stats.file_paths[0]).read_text(encoding="utf-8") == text
    assert store.process(rows, single_threshold=100)[1].persisted_count == 0


def test_unicode_log_with_lone_surrogate_can_be_clipped():
    module = import_module("plugins.system-context.context_tiers.codex_tool_output")
    text = "begin\ud800" + "中文\n" * 10000 + "error \udcff end"
    clipped = module.truncate_middle(text, 100)
    assert clipped.startswith("begin?") and clipped.endswith("error ? end")
    assert "tokens truncated" in clipped


@pytest.mark.parametrize("fields", ['"id":1234567890123456789012345', '"n":0.1234567890123456789', '"n":1,"n":2'])
def test_json_persistence_does_not_change_fields(store, fields):
    text = "{" + fields + ',"payload":"' + "x" * 60000 + '"}'
    rows, stats = store.process([{"content": text}])
    saved = Path(stats.file_paths[0]).read_text(encoding="utf-8")
    assert fields in "".join(saved.split())
    assert "1.2345678901234568e+24" not in rows[0]["content"]
    assert "0.12345678901234568" not in rows[0]["content"]


@pytest.mark.parametrize("fields", ['"n":0.1234567890123456789', '"n":1,"n":2', '"n":1e500'])
def test_json_shape_keeps_original_if_values_would_change(fields):
    shape = import_module("plugins.system-context.context_tiers.tool_shape")
    text = "{" + fields + ',"payload":"' + "x" * 9000 + '"}'
    assert shape.shape_json_text(text) == text
    assert shape.shape_json_with_save(text, lambda _: pytest.fail("不应写入")) is None
