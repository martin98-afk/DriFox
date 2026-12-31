"""流式落段和历史卡正文必须生成逐字相同的 HTML。"""

import pytest

from plugins.qt_frontend.widgets.render import block_render as render
from plugins.qt_frontend.widgets.render.blocks import RenderCtx


@pytest.mark.parametrize(
    "text",
    [
        "第一个段落。😀  ",
        "\n\n混排 'foo' 和 123.\n\n末尾  \n\n",
        '- 项目 "one"\n+ 第二项  \n\n',
        "普通段落\n\n" * 80,
        "- 普通内容\n" * 120,
        pytest.param("段落中有表情 🦊 和尾部空格  \n\n" * 1500, id="long-paragraphs"),
        pytest.param("- 普通条目和数字 123  \n" * 1500, id="long-list"),
    ],
)
def test_simple_segment_matches_markdown_without_conversion(monkeypatch, text):
    md = render._thread_markdown().reset()
    expected = md.convert(text)
    monkeypatch.setattr(md, "convert", lambda *_: pytest.fail("简单正文不需要构建语法树"))
    assert render._convert(text, RenderCtx(streaming=True)) == expected


@pytest.mark.parametrize(
    "text",
    [
        "    code",
        "换行  \n下一行",
        "转义 \\*x\\* 和 **加粗**",
        "a & b > 1",
        "ab\x02wzxhzdk:0\x03",
        "a\tb",
        "a\r\nb",
        "# 章节",
        "1. 编号",
        "引言\n\n- 列表",
        "- 一\n\n- 二",
        "- 表格 | 内容\n- --- | ---",
        "- 用户\n    - 嵌套",
        "- 用户 <em>标签</em>",
        "~~~\n\n~~~",
        "[链接](https://example.org)",
        "> 引用",
    ],
)
def test_markup_uses_full_pipeline(text):
    assert render._plain_block_html(text) is None


def test_idle_parser_releases_previous_document():
    ctx = RenderCtx(streaming=True)
    source = "**标题** 和 [链接](https://example.org)\n\n" * 400 + "<div>结尾</div>"
    md = render._thread_markdown()
    expected = md.reset().convert(source)
    for _ in range(2):
        assert render._convert(source, ctx) == expected
        assert not md.lines and md.parser.root is None
        assert not md.htmlStash.rawHtmlBlocks
        assert not md.treeprocessors["inline"].parent_map
        assert not md.treeprocessors["inline"].stashed_nodes
        assert render._convert("下一段", ctx) == "<p>下一段</p>"
