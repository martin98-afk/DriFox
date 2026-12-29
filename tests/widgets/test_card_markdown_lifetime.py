"""消息卡连续渲染、异常恢复与行内节点等价性。"""

import pytest
from markdown import Markdown
from markdown.postprocessors import Postprocessor

from plugins.qt_frontend.widgets.card_markdown import new_card_markdown


@pytest.mark.parametrize("fail", [False, True])
def test_parser_releases_last_document_even_after_error(fail):
    class Broken(Postprocessor):
        def run(self, text):
            raise ValueError("后处理失败")

    parser = new_card_markdown()
    source = "[ref]: https://example.org\n\n[链接][ref] **文字**\n\n~~~text\n内容\n~~~"
    if fail:
        parser.postprocessors.register(Broken(parser), "broken", 0)
        with pytest.raises(ValueError, match="后处理失败"):
            parser.convert(source)
        parser.postprocessors.deregister("broken")
    else:
        html = parser.convert(source)
        assert 'href="https://example.org"' in html and "内容" in html
    assert not vars(parser)["lines"] and not vars(parser)["references"]
    assert parser.parser.root is None
    assert not parser.htmlStash.rawHtmlBlocks
    inline = parser.treeprocessors["inline"]
    assert not vars(inline)["stashed_nodes"] and not vars(inline)["parent_map"]
    assert parser.reset().convert("[链接][ref]") == "<p>[链接][ref]</p>"


@pytest.mark.parametrize("wrapper", ["{}", "- {}\n- 第二项", "|字段|类型|\n|---|---|\n|{}|整数|", "> {}"])
def test_inline_markup_matches_standard_parser_on_stream_boundaries(wrapper):
    parser = new_card_markdown()
    reference = Markdown(extensions=["fenced_code", "nl2br", "tables"], output_format="html")
    prefix = "开头 **耗时**、`v[0] < v[1] && a_b` 和 **另一个**。"
    tail = "**结尾**，` **行内** `，***嵌套***，[链接](https://example.org)，\\*"
    for end in range(len(tail) + 1):
        source = wrapper.format(prefix + tail[:end])
        assert parser.reset().convert(source) == reference.reset().convert(source), source


@pytest.mark.parametrize(
    "tail",
    [
        "[详情](https://example.org/a_b?q=1&v=2)",
        "![图](https://example.org/img.png)",
        "![图](https://example.org/a_b/c_d.png?size=2&v=2)",
        "[示例](https://example.org/_强调_?x=1&amp;y=2)",
        "[标题](https://example.org/aa___强调___c_)",
        "![](/path/file.png)",
        "!![图](file:///D:/media/movie.mp4)",
        "![嵌套 **标题**](foo(bar).png)",
        r"\![转义](a.png)",
        "[引用][ref]",
        "[标题](url '文字')",
    ],
)
def test_streaming_links_and_images_match_standard_parser(tail):
    from plugins.qt_frontend.widgets.card_markdown import _LocalMedia

    parser = new_card_markdown()
    reference = Markdown(extensions=["fenced_code", "nl2br", "tables"], output_format="html")
    # 对照组保留产品的本地图片、视频转换，只比较行内语法处理。
    reference.treeprocessors.register(_LocalMedia(reference), "drifox_local_media", -1)
    prefix = "开头 **加粗**、[详情](https://example.org/) 和 `code`。"
    for end in range(len(tail) + 1):
        for definitions in ("", "\n\n[ref]: /hello\n[详情]: /reference\n[图]: /foo.png"):
            source = prefix + tail[:end] + definitions
            assert parser.reset().convert(source) == reference.reset().convert(source), source
