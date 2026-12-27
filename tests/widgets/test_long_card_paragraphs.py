"""长段落优化必须与标准 Markdown 的最终 HTML 一致。"""

import pytest
from markdown import Markdown
from markdown.inlinepatterns import SimpleTagInlineProcessor

from plugins.qt_frontend.widgets.card_markdown import new_card_markdown
from plugins.qt_frontend.widgets.markdown_block_viewer import parse_blocks


@pytest.mark.parametrize(
    "tail",
    [
        "普通文字   \n再换行  \n完成",
        "中文 **强调**、`x < y && a_b[2]` 和 **另一个**。",
        "两个 ` code ` 之间 **x > y**，包含 🦊",
        "~~自定义~~ 和 **文字**",
        "转义 \\*星号\\*、[引用][ref]、&amp;、<b>标签</b>",
        "**跨行\n加粗**，下一行是 _斜体_",
        "多段 ***嵌套*** 和 **粗体 `代码`**",
        "未完成 **强调",
        "未完成 `代码",
        "``包含 ` 引号``",
    ],
)
def test_equivalent_html(tail):
    parser = new_card_markdown()
    reference = Markdown(extensions=["fenced_code", "nl2br", "tables"], output_format="html")
    lines = [f"第 {i} 行 **标题** 和 `value_{i}`，测试内容  " for i in range(28)]
    text = "\n".join([*lines, tail, "结束"])
    for source in (text, "> " + text.replace("\n", "\n> "), text + "\n\n[ref]: /path\n\n后续 **内容**"):
        assert parser.reset().convert(source) == reference.reset().convert(source)


def test_added_inline_pattern_takes_precedence():
    parser = new_card_markdown()
    text = "~~文字~~ 与 **标签**\n" * 50
    original = parser.convert(text)
    parser.inlinePatterns.register(SimpleTagInlineProcessor(r"(~~)(.+?)~~", "del"), "strike", 75)
    assert parser.reset().convert(text).count("<del>") == 50
    parser.inlinePatterns.deregister("strike")
    assert parser.reset().convert(text) == original


@pytest.mark.parametrize("text", ["", "  \t\n", "**标题**\n\n第一段。\n第二行。\n", " `代码`\n\n> 引用"])
def test_plain_span_remains_independent(qapp, text):
    blocks, spans = parse_blocks(text, with_spans=True)
    assert blocks == parse_blocks(text)
    if not text.strip():
        assert blocks == spans == []
        return
    assert spans == [("text", True, 0, len(text), blocks)]
    assert spans[0][-1] is not blocks
