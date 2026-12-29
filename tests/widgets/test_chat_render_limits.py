"""缓存预算、工具预览边界和差异行裁剪等价性。"""

from concurrent.futures import ThreadPoolExecutor
from sys import getsizeof
from threading import Event

import pytest

from plugins.conversation_engine.core.conversation.message_content import _sanitize_result, _tool_result_preview
from plugins.qt_frontend.utils.render_cache import render_cache
from plugins.qt_frontend.widgets.render_helpers import _diff_preview_lines, _summarize_diff


def test_cache_weight_counts_unicode_input_and_output():
    sample = "界" * 100
    size = getsizeof(sample) + getsizeof(sample * 3)

    @render_cache(maxsize=8, max_bytes=2 * size)
    def render(text):
        return text * 3

    a, b, c = sample, "另" * 100, "三" * 100
    render(a)
    render(text=b)
    assert render(a) == a * 3
    render(c)
    assert render.cache_info().currsize == 2
    assert render(a) == a * 3
    assert render.cache_info().hits == 2
    assert render(text=b) == b * 3
    assert render.cache_info().misses == 4
    # 单条超出整个池时原样返回，不能挤掉其他热条目。
    assert render(c * 4) == c * 12
    assert render.cache_info().currsize == 2
    assert render.__wrapped__(a) == render(a)


def test_late_worker_cannot_repopulate_cleared_cache():
    entered, finish = Event(), Event()

    @render_cache(maxsize=1, max_bytes=4096)
    def render(text):
        entered.set()
        assert finish.wait(5)
        return text.upper()

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(render, "old")
        assert entered.wait(5)
        render.cache_clear()
        finish.set()
        assert future.result() == "OLD"
        assert render.cache_info().currsize == 0


@pytest.mark.parametrize("marker", ["<tool>", "</tool>", "</think>", "```"])
def test_preview_matches_full_sanitization_at_boundary(marker):
    for end in range(290, 305):
        data = "中" * end + marker * 7 + "保留这段内容" * 20
        assert _tool_result_preview(data) == _sanitize_result(data)[:300]


@pytest.mark.parametrize("count", [0, 1, 499, 500, 501, 502, 8000])
def test_preview_lines_match_old_split(count):
    lines = [str(i) if i % 4 else "" for i in range(count)]
    raw = "\n".join(["header", *lines, "", ""])
    while lines and not lines[-1]:
        lines.pop()
    expected = lines if len(lines) <= 500 else lines[:250] + [None] + lines[-250:]
    assert _diff_preview_lines(raw) == (expected, max(0, len(lines) - 500))


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r", "\u2028"])
def test_diff_summary_counts_only_changes_and_keeps_paths(newline):
    text = newline.join(["+a", "--- a/file", "+++ b/file", "-line", "+++", "---", "--b", "++c", "+++ /dev/null"])
    assert _summarize_diff(text) == {"added": 2, "deleted": 2, "files": ["file"]}


def test_single_line_json_and_multiline_fallback_match(monkeypatch):
    import json

    from plugins.qt_frontend.widgets import card_render_core as core

    args = {"items": [{"example": 'escaped " } result: \\n'}, {"value": "a\nb"}]}
    seen = []
    monkeypatch.setattr(core, "render_tool_block", lambda name, args, result, *_a, **_kw: seen.append((args, result)))
    for indent in [None, 2]:
        body = f"name: probe\nargs: {json.dumps(args, indent=indent)}\nresult: good\nsuccess: true\ntool_call_id: abc"
        core._render_tool_block_content.__wrapped__(body)
    assert seen == [(args, "good"), (args, "good")]


def test_diff_highlight_rebuilds_after_releasing_caches():
    from plugins.qt_frontend.utils import diff_highlight as dh
    from plugins.qt_frontend.widgets.render_helpers import invalidate_render_caches

    lexer = dh._get_diff_lexer("app.py")
    text = "def example():"
    original = dh._get_diff_formatter()
    expected = dh._pyg_highlight(text, lexer, original).rstrip("\n")
    assert dh._highlight_code_line(text, lexer) == expected
    invalidate_render_caches()
    assert dh._highlight_code_line_cached.cache_info().currsize == 0
    assert dh._get_diff_formatter() is not original
    assert dh._highlight_code_line(text, lexer) == expected


def test_large_tool_text_removes_only_original_markers():
    from plugins.conversation_engine.core.conversation.message_content import _sanitize_rendering_string

    source = "if a < b: pass\n" * 200
    assert _sanitize_rendering_string(source + "<to```ol>") == source + "<tool>"
    assert _sanitize_rendering_string(source + "``</think>`<tool>ok</tool>") == source + "```ok"
