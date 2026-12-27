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
        "- 甲\n- 乙 **强调** [链接](url) & 🦊\n+ 丙\n* 丁 \n\n    缩进续行",
        "- 一\n- 二\n\n- 三\n- 四\n\n1. 五\n\n- 六",
        "- 项目\n- - -\n- 下一行\n\n- 一级\n    - 二级\n- 一级",
        "- 说明\n- # 标题\n- 1. 编号\n- [ref]: /url\n\n- 引用 [ref]",
        "- 左 | 右\n- --- | ---\n- 字段 | 值\n\n- 首行\n续行\n- 末尾",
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


def test_single_line_paragraphs_skip_block_probes(monkeypatch):
    md = _thread_markdown().reset()
    full = Markdown(extensions=["fenced_code", "nl2br", "tables"], output_format="html5")
    header = md.parser.blockprocessors["hashheader"]
    seen = []
    original = header.test

    def track(parent, block):
        seen.append(block)
        return original(parent, block)

    monkeypatch.setattr(header, "test", track)
    source = "简介\n\n- 普通内容\n- 带 **强调** 的内容\n- # 标题\n- 1. 次级\n\n附录\n----\n\n[注][id]\n\n[id]: /x"
    assert md.convert(source) == full.convert(source)
    assert "# 标题" in seen
    assert "普通内容" not in seen and "简介" not in seen


@pytest.mark.parametrize(
    "text",
    [
        "**说明** 支持中文、English 和 🦊",
        "**a > b** 紧跟正文",
        "**强调**",
        "**未闭合",
        "** 两侧空白 **",
        "***三重*** 和 **多段**",
        "**x_y** 加 `代码`",
        "**标题** [链接][ref]",
        "**a &amp; b** <b>HTML</b>",
        r"**转义\*星号**",
        "**标签**  \n第二行",
        "**标签**\n    - 嵌套",
    ],
)
def test_card_inline_html_matches_standard_for_labels(text):
    from plugins.qt_frontend.widgets.card_markdown import new_card_markdown

    reference = Markdown(extensions=["fenced_code", "nl2br", "tables"], output_format="html5")
    card = new_card_markdown()
    for source in (text, f"- {text}\n- 末项", f"| 甲 | 乙 |\n|---|---|\n| {text} | 数值 |", f"> {text}"):
        source += "\n\n[ref]: https://example.org\n\n后续 **强调** 与 `code`"
        expected = reference.reset().convert(source)
        assert card.reset().convert(source) == expected
        assert _thread_markdown().reset().convert(source) == expected


def test_card_inline_respects_rules_registered_between_replies():
    from markdown.inlinepatterns import SimpleTagInlineProcessor

    from plugins.qt_frontend.widgets.card_markdown import new_card_markdown

    card = new_card_markdown()
    text = "~~文字~~ 与标签\n\n**标题** ~~删除~~"
    original = card.convert(text)
    card.inlinePatterns.register(SimpleTagInlineProcessor(r"(~~)(.+?)~~", "del"), "strike", 75)
    assert card.reset().convert(text).count("<del>") == 2
    card.inlinePatterns.deregister("strike")
    assert card.reset().convert(text) == original
