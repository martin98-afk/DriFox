"""不同代码内容复用配色时，逐字对照独立 Pygments 实例。"""

from concurrent.futures import ThreadPoolExecutor

import pytest
from pygments import highlight
from pygments.formatters.html import HtmlFormatter
from pygments.lexers import get_lexer_by_name

from plugins.qt_frontend.utils.inline_highlight import inline_formatter


@pytest.mark.parametrize("style", ["dracula", "friendly", "monokai"])
def test_inline_html_and_thread_isolation(style):
    fmt = inline_formatter(style)
    for lang, source in [
        ("python", "def f(x):\n    return x < 42  # 注释"),
        ("html", "<b title='a & b'>🦊</b>"),
        ("json", '{"a": 0.125, "b": true}'),
    ]:
        lexer = get_lexer_by_name(lang)
        expected = highlight(source, lexer, HtmlFormatter(nowrap=True, noclasses=True, style=style))
        assert highlight(source, lexer, inline_formatter(style)) == expected
        assert inline_formatter(style) is fmt
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert pool.submit(inline_formatter, style).result() is not fmt


def test_native_code_block_pixels(qapp, qtbot, monkeypatch):
    from plugins.qt_frontend.utils import inline_highlight
    from plugins.qt_frontend.widgets import markdown_block_viewer as blocks

    source = "def foo(n):\n    return n < 3  # 测试\n"
    try:
        for light in (False, True):
            monkeypatch.setattr(blocks, "_is_light_theme", lambda: light)

            def capture():
                blocks._CODE_HIGHLIGHT_CACHE.clear()
                block = blocks.CodeBlockWidget(source, "python")
                qtbot.addWidget(block)
                block.resize(480, 170)
                return block.grab().toImage()

            actual = capture()
            with monkeypatch.context() as patch:
                patch.setattr(
                    inline_highlight,
                    "inline_formatter",
                    lambda style: HtmlFormatter(style=style, nowrap=True, noclasses=True),
                )
                assert not actual.isNull() and actual == capture()
    finally:
        blocks._CODE_HIGHLIGHT_CACHE.clear()
