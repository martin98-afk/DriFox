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
    pattern = core._SVG_TAG_START
    reads = []

    class RecordSearch:
        def search(self, text, pos, size):
            hit = pattern.search(text, pos, size)
            reads.append((hit.end() if hit else size) - pos)
            return hit

    monkeypatch.setattr(core, "_SVG_TAG_START", RecordSearch())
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


def _chart_viewer(shared_canvas=True):
    from types import SimpleNamespace
    from typing import cast

    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

    viewer = SimpleNamespace(
        _composite_band=shared_canvas,
        _streaming=True,
        _stream_scan_applicable=lambda _: None,
        _chart_parts=CodeWebViewer._chart_parts,
    )
    viewer._svg_progress = lambda pending: setattr(viewer, "_svg_pending", pending)
    return cast(CodeWebViewer, viewer)


@pytest.mark.parametrize("shared_canvas", [True, False])
@pytest.mark.parametrize("earlier", ["", "第一张图\n<svg><svg/></svg>"])
def test_visible_chart_blocks_reuse_unfinished_drawing(monkeypatch, shared_canvas, earlier):
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

    viewer = _chart_viewer(shared_canvas)
    scanned = []
    original = core._svg_block_end

    def trace(text, start):
        scanned.append(len(text) - start)
        return original(text, start)

    monkeypatch.setattr(core, "_svg_block_end", trace)
    prefix = earlier + "\n\n下一张图\n"
    text = prefix + "<svg>\n"
    for _ in range(120):
        text += '<svg title=">"><path/></svg>\n<!-- </svg> -->\n'
        blocks = [{"type": "text", "text": text}]
        rendered, _ = CodeWebViewer._v2_chart_blocks(viewer, blocks, 0)
        assert blocks[0]["text"] == text
        assert "".join(b["text"] for b in rendered) == (earlier + "下一张图\n" if earlier else prefix)
        assert viewer._svg_pending == len(text) - len(prefix)
    if shared_canvas or not earlier:
        assert sum(scanned) < len(text)
    text += "</svg>\n\n后续正文"
    blocks = [{"type": "text", "text": text}]
    rendered, active = CodeWebViewer._v2_chart_blocks(viewer, blocks, 0)
    assert rendered[-1]["text"] == "后续正文" and active == len(rendered) - 1
    assert rendered[-2]["text"].endswith("</svg>")
    assert viewer._svg_pending == 0
    viewer._streaming = False
    CodeWebViewer._v2_chart_blocks(viewer, blocks, None)
    assert "_chart_prefix" not in viewer.__dict__


def test_pending_svg_rechecks_rewrites_earlier_quotes_and_registered_tags(monkeypatch):
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

    viewer = _chart_viewer()
    tags = []
    monkeypatch.setattr(core, "_registered_tag_names_safe", lambda: list(tags))

    def check(text):
        blocks = [{"type": "text", "text": text, "extra": "保留"}]
        rendered, _ = CodeWebViewer._v2_chart_blocks(viewer, blocks, 0)
        assert rendered == [{**blocks[0], "text": core._svg_stream_prefix(text)}]

    check("文字\n<svg>\n<svg/>")
    check("改写\n<svg>\n<svg/>")
    tags.append("custom")
    check("改写\n<svg>\n<svg/>\n<svg/>")
    check("已经截短")
    # 前一个标签的跨行属性可能在下一包才闭合，不能把后一个 SVG 当作固定起点。
    text = "<svg x='><svg/>x\n<svg>\n"
    check(text)
    check(text + "'>")
    assert viewer._svg_pending == len(text) + 2


def test_markdown_wrap_scans_nested_svg_only_once(monkeypatch):
    scanned = []
    original = core._svg_block_end

    def trace(text, start):
        scanned.append(len(text) - start)
        return original(text, start)

    monkeypatch.setattr(core, "_svg_block_end", trace)
    nested = '<svg title=">"><path/></svg>\n<!-- </svg> -->\n' * 800
    diagram = "<svg>\n" + nested + "</svg>"
    source = "前言\n" + diagram + "\n尾部"
    assert core._protect_inline_svg_blocks(source) == f"前言\n\n<div>\n{diagram}\n</div>\n\n尾部"
    assert sum(scanned) < 2 * len(source)
    assert core._protect_inline_svg_blocks("前言\n<svg>\n" + nested) == "前言\n\nSVG 图表未完整接收。\n"
