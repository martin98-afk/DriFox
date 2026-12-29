"""增量输入时对照原版解析器校验链接、转义与引用。"""

import pytest
from markdown import Markdown

from plugins.qt_frontend.widgets.card_markdown import new_card_markdown


@pytest.mark.parametrize(
    "tail",
    (
        "[文档](https://example.org/a_b?k=1&b=2) 连续 [链接](#x)",
        "![图](https://example.org/a.png)\\[普通文本](/p)",
        "[**嵌套**](./a_(b)) [另一个](url \"标题\")",
        "[引用][ref] [ref] 和 [ref](other)",
        "[a `b`](https://example.org/)  \n**下一行**",
        "[图](<有 空格>) &amp; _斜体_",
    ),
)
def test_mixed_link_boundaries(tail):
    parser = new_card_markdown()
    reference = Markdown(extensions=["fenced_code", "nl2br", "tables"], output_format="html")
    prefix = "开头 **耗时**、[文档](https://example.org/a_b) 和 `f(x)`。"
    for end in range(len(tail) + 1):
        for suffix in ("", "\n\n[ref]: https://example.org/ref"):
            text = prefix + tail[:end] + suffix
            assert parser.reset().convert(text) == reference.reset().convert(text), text
