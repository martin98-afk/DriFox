"""失败日志和合计预算落盘后，模型看到的预览必须比原文短且指向正确文件。"""

from pathlib import Path

import pytest

from plugins.tool_backend.execution.tool_result_persister import ToolResultPersister


@pytest.fixture
def store(tmp_path):
    return ToolResultPersister("budget", app_data_root=tmp_path)


@pytest.mark.parametrize("detail", ["", "\r\nTraceback (most recent call last)\n"])
def test_failed_tool_with_long_header_keeps_bounded_excerpt_and_file(store, detail):
    text = "错误信息 " + "长日志" * 50_000 + detail + "x" * 2_500 + "具体原因"
    result = {"content": text, "success": False, "tool_call_id": "failed"}
    rows, stats = store.process([result])
    preview = rows[0]["content"]
    assert "错误信息" in preview and "具体原因" in preview
    assert len(preview) < 3_000
    if detail:
        assert "Traceback" in preview
    assert stats.saved_chars == len(text) - len(preview)
    path = Path(stats.file_paths[0])
    assert str(path) in preview
    assert path.read_bytes() == store._try_format_content(text).encode()


def test_total_budget_counts_each_result_once_and_keeps_largest_first(store):
    rows = [{"content": ch * n, "tool_call_id": ch} for ch, n in zip("abc", (3000, 9000, 5000))]
    rows, stats = store.process(rows, total_threshold=12_000)
    assert rows[0]["content"] == "a" * 3000 and rows[2]["content"] == "c" * 5000
    assert stats.file_paths[0] in rows[1]["content"]
    assert stats.persisted_count == 1 and stats.kept_count == 2
    assert stats.total_chars_before == 17_000
    assert stats.total_chars_after == sum(len(row["content"]) for row in rows)
    assert stats.saved_chars == stats.total_chars_before - stats.total_chars_after


@pytest.mark.parametrize(
    "id_fields",
    [{}, {"tool_call_id": ""}, {"tool_call_id": None}, {"tool_call_id": ["x"]}, {"tool_call_id": {"id": 2}}],
)
def test_anonymous_result_cannot_reuse_another_results_file(store, id_fields):
    _, first = store.process([{**id_fields, "content": "a" * 9_000}], total_threshold=5_000)
    assert first.persisted_count == 1
    rows, later = store.process([{**id_fields, "content": "b" * 60_000}])
    assert later.file_paths[0] != first.file_paths[0]
    assert later.file_paths[0] in rows[0]["content"]
    assert Path(later.file_paths[0]).read_bytes().replace(b"\n", b"") == b"b" * 60_000


def test_total_budget_never_expands_short_results(store):
    text = "a" * 1_500
    rows, stats = store.process([{"content": text}], total_threshold=1_000)
    assert rows == [{"content": text}]
    assert stats.persisted_count == stats.saved_chars == 0
    assert stats.kept_count == 1
    assert not list(store._root_dir.iterdir())


def test_total_budget_handles_duplicate_ids_and_shrinks_structured_results(store):
    rows = [{"content": '{"result":"' + ch * 1_500 + '"}', "tool_call_id": "dup"} for ch in "xy"]
    rows, stats = store.process(rows, total_threshold=1000)
    assert len(set(stats.file_paths)) == 2
    for ch, row, name in zip("xy", rows, stats.file_paths, strict=True):
        assert name in row["content"] and "structured" in row["content"]
        assert ch * 1_500 in Path(name).read_text(encoding="utf-8")
