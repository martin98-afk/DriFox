# -*- coding: utf-8 -*-
"""回归测试：多行内联 SVG 被 Python-Markdown 撕碎导致消息卡片画不出来。

现象（用户报告）
----------------
模型按 visualization 协议内联输出多行 <svg>（```svg 围栏之外的裸 SVG）时，
消息卡片不渲染图形。

根因
----
Python-Markdown 对多行 raw HTML 中的块级子元素（<style>/<defs> 等）按
段落边界处理：SVG 树被腰斩成多个 <p> 碎片，nl2br 还在 SVG 行间插 <br>。
产物 HTML 结构损坏，Chromium 重组后无法渲染。

修复
----
_protect_inline_svg_blocks 在 markdown convert 前把独立成段的多行内联
SVG 包进块级 <div>（前后补空行），Python-Markdown 对块级容器内部原样
保留，SVG 结构完整透传。```svg 围栏内的行不走包裹（由
_wrap_code_blocks_with_copy_button_web 的透传分支处理）。
"""

from plugins.qt_frontend.widgets.message_card import (
    _protect_inline_svg_blocks,
    _render_markdown_to_html_cached_impl,
    _render_stable_segment,
)

SVG_MULTI = (
    '<svg viewBox="0 0 680 416" width="100%" role="img" xmlns="http://www.w3.org/2000/svg">\n'
    "<title>鹈鹕</title>\n"
    "<style>\n"
    ".peli-note{animation:peli-f 1.6s ease-in-out infinite}\n"
    "</style>\n"
    "<defs>\n"
    '<linearGradient id="g1"><stop offset="0" stop-color="#FFF"/></linearGradient>\n'
    "</defs>\n"
    '<circle cx="262" cy="300" r="74" fill="none" stroke="#2C2C2A" stroke-width="8"/>\n'
    "</svg>"
)

SVG_ONE_LINE = (
    '<svg viewBox="0 0 200 100" xmlns="http://www.w3.org/2000/svg">'
    '<rect width="200" height="100" fill="steelblue"/></svg>'
)


def test_protect_wraps_multiline_inline_svg():
    """多行内联 SVG 被包进块级 div，前后补空行。"""
    src = f"前文\n\n{SVG_MULTI}\n\n后文"
    out = _protect_inline_svg_blocks(src)
    assert "<div>\n<svg" in out, f"多行 SVG 未被 div 包裹: {out[:200]!r}"
    assert "</svg>\n</div>" in out, f"div 闭合缺失: {out[-200:]!r}"
    assert "前文" in out and "后文" in out


def test_svg_prefix_preserves_mixed_case_and_unicode_text():
    mixed = SVG_MULTI.replace("<svg ", "<SvG ").replace("</svg>", "</sVg>")
    result = _protect_inline_svg_blocks("正文 🦊\n" + mixed)
    assert f"<div>\n{mixed}\n</div>" in result
    # Unicode 长 s 在 re.I 下可匹配 s，但不属于原先 lower() 识别的标签。
    literal = "<ſvg>\n保留原始文字"
    assert _protect_inline_svg_blocks(literal) == literal


def test_protect_skips_fence_lines():
    """``` 围栏内的 SVG 行不被误包（围栏由 wrap 透传分支处理）。"""
    src = f"```svg\n{SVG_MULTI}\n```\n\n正文"
    out = _protect_inline_svg_blocks(src)
    assert "<div>" not in out, f"围栏内 SVG 被误包: {out!r}"
    assert "```svg" in out


def test_final_render_reports_unclosed_svg():
    """输出中断时提示图表不完整，避免挂载一个空的 SVG。"""
    src = '前文\n\n<svg viewBox="0 0 10 10">\n<circle cx="5"'
    out = _protect_inline_svg_blocks(src)
    assert "<div>" not in out
    assert "<circle" not in out and "<svg" not in out
    assert "前文" in out and "SVG 图表未完整接收。" in out


def test_protect_noop_without_svg():
    """无 SVG 的文本原样返回（含 <svg 字样的纯文本也不误伤结构）。"""
    src = "普通文本\n\n第二段"
    assert _protect_inline_svg_blocks(src) == src


def test_multiline_inline_svg_survives_full_render():
    """端到端：多行内联 SVG 经全量渲染管线后结构完整（原 bug 场景）。"""
    html = _render_markdown_to_html_cached_impl(f"前文\n\n{SVG_MULTI}")
    assert "<p><svg" not in html, "SVG 开标签被段落包裹（撕碎特征）"
    assert "</svg></p>" not in html, "SVG 闭标签被段落包裹（撕碎特征）"
    svg_start = html.find("<svg")
    svg_end = html.find("</svg>")
    assert svg_start != -1 and svg_end != -1
    assert "<br>" not in html[svg_start:svg_end], "SVG 内部被 nl2br 插入 <br>"
    assert '<circle cx="262"' in html, "SVG 子元素丢失"


