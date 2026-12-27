"""纯文本快捷路径必须与完整 Markdown 行内解析逐字一致。"""

import pytest
from markdown import Markdown

from plugins.qt_frontend.widgets.render.block_render import _thread_markdown


@pytest.mark.parametrize(
    "source",
    [
        "# 标题\n\n- 中文\n- 🦊 字符及符号 + 1 > 0\n    - 子列表\n- 末尾",
        "1. 第一项\n2. **第二项** 与 _斜体_\n\n注释 __ok__ foo_bar",
        "一行  \n下一行\n第三行\n\n> 引用\n> 多行",
        r"转义 \*x\* \[链接\] \\ ![图片](a.png) [网页](https://example.org)",
        "[引用][id]\n\n[id]: https://example.org\n\n<user@example.org>",
        "| 甲 | 乙 |\n|---|---|\n| 文本 | a & b |\n| A | **加粗** |",
        "<em>标签</em> &amp; &#123; 与 <https://example.org> 后缀",
        "普通段落\n\n```py\nprint(1)\n```\n\n尾行 `a < b`",
        "    缩进代码\n\n收尾 \x02wzxhzdk:0\x03",
    ],
)
def test_plain_node_shortcut_keeps_inline_markdown(source):
    full = Markdown(extensions=["fenced_code", "nl2br", "tables"], output_format="html5", safe=False)
    assert _thread_markdown().reset().convert(source) == full.convert(source)
