"""工具日志省略边界和 JSON 省略段编号必须保持稳定。"""

import json
from importlib import import_module

import pytest


@pytest.mark.parametrize("line_end", ["\n", "\r\n"])
def test_only_complete_diagnostics_inside_window(line_end):
    mod = import_module("plugins.system-context.context_tiers.codex_tool_output")
    rows = ["ERROR first", "plain", "   [app] 12:34:56  Error 失败", "异常 3", "fatal end"]
    text = line_end.join(rows)
    start = text.index("   [app]")
    end = text.index("异常 3") + len("异常 3")
    assert mod._diagnostics(text, 500, start, end) == "\n3 │ [app] 12:34:56  Error 失败\n4 │ 异常 3\n"
    assert mod._diagnostics(text, 500, start + 1, end - 1) == ""
    assert mod._diagnostics(text, 500, 0, len(rows[0])) == "\n1 │ ERROR first\n"
    assert mod._diagnostics(text, 3, 0, len(text)) == ""


@pytest.mark.parametrize("sample", ["ASCII <&>", "汉字 🦊 foo", "π\n警告\n", "a\t\nb"])
def test_utf8_edges_and_block_budget(sample):
    mod = import_module("plugins.system-context.context_tiers.codex_tool_output")
    text = sample * 80
    data = text.encode("utf-8")
    media = {"type": "image_ref", "id": 1}
    blocks = [{"type": "text", "text": text}, media, {"type": "input_text", "text": "next"}]
    for tokens in (1, 2, 9, 64):
        half = tokens * 2
        head = data[:half].decode("utf-8", "ignore")
        tail = data[-half:].decode("utf-8", "ignore")
        expected = f"{head}…{(len(data) + 3) // 4 - tokens} tokens truncated…{tail}"
        assert mod.truncate_middle(text, tokens, diagnostic_percent=0) == expected
        parts = mod._truncate_content(blocks, tokens, 0)
        assert parts[0]["text"] == expected and parts[1] is media
        assert parts[2]["text"] == "[omitted 1 text items ...]"
        assert blocks[0]["text"] == text


def test_omissions_follow_original_depth_first_order():
    mod = import_module("plugins.system-context.context_tiers.tool_shape")
    long = [c * 8500 for c in "甲乙丙丁"]
    data = {"first": [long[0], {"nested": long[1]}, 1, long[2]], "last": long[3]}
    saved = []

    def save(text):
        saved.append(text)
        return f"file-{len(saved)}"

    output = mod.shape_json_with_save(json.dumps(data, ensure_ascii=False), save)
    assert saved == [value[200:] for value in long]
    shaped = json.loads(output)
    fields = [shaped["first"][0], shaped["first"][1]["nested"], shaped["first"][3], shaped["last"]]
    assert fields == [value[:200] + f"…(共 8500 字符，其余内容：file-{i})" for i, value in enumerate(long, 1)]


def test_persisted_bytes_and_multibyte_preview(tmp_path):
    from pathlib import Path

    from plugins.tool_runtime.execution.tool_result_persister import PREVIEW_BYTES, ToolResultPersister

    store = ToolResultPersister("history", app_data_root=tmp_path)
    msg = {"tool_call_id": "read-1", "name": "read"}
    text = " " * (PREVIEW_BYTES - 1) + "🦊工作日志\n" * 10000
    path = store.persist_original(msg, text)
    assert Path(path).read_bytes() == text.encode()
    assert store.persist_original(msg, text) == path
    rendered = store._render_persisted_block(len(text), path, text)
    preview = text.encode()[:PREVIEW_BYTES].decode(errors="replace")
    assert preview.endswith("�") and preview in rendered and path in rendered
    structured = '\u3000\t{"ok":true}\n'
    assert "JSON Object with 1 keys" in store._render_json_preview(structured)
    assert json.loads(store._try_format_content(structured)) == {"ok": True}
