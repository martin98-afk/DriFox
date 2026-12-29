"""协议标签、围栏与渲染通道预判的边界。"""

import pytest

from plugins.qt_frontend.widgets import card_render_core as core
from plugins.qt_frontend.widgets.stream_scan import StreamScan


@pytest.mark.parametrize(
    ("text", "latex", "image"),
    [
        ("$$ \n\t$ $$", False, False),
        ("$$\n $ x $ \n$$", True, False),
        ("$$x$", False, False),
        ("$x$ \n![a](x)", True, True),
        ("\\[\n\\]", True, False),
        ("\\]\\[", False, False),
        ("![a] ![x ![y](\n)", False, True),
        ("![a]  (x) ![b](y", False, False),
        pytest.param("$$" + "x" * 80000, False, False, id="open-display"),
        pytest.param("\\[" * 20000 + "![" * 20000, False, False, id="open-brackets"),
    ],
)
def test_channel_markers(text, latex, image):
    assert core._has_latex(text) is latex
    assert core._has_markdown_image(text) is image


def test_tag_dispatch_rebuilds_after_registration_change(monkeypatch):
    tags = ["plan", "think"]
    monkeypatch.setattr(core, "_registered_tag_names_safe", lambda: list(tags))
    code = "x < y && y < z\n" * 60
    text = code + "<plan><think>思考</think></pla"
    scan = StreamScan.full(text)
    assert scan.tags == ("plan",) and scan.tail_cut == len(code)
    text += "n><old>未闭合"
    scan = scan.advance(text)
    assert not scan.tags and scan.tail_cut == len(text)
    tags[:] = ["old"]
    scan = scan.advance(text + "。")
    assert scan.tags == ("old",) and scan.tail_cut == len(code + "<plan><think>思考</think></plan>")
    tags.clear()
    scan = scan.advance(text + "。。")
    assert not scan.tags and scan.tail_cut == len(text) + 2


def test_fences_with_inline_markers_and_indented_lookalikes():
    intro = "行内 ~~~ 和 ``` 示例"
    code = "  ````py\n1 < 2\n\n```\n  ````\n~~~\n\nx\n````\t\r"
    other = "~~~txt\n```\n~~~"
    text = "\n\n".join((intro, code, other, "未完成"))
    assert core._extract_closed_segments(text) == (len(text) - 3, [intro, code, other])
    assert core._extract_closed_segments(text, start=len(intro) + 2) == (len(text) - 3, [code, other])
