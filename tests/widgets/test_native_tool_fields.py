"""原生工具卡的字段边界也适用于流式未闭合标记。"""

import pytest

from plugins.qt_frontend.widgets.markdown_block_viewer import parse_blocks


@pytest.mark.parametrize("closed", [True, False])
def test_multiline_fields_and_spans(qapp, closed):
    text = (
        '<tool>\nname: read\r\nargs: {"path":"a}b"}\n'
        "result: legacy\nsuccess: true\nresult: \n正文🦊\n  diff: inline\n"
        "diff: first\ndiff: +最后一行\r\nsuccess: FALSE\r\ntool_call_id: ID1\ntool_call_id: ID2\n"
    )
    if closed:
        text += "</tool>"
    blocks, spans = parse_blocks(text, with_spans=True)
    assert spans == [("text", True, 0, len(text), blocks)]
    (block,) = blocks
    assert block["closed"] is closed
    assert block["name"] == "read"
    assert block["args_raw"] == '{"path":"a}b"}'
    assert block["result"] == "正文🦊\n  diff: inline"
    assert block["diff"] == "+最后一行"
    assert block["success"] is False
    assert block["tool_call_id"] == "ID1"


@pytest.mark.parametrize(
    "content,result,diff,success",
    [
        ("result: hello\nSUCCESS: FaLse\nsuccess: invalid", "hello\nSUCCESS: FaLse", "", False),
        ("diff:success: true", "", "", True),
        ("result:\nsuccess: false\necharts: []", "success: false", "", False),
        ("result:\r\nsuccess: false", "", "", False),
        ("diff: a\nresult: b\necharts: value", "b", "a\nresult: b", True),
        ("success: false\n\nsuccess: true\nresult: \t", "", "", True),
    ],
)
def test_field_at_start_or_next_to_separator(qapp, content, result, diff, success):
    (block,) = parse_blocks(f"<tool>{content}</tool>")
    assert (block["result"], block["diff"], block["success"]) == (result, diff, success)
