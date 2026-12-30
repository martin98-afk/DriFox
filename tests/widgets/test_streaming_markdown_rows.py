"""逐包对照完整 Markdown 管线，包含跨行、半行、内容回退与真实 Servo 页面。"""

import pytest

from plugins.qt_frontend.widgets import card_viewers
from plugins.qt_frontend.widgets.card_render_core import _render_inline_tail_uncached
from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.perf.test_servo_stream_cadence import stream_card  # noqa: F401
from tests.widgets.test_v2_stream_reveal_slice import _make_viewer

HEADER = "| 参数 | 默认 | 说明 |\n|:---|---:|:---:|\n"


@pytest.mark.parametrize("kind", ["table", "list", "code_table", "code_list", "plus", "star", "ordered"])
def test_append_rows_converts_only_unsettled_lines(qapp, monkeypatch, kind):
    viewer = _make_viewer(monkeypatch, [])
    sizes = []
    render = card_viewers._render_inline_tail

    def trace(text, **kwargs):
        sizes.append(len(text))
        return render(text, **kwargs)

    monkeypatch.setattr(card_viewers, "_render_inline_tail", trace)
    table = HEADER + "".join(f"| 选项{i} | 0.1 | **动态值** 🌿 |\n" for i in range(90))
    items = "".join(f"- **测试** {i}. 需要检查这段文字的渲染速度。\n" for i in range(90))
    if kind == "code_table":
        table = table.replace("0.1", "`a|b`")
    if kind in {"code_list", "plus", "star"}:
        marker = {"plus": "+", "star": "*"}.get(kind, "-")
        items = items.replace("- **测试**", f"{marker} **测试** `config.py`")
    if kind == "ordered":
        items = "".join(f"{i}. **步骤** `config_{i}`，回归测试🌿。\n" for i in range(125))
    source = table if kind.endswith("table") else items
    for end in range(80, len(source) + 80, 80):
        part = source[:end]
        assert viewer._v2_live_tail_html(part, False) == _render_inline_tail_uncached(part)
    assert sum(sizes) < 5 * len(source)
    for extra in ("", "正文", "\n\n下一段", "\n    - 嵌套", "<think>隐藏", "| [文档](https://example.org) |", "-"):
        part = source + extra
        assert viewer._v2_live_tail_html(part, False) == _render_inline_tail_uncached(part)
    rewritten = source.replace("动态值", "不同值").replace("测试", "回退")
    assert viewer._v2_live_tail_html(rewritten, False) == _render_inline_tail_uncached(rewritten)
    viewer._v2_reset_live()
    assert not viewer.__dict__.get("_live_rows")


@pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo 宿主")
@pytest.mark.parametrize("kind", ["list", "table", "ordered"])
@pytest.mark.parametrize("intro", ["", "### 参数说明\n\n"], ids=["plain", "heading"])
def test_inline_code_row_layout_matches_full_replacement(qtbot, stream_card, kind, intro):  # noqa: F811
    import json

    card, js = stream_card
    table = kind == "table"
    prefix = HEADER if table else ""
    rows = [f"| `flag_{i}` | 0.1 | **可选** `a|b` |\n" if table else f"* 选项 `flag_{i}` **说明**\n" for i in range(40)]
    if kind == "ordered":
        rows = [f"{i + 1}. 选项 `flag_{i}` **说明**\n" for i in range(40)]
    first = intro + prefix + "".join(rows)
    card.append_text(first)
    qtbot.waitUntil(
        lambda: js("!!document.querySelector('.v2-live-text code') && !window._v2tw.buf.length") is True,
        timeout=8000,
    )
    tail = "| `flag_40` | 0.2 | `a|b` |" if table else "* 选项 `flag_40` **说明**"
    if kind == "ordered":
        tail = "41. 选项 `flag_40` **说明**"
    batches = [_render_inline_tail_uncached(first + extra) for extra in ("", tail[:8], tail)]
    result = js(
        """(([kind, batches]) => {
            const live = document.querySelector('.v2-live-text');
            const key = live.closest('[data-block-key]').getAttribute('data-block-key');
            function draw(html, reuse) {
                window._v2LiveTailHtml('content-placeholder', key, html, false, reuse ? kind : null);
                if (!reuse && kind === 'table') window._wrapTablesIn([live]);
                const box = live.getBoundingClientRect();
                return [box.height, ...Array.from(live.querySelectorAll('li,tr,code'), el => {
                    const r = el.getBoundingClientRect();
                    return [el.textContent, r.left-box.left, r.top-box.top, r.width, r.height];
                })];
            }
            const baseline = batches.map(html => draw(html, false));
            draw(batches[0], true);
            const first = live.querySelector('code');
            const matches = batches.every((html, i) =>
                JSON.stringify(draw(html, true)) === JSON.stringify(baseline[i]));
            return [matches, first === live.querySelector('code'), live.querySelectorAll('code').length];
        })("""
        + json.dumps([kind, batches], ensure_ascii=False)
        + ")"
    )
    assert result == [True, True, 82 if table else 41]


@pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo 宿主")
@pytest.mark.parametrize("intro", ["", "数据如下：\n\n"], ids=["plain", "intro"])
def test_growing_table_retains_visible_rows_and_replaces_partial_row(qtbot, stream_card, intro):  # noqa: F811
    card, js = stream_card
    card.append_text(intro + HEADER + "".join(f"| 选项{i} | 0.1 | **动态值** |\n" for i in range(50)) + "| 还")
    count = "document.querySelectorAll('.v2-live-text tbody tr').length"
    qtbot.waitUntil(lambda: js(count) == 51, timeout=8000)
    js("window.savedFirst = document.querySelector('.v2-live-text tbody tr')")
    card.append_text("在输入 | 0.2 | **已齐** |\n| 尾行 | 0.3 | 完")
    qtbot.waitUntil(lambda: js(count) == 52)
    assert js("savedFirst.isConnected && savedFirst === document.querySelector('.v2-live-text tbody tr')")
    assert js("document.querySelector('tbody tr:nth-child(51) strong').textContent") == "已齐"
    card.append_text("整 |")
    qtbot.waitUntil(lambda: js("document.querySelector('tbody tr:last-child td:last-child')?.textContent") == "完整")
    assert js("document.querySelectorAll('.v2-live-text table').length") == 1
    card.finish_streaming()
    qtbot.waitUntil(
        lambda: (
            js("document.querySelectorAll('tbody tr').length === 52 && !document.querySelector('.v2-live-text')")
            is True
        )
    )
    assert js("document.querySelector('tbody tr:last-child td:last-child').textContent") == "完整"
    js("delete window.savedFirst")


@pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo 宿主")
def test_growing_list_preserves_rows_and_drains_new_text(qtbot, stream_card):  # noqa: F811
    card, js = stream_card
    card.append_text("".join(f"- **检查** {i} 项描述\n" for i in range(60)) + "- 仍在")
    count = "document.querySelectorAll('.v2-live-text > ul > li').length"
    qtbot.waitUntil(lambda: js(f"{count} === 61 && !window._v2tw.buf.length") is True, timeout=8000)
    js("window.savedItem = document.querySelector('.v2-live-text li')")
    card.append_text("输入\n- 第二批" + "内容" * 140)
    qtbot.waitUntil(lambda: js(count) == 62)
    assert js("savedItem.isConnected && savedItem === document.querySelector('.v2-live-text li')")
    card.append_text("已齐\n- 结")
    qtbot.waitUntil(lambda: js(count) == 63)
    card.append_text("束")
    qtbot.waitUntil(lambda: js("document.querySelector('.v2-live-text > ul > li:last-child')?.textContent") == "结束")
    assert js("document.querySelector('.v2-live-text li:nth-child(61)').textContent") == "仍在输入"
    assert (
        js("document.querySelector('.v2-live-text li:nth-child(62)').textContent") == "第二批" + "内容" * 140 + "已齐"
    )
    assert not js("window._v2tw.buf.length")
    js("delete window.savedItem")
    card.finish_streaming()
    qtbot.waitUntil(
        lambda: (
            js("document.querySelectorAll('ul > li').length === 63 && !document.querySelector('.v2-live-text')") is True
        )
    )


