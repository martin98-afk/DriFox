"""工具折叠头和参数表的长度单位都是字符，清理顺序与可展开结果保持不变。"""

from html import escape

import orjson
import pytest

from plugins.qt_frontend.widgets import render_helpers as render


@pytest.mark.parametrize("value", [["🦊" * 300], {"报告": "中文🙂" * 400}, [{"nested": "a" * 5000}], {"a": 1}])
def test_json_preview_matches_full_decode(value):
    full = orjson.dumps(value).decode("utf-8")
    for limit in (0, 1, 79, 80, 81, len(full) - 1, len(full)):
        expected = full[:limit] + "..." if len(full) > limit else full
        assert render._truncate_value(value, limit) == expected
    assert render._format_args_preview({"items": value}) == "items=" + full[:74] + ("..." if len(full) > 74 else "")
    table_preview = full[:200] + ("..." if len(full) > 200 else "")
    assert f'<span class="args-value">{escape(table_preview)}</span>' in render._format_unified_table({"items": value})


@pytest.mark.parametrize(
    "text",
    [
        " A\r\nB\rC\n\x00D " * 90,
        "   " * 300 + "正文",
        "x" * 200 + " " * 400,
        "x" * 199 + "\r\n" + "🦊" * 300,
        "<think><pre>" + "x" * 500 + "</pre>后文",
        "```py\nprint('X')\n```" * 80,
        "🦊" * 400 + "<code>omit</code>",
    ],
)
def test_table_argument_matches_clean_then_clip(text):
    cleaned = render._escape_text_for_plain(text)
    expected = cleaned[:200] + "..." if len(cleaned) > 200 else cleaned
    assert render._table_arg_preview(text) == expected
    html = render._format_unified_table({"x&y": text})
    assert f'<span class="args-value">{escape(expected)}</span>' in html
    assert "x&amp;y" in html
    encoded = orjson.dumps({"cmd": text})
    json_text = render._escape_text_for_plain(encoded.decode("utf-8"))
    assert render._table_arg_preview(encoded) == json_text[:200] + ("..." if len(json_text) > 200 else "")


def test_preview_preserves_order_and_cleaning():
    assert render._format_args_preview({"script": "A\r\nB\x00C", "n": 1}) == "n=1; script=A\\nBC"
    assert render._escape_text_for_plain("<think>文本<code>隐藏</code>`参数`\n<b>值</b>") == "文本参数\\n值"
