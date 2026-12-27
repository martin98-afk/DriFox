"""长文整段序列化必须保持普通 Markdown 的转义、空行和列表语义。"""

import pytest
from markdown import Markdown

from plugins.qt_frontend.widgets.render.block_render import _thread_markdown


@pytest.mark.parametrize(
    "tail",
    [
        "",
        "结论 1 > 0 和 🦊",
        "- 单项\n- 第二项 > 0  ",
        "- 前两项\n- 后两项\n\n- 松散列表",
        "- 父项\n    - 子项\n- 第二项",
        "结尾 **强调**、_斜体_、[引用][id]\n\n[id]: https://example.org",
        "两行  \n正文",
        "转义 &lt; &amp; <strong>示例</strong> <b>结尾</b>",
        "~~~html\n<p>原样保留 & 引号</p>\n~~~",
        "表头 | 表头\n---|---\n1 | 2",
        "    缩进代码\n\n## 后记",
        "> 注意\n> 引用文字",
    ],
)
def test_plain_blocks_match_standard_output(tail):
    normal = Markdown(extensions=["fenced_code", "nl2br", "tables"], output_format="html5")
    md = _thread_markdown()
    prefix = "".join(
        f"第 {i} 段\n\n- 范围 A > B\n- 范围 B > C\n\n~~~py\nprint({i} > 0)\n~~~\n\n" for i in range(70)
    )
    for source in (prefix + tail, prefix.replace("\n", "\r\n") + tail, "下一条 **独立** 消息"):
        assert md.reset().convert(source) == normal.reset().convert(source)


def test_large_list_keeps_order_and_trailing_spaces():
    md = _thread_markdown()
    normal = Markdown(extensions=["fenced_code", "nl2br", "tables"], output_format="html5")
    source = "\n".join(f"- 条目 {i} > 0  " for i in range(1000))
    assert md.reset().convert(source) == normal.convert(source)