@pytest.mark.parametrize("compact", [False, True])
def test_ordered_list_split_markers_and_nested_rewrite(qapp, compact):
    from plugins.qt_frontend.widgets.render.live_rows import render_rows

    source = "".join(f"1. **步骤** {i}. 需要移动到 `config.py`。\n" for i in range(99))
    state = None
    for extra in ("", "1", "10", "100", "100.", "100. ", "100. 内容", "100. 内容\n1. 另一项"):
        part = source + extra
        html, state = render_rows(part, compact, state, _render_inline_tail_uncached)
        assert html == _render_inline_tail_uncached(part, compact)
        assert state and state.numbered_items >= 98
    for extra in ("\n    1. 嵌套", "\n1. 1. 嵌套", "\n2. [文档](https://example.org)", "\n<think>隐藏"):
        updated = part + extra
        html, fallback = render_rows(updated, compact, state, _render_inline_tail_uncached)
        assert html == _render_inline_tail_uncached(updated, compact)
        assert fallback is None


@pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo 宿主")
def test_growing_ordered_list_preserves_numbers(qtbot, stream_card):  # noqa: F811
    card, js = stream_card
    card.append_text("### 操作步骤\n\n" + "".join(f"1. **步骤** 第{i}项操作\n" for i in range(1, 100)) + "100")
    selector = ".v2-live-text > ol > li"
    count = f"document.querySelectorAll('{selector}').length"
    qtbot.waitUntil(lambda: js(f"{count} === 99 && !window._v2tw.buf.length") is True, timeout=8000)
    js(
        f"window.savedItem = document.querySelector('{selector}');"
        "window.savedHeading = document.querySelector('.v2-live-text h3')"
    )
    card.append_text(". **确认** 第100项操作")
    qtbot.waitUntil(lambda: js(f"{count} === 100 && !window._v2tw.buf.length") is True)
    card.append_text("\n1. 第101项操作")
    qtbot.waitUntil(lambda: js(f"{count} === 101 && !window._v2tw.buf.length") is True)
    assert js(f"savedItem.isConnected && savedItem === document.querySelector('{selector}')")
    assert js("savedHeading.isConnected && savedHeading.textContent === '操作步骤'")
    assert js(f"document.querySelector('{selector}:last-child').textContent") == "第101项操作"
    numbers = "Array.from(document.querySelectorAll('ol > li'), el => +el.getAttribute('data-n'))"
    assert js(numbers) == list(range(1, 102))
    js("delete window.savedItem; delete window.savedHeading")
    card.finish_streaming()
    qtbot.waitUntil(lambda: js("!document.querySelector('.v2-live-text') && !!document.querySelector('ol')") is True)
    assert js(numbers) == list(range(1, 102))


@pytest.mark.parametrize("start, rest", [("100", ". "), ("100.", " "), ("-", " ")])
@pytest.mark.parametrize("length", [4, 99])
def test_split_item_marker_updates_without_waiting_for_next_line(qapp, monkeypatch, start, rest, length):
    marker = "-" if start == "-" else "1."
    text = "".join(f"{marker} 上一项{i}内容\n" for i in range(length)) + f"{marker} 末\n" + start
    blocks = [{"type": "text", "text": text}]
    viewer = _make_viewer(monkeypatch, blocks)
    assert viewer._perform_update_v2()
    viewer._page.js_calls.clear()
    viewer._needs_full_render = False
    blocks[0]["text"] += rest + "新条目"
    assert viewer._perform_update_v2()
    assert "_v2LiveTailHtml(" in "".join(viewer._page.js_calls)
