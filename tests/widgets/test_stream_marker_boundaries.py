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


def test_prose_chunks_check_each_fence_tail_once(monkeypatch):
    visits = []
    original = core._fence_line_marks

    def track(text, offset=0):
        visits.append(offset)
        return original(text, offset)

    monkeypatch.setattr(core, "_fence_line_marks", track)
    state = StreamScan.initial()
    text = ""
    for chunk in ["普通正文\n"] * 100 + ["~", "~"]:
        text += chunk
        state = state.advance(text)
        assert not state.fence[0]
    assert len(visits) == 102
    text += "~svg"
    state = state.advance(text)
    assert state.fence == ("~~~", len(text) - 6)
    assert state.chart_fence == core._scan_chart_fences(text)


def test_scan_retains_extra_fields_and_rechecks_registration(monkeypatch):
    from dataclasses import dataclass

    @dataclass(frozen=True)
    class ExtendedScan(StreamScan):
        extra: str = ""

    tags = ["plan"]
    monkeypatch.setattr(core, "_registered_tag_names_safe", lambda: list(tags))
    first = ExtendedScan(extra="保留").advance("<plan>正文")
    second = first.advance("<plan>正文。")
    assert isinstance(second, ExtendedScan) and second.extra == "保留"
    assert first.tags == second.tags == ("plan",) and second.tail_cut == 0
    tags.clear()
    text = "<plan>正文。继续"
    third = second.advance(text)
    assert isinstance(third, ExtendedScan) and third.extra == "保留"
    assert not third.tags and third.tail_cut == len(text)
