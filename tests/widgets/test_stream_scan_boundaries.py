"""增量扫描按完整行确认围栏，空行只能在闭合段落后生效。"""

import pytest

from plugins.qt_frontend.widgets import card_render_core as core
from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer
from plugins.qt_frontend.widgets.stream_scan import StreamScan


@pytest.mark.parametrize("marker", ["~~~", "```", "~~~~", "````"])
@pytest.mark.parametrize("intro", ["", "正文" * 40 + "\n\n"], ids=["start", "after-intro"])
def test_only_blank_lines_outside_fences_form_segments(marker, intro):
    state = StreamScan.initial()
    text = ""
    for chunk in (intro, marker + "python\n", "x = 0\n" * 20 + "\n", "print(x)\n", marker, "\n", "\n"):
        text += chunk
        state = state.advance(text)
        assert state.slice_to == core._extract_closed_segments(text)[0]
        assert state.chart_fence == core._scan_chart_fences(text)
    assert state.slice_to == len(text)


def test_open_fence_after_a_short_example_does_not_replay_code(monkeypatch):
    intro = "例一\n\n```py\nx=1\n```\n\n例二\n\n"
    body = intro + "```py\n"
    extract = core._extract_closed_segments
    inspected = []

    def track(source, **kwargs):
        inspected.append(len(source))
        return extract(source, **kwargs)

    monkeypatch.setattr(core, "_extract_closed_segments", track)
    state = StreamScan.full(body)
    for _ in range(60):
        body += "    print(x)\n\n" * 10
        state = state.advance(body)
        assert not state.slice_to
    assert sum(inspected) <= len(body)
    assert state.scanned < len(body) * 2
    state = state.advance(body + "```\n\n")
    assert state.slice_to == len(body) + 5


def test_invalid_inline_marker_does_not_pin_the_start_of_a_long_line():
    text = "行内示例为 ```python "
    state = StreamScan.full(text)
    for _ in range(60):
        text += "文本" * 120
        state = state.advance(text)
        assert state.chart_fence == (-1, False)
    assert state.scanned < len(text) * 2
    for chunk in ("\n \t~~", "~widget\n", "内容\n", " \t~~~\n", "尾声"):
        text += chunk
        state = state.advance(text)
        assert state.chart_fence == core._scan_chart_fences(text)


def test_current_fence_uses_the_current_plugin_renderer(monkeypatch):
    registered = set()
    seen = []

    def enabled(lang):
        seen.append(lang)
        return lang in registered

    monkeypatch.setattr(core, "_is_render_fence_lang", enabled)
    text = ("```py\nx\n```\n" * 60) + "~~~panel\n"
    state = StreamScan.full(text)
    assert seen[-1] == "panel"
    initial_calls = seen.copy()
    assert state.chart_fence == (-1, True)
    for active in (True, False):
        (registered.add if active else registered.remove)("panel")
        text += "内容"
        state = state.advance(text)
        assert state.chart_fence == core._scan_chart_fences(text)
        assert state.tail_cut == len(core._tail_before_unclosed_block(text))
    assert initial_calls == ["panel"]


@pytest.mark.parametrize("prefix", ["", "段落" * 40], ids=["empty", "after-text"])
def test_blank_line_runs_do_not_emit_empty_paragraphs(prefix):
    state = StreamScan.full(prefix)
    for n in (1, 2, 3, 5, 120):
        text = prefix + "\n" * n
        state = state.advance(text)
        assert state.slice_to == core._extract_closed_segments(text)[0]


@pytest.mark.parametrize("prefix", ["", "普通正文\n"], ids=["first", "next"])
@pytest.mark.parametrize("number", ["3" * 90, "１２" * 16], ids=["ascii", "wide"])
def test_ordered_list_split_after_long_number(prefix, number):
    state = StreamScan.initial()
    text = prefix
    for chunk in (number[:3], number[3:], ")", " ", "内容"):
        text += chunk
        state = state.advance(text)
        assert state.prose == CodeWebViewer._has_prose_markup(text)


@pytest.mark.parametrize("marker,lang", [("~~~", "svg"), ("```", "python")])
def test_tentative_close_rechecks_only_the_last_line(marker, lang):
    text = "说明\n" + marker + lang + "\n" + "正文内容\n" * 2000 + marker
    state = StreamScan.full(text)
    assert state.svg_cut == len(text)
    for chunk in ("还在代码中", "一段内容" * 80, "\n", marker, "\t", "\n\n后续"):
        text += chunk
        previous = state
        state = state.advance(text)
        assert state.scanned - previous.scanned < len(chunk) + 32
        assert state.svg_cut == len(core._svg_stream_prefix(text))
        assert state.chart_fence == core._scan_chart_fences(text)


def test_indented_chart_closer_does_not_close_a_segment():
    text = "  ~~~widget\n" + "正文\n" * 60 + "  ~~~\n\n"
    state = StreamScan.full(text)
    assert state.chart_fence == core._scan_chart_fences(text) == (-1, False)
    assert state.slice_to == core._extract_closed_segments(text)[0] == 0


@pytest.mark.parametrize("partial", ["<s", "</pl", "<thi"])
def test_partial_protocol_tag_at_end_of_a_paragraph_keeps_it_pending(partial):
    text = "正文" * 50 + partial + "\n\n"
    state = StreamScan.full(text)
    assert state.slice_to == core._extract_closed_segments(text)[0] == 0
    text += "后文" * 60 + "\n\n"
    assert state.advance(text).slice_to == core._extract_closed_segments(text)[0] == 0


@pytest.mark.parametrize("suffix", list("`~*#<>[]_|$\\&") + ["\n-", "\n1. ", "\n\t"])
def test_text_continuation_can_still_start_markup(suffix):
    text = "普通正文" * 100
    state = StreamScan.full(text)
    assert not state.prose
    assert state.advance(text + suffix).prose == CodeWebViewer._has_prose_markup(text + suffix) is True


@pytest.mark.parametrize("tag", ["think", "tool", "panel"])
def test_multiline_protocol_does_not_replay_all_following_paragraphs(monkeypatch, tag):
    registered = ["panel"]
    monkeypatch.setattr(core, "_registered_tag_names_safe", lambda: registered)
    text = f"<{tag}>第一段。\n\n第二段。</{tag}>\n\n"
    state = StreamScan.full(text)
    for _ in range(60):
        text += "解释。" * 50 + "\n\n"
        state = state.advance(text)
        assert state.slice_to == core._extract_closed_segments(text)[0] == 0
    assert state.scanned < len(text) * 2

    # 已注册的标签卸载后，同一段应重新按普通正文判定。
    registered.clear()
    text += "尾声。\n\n"
    state = state.advance(text)
    assert state.slice_to == core._extract_closed_segments(text)[0]
    assert state.slice_to == (len(text) if tag == "panel" else 0)
