"""逐包对照完整 Markdown 管线，包含跨行、半行、内容回退与真实 Servo 页面。"""

import pytest

from plugins.qt_frontend.widgets import card_viewers
from plugins.qt_frontend.widgets.card_render_core import _render_inline_tail_uncached
from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.perf.test_servo_stream_cadence import stream_card  # noqa: F401
from tests.widgets.test_v2_stream_reveal_slice import _make_viewer

HEADER = "| 参数 | 默认 | 说明 |\n|:---|---:|:---:|\n"


@pytest.mark.parametrize("kind", ["table", "list"])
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
    source = table if kind == "table" else items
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
def test_growing_table_retains_visible_rows_and_replaces_partial_row(qtbot, stream_card):  # noqa: F811
    card, js = stream_card
    card.append_text(HEADER + "".join(f"| 选项{i} | 0.1 | **动态值** |\n" for i in range(50)) + "| 还")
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
