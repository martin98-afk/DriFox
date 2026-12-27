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