def test_diff_render_multiline_inline_svg():
    """差量渲染路径同样透传多行内联 SVG。"""
    html = _render_stable_segment(f"前文\n\n{SVG_MULTI}", compact=False)
    assert "<p><svg" not in html
    assert "</svg>" in html
    assert '<circle cx="262"' in html


def test_single_line_inline_svg_still_inline():
    """单行内联 SVG（原本就正常）不回归。"""
    html = _render_markdown_to_html_cached_impl(f"前文\n\n{SVG_ONE_LINE}\n\n后文")
    assert "<svg" in html and "&lt;svg" not in html


def test_fence_svg_still_passthrough():
    """```svg 围栏走 wrap 透传分支（既有多行也能渲染），不回归。"""
    html = _render_markdown_to_html_cached_impl(f"```svg\n{SVG_MULTI}\n```\n\n正文")
    assert "&lt;svg" not in html
    assert "code-container" not in html
    assert "</svg>" in html
    assert "正文" in html


def test_multiple_svg_blocks():
    """同一条消息多个多行 SVG 块各自完整。"""
    html = _render_markdown_to_html_cached_impl(f"一\n\n{SVG_MULTI}\n\n二\n\n{SVG_MULTI}")
    assert html.count("</svg>") == 2
    assert html.count('<circle cx="262"') == 2


def test_stream_prefix_waits_for_balanced_svg_and_respects_code_examples():
    from plugins.qt_frontend.widgets.card_render_core import _svg_stream_prefix

    prefix = "前文\n\n"
    figure = '<svg viewBox="0 0 80 40"><!-- </svg> --><svg><text>图</text></svg>\n\n</svg>'
    for end in range(1, len(figure)):
        assert _svg_stream_prefix(prefix + figure[:end]) == prefix
    assert _svg_stream_prefix(prefix + figure + "后文") == prefix + figure + "后文"
    for marker in ("```", "~~~"):
        assert _svg_stream_prefix(prefix + marker + "svg\n" + figure) == prefix
        example = prefix + marker + "python\n<svg>\n"
        assert _svg_stream_prefix(example) == example
        closed = prefix + marker + "svg\n" + figure + "\n" + marker
        assert _svg_stream_prefix(closed) == closed



def test_svg_cut_points_keep_nested_graphs_and_code_examples_together():
    from plugins.qt_frontend.widgets.card_render_core import _svg_stream_prefix

    first = '示例\n```html\n<svg/>\n```\n\n<svg>\n<svg/>\n</svg>'
    second = first + '\n\n~~~svg\n<svg/>\n~~~'
    ends = []
    assert _svg_stream_prefix(second + '\n\n<svg>\n<path', chart_ends=ends) == second + '\n\n'
    assert ends == [len(first), len(second)]


def test_chart_prefix_reuses_only_verified_boundaries(monkeypatch):
    from plugins.qt_frontend.widgets import card_render_core as core

    first = "结构图\n<svg><svg/></svg>"
    second = "\n\n```svg\n<svg/>\n```"
    cache = core.ChartPrefix([first])
    scanned = []
    scan = core._svg_stream_prefix

    def trace(text, **kw):
        scanned.append(text)
        return scan(text, **kw)

    monkeypatch.setattr(core, "_svg_stream_prefix", trace)
    assert cache.split(first + second + "\n正文") == ([first, second], "\n正文", 0)
    assert cache.split(first + second + "\n正文\n<svg>") == ([first, second], "\n正文\n", 5)
    assert scanned == [second + "\n正文", "\n正文\n<svg>"]
    # 闭合围栏被续写而失效时，重新配对后只保留第一张图。
    assert cache.split(first + second + "x") == ([first], "\n\n", len(second) - 1)
    assert cache.split(first + "\n<think>秘密</think>") is None
    assert cache.split("改写\n<svg/>\n新正文") == (["改写\n<svg/>"], "\n新正文", 0)


def test_svg_stream_prefix_skips_scanner_for_ordinary_code(monkeypatch):
    from plugins.qt_frontend.widgets import card_render_core as core

    class NoScan:
        def search(self, *_args):
            raise AssertionError("普通代码不应触发 SVG 围栏配对扫描")

    monkeypatch.setattr(core, "_SVG_STREAM_MARK", NoScan())
    text = "说明\n\n```python\nprint('hello')\n```\n\n" * 100 + "正常尾段"
    assert core._svg_stream_prefix(text) is text


def test_svg_stream_prefix_keeps_partial_fence_checks():
    from plugins.qt_frontend.widgets.card_render_core import _svg_stream_prefix

    prefix = "正文\n\n" + "```python\npass\n```\n\n"
    for marker in ("```", "~~~~"):
        for lang in ("", "s", "sV", "sVg"):
            assert _svg_stream_prefix(prefix + "  " + marker + "\t" + lang + "\u3000") == prefix
        assert _svg_stream_prefix(prefix + marker + "SVG\r\n源代码") == prefix
        assert _svg_stream_prefix(prefix + marker + "SVG\n源代码\n" + marker) == (
            prefix + marker + "SVG\n源代码\n" + marker
        )
