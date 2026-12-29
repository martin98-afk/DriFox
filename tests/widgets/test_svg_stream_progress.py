"""对照完整渲染扫描，任意分块都不能提前显示 SVG 源码或丢掉后续正文。"""

import pytest

from plugins.qt_frontend.widgets import card_render_core as core
from plugins.qt_frontend.widgets import stream_scan as scan


@pytest.mark.parametrize(
    "source",
    [
        '说明\n   <svg a=">">\n<svg/>\n<svg x="</svg>"></svg>\n</SVG \n>\n尾部',
        "<svg>\n<!-- <svg> </svg> -->\n<!-- </svg> -->\n<svg/>\n</svg>\n下一行",
        "<svg>\n<!-- -->\n<svg>\n<svg/>\n</svg>\n</svg>\n<svg>未闭合",
        "前言\n  <style> .s { x: 1 } </StYLe  \n >\n<svg/>\n结尾",
        "<style>\n</style>\n<svg>\n</svg>\n```svg\n<svg/>\n```x\n```\n",
        "<svg-preview>\n<styleName>\n<svg/>\n正文",
        "<svg title='\n<svg/>\n'>\n</svg>",
        "<svg title='a>b\n\n c' width='10'><svg version='1' /></svg>\n末尾",
        "<svg title='a>b</svg><svg/>\n\n'>\n</svg>\n后文",
        "<svg>\n<svg viewBox='0 0 42 17' title='>\n</svg>'/>\n</svg>",
        "```json\n" + "x" * 140 + "```\n```\n\n<svg/>",
        "~~~svg\n\n<svg/>\n~~~  \t\n\n尾部",
    ],
)
def test_all_boundaries_match_full_scan(source):
    for step in (1, 2, 5, 13, len(source)):
        state = scan.StreamScan.initial()
        for limit in range(step, len(source) + step, step):
            text = source[:limit]
            state = state.advance(text)
            assert state.svg_cut == len(core._svg_stream_prefix(text)), (step, text)


def test_confirmed_svg_and_long_comment_only_consume_new_text(monkeypatch):
    pattern = scan._SVG_TAG_START
    reads = []

    class RecordSearch:
        def search(self, text, pos):
            hit = pattern.search(text, pos)
            reads.append((hit.end() if hit else len(text)) - pos)
            return hit

    monkeypatch.setattr(scan, "_SVG_TAG_START", RecordSearch())
    state = scan.StreamScan.initial()
    text = "前文\n<svg>\n"
    for chunk in ["<svg><path/></svg>\n" * 4] * 200 + ["<!--"] + ["</svg>" * 16] * 200 + ["-->", "</svg>"]:
        text += chunk
        state = state.advance(text)
        assert state.svg_cut == (len(text) if chunk == "</svg>" else len("前文\n"))
    state = state.advance(text + "\n继续")
    assert state.svg_cut == len(text + "\n继续") and not state.svg_pending
    assert sum(reads) <= 2 * len(text)


def test_large_attribute_waits_for_another_delimiter():
    text = "前文\n<svg title='a>"
    state = scan.StreamScan.full(text)
    for _ in range(120):
        text += "文本" * 280
        state = state.advance(text)
        assert state.svg_cut == len("前文\n")
        assert state.svg_pending[-1] == len(text)
    text += "'>\n<svg/>\n</svg>\n后文"
    state = state.advance(text)
    assert state.svg_cut == len(text) and not state.svg_pending


def test_one_line_code_keeps_its_partial_closer():
    text = "```json\n"
    state = scan.StreamScan.full(text)
    for _ in range(120):
        text += "123," * 200
        state = state.advance(text)
        assert state.svg_pending[-1] == len(text)
    for part in ["\n`", "`", "`", "x", "\n``", "`\n", "<svg>"]:
        text += part
        state = state.advance(text)
        assert state.svg_cut == len(core._svg_stream_prefix(text))
    assert state.svg_cut == len(text) - len("<svg>")
