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


@pytest.mark.parametrize("extra", ["", "```{.python #block}\npass\n```", "~~~py hl_lines=\"1\"\nx\n~~~", "```open\n"])
def test_many_fences_keep_order_and_escaping(extra):
    source = ("开头\n\n```c++\n\"<&>'\n```\n\n~~~\n<em>中间</em>\n~~~\n\n" * 250) + extra
    full = Markdown(extensions=["fenced_code", "nl2br", "tables"], output_format="html5")
    assert _thread_markdown().reset().convert(source) == full.convert(source)


@pytest.mark.parametrize(
    "tail",
    [
        "~~~python\nprint('a & b')\n~~~\n\n# 标题\n\n**强调**",
        "```{.python #block}\npass\n```\n",
        '```{.python invalid="}\n未闭合属性\n```\n',
        "````txt\n```\n\n````\n\n```未完成\nprint(0)",
        "段落\n\n<div>原生 HTML</div>\n\n[链接][ref]\n\n[ref]: https://example.org",
    ],
)
def test_many_fences_share_html_stash_and_keep_boundaries(tail):
    full = Markdown(extensions=["fenced_code", "nl2br", "tables"], output_format="html5")
    source = "".join(f"段落 {i}\n\n```py\nprint({i})\n```   \n" for i in range(96)) + tail
    for text in (source, source.rstrip(), source.replace("\n", "\r\n"), "独立下一轮"):
        assert _thread_markdown().reset().convert(text) == full.reset().convert(text)


def test_code_placeholders_do_not_run_inline_patterns(monkeypatch):
    md = _thread_markdown().reset()
    inline = md.inlinePatterns["backtick"]
    inputs = []
    original = inline.getCompiledRegExp

    def counted():
        inputs.append(True)
        return original()

    monkeypatch.setattr(inline, "getCompiledRegExp", counted)
    html = md.convert("```py\nprint('ok')\n```\n\n" * 250)
    assert html.count("<pre>") == 250
    assert not inputs
    assert "<code>ok</code>" in md.reset().convert("行内 `ok`")
    assert inputs
