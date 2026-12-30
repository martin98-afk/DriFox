"""按固定包大小回放不断增长的表格和列表，统计主线程 Markdown 转换量与同步时间。"""

import json
from statistics import median
from time import perf_counter

import pytest

from plugins.qt_frontend.widgets import card_viewers
from plugins.qt_frontend.widgets.card_render_core import _render_inline_tail_uncached
from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.perf.test_servo_stream_cadence import stream_card  # noqa: F401
from tests.widgets.test_v2_stream_reveal_slice import _make_viewer

pytestmark = pytest.mark.perf


@pytest.mark.parametrize("kind", ["table", "list", "ordered", "heading"])
@pytest.mark.parametrize("incremental", [False, True], ids=["full", "incremental"])
def test_growing_rows(qapp, monkeypatch, kind, incremental):
    if not incremental:
        # 保持分包、切片、序列化和采样边界相同，只切换 Markdown 转换方式。
        def render_full(text, compact, previous, render):
            return render(text, compact=compact), None

        monkeypatch.setattr(card_viewers, "render_rows", render_full)

    if kind == "table":
        source = "| 参数 | 默认 | 说明 |\n|---|---|---|\n" + "".join(
            f"| 参数{i} | 0.1 | **动态值** |\n" for i in range(420)
        )
    elif kind in {"ordered", "heading"}:
        source = "".join(f"{i + 1}. **测试** `config_{i}`，需要检查这段文字的渲染速度。\n" for i in range(390))
    else:
        source = "".join(f"- **测试** {i}. 需要检查这段文字的渲染速度。\n" for i in range(390))
    if kind == "heading":
        source = "### 参数说明\n\n" + source
    blocks = [{"type": "text", "text": ""}]
    viewer = _make_viewer(monkeypatch, blocks)
    sizes = []
    render = card_viewers._render_inline_tail

    def trace(text, **kwargs):
        sizes.append(len(text))
        return render(text, **kwargs)

    monkeypatch.setattr(card_viewers, "_render_inline_tail", trace)
    samples = []
    for end in range(120, len(source) + 120, 120):
        blocks[0]["text"] = source[:end]
        start = perf_counter()
        assert viewer._perform_update_v2()
        samples.append((perf_counter() - start) * 1000)
    assert viewer._v2_live_sent == source
    if incremental:
        assert sum(sizes) < 5 * len(source)
    mode = "增量" if incremental else "全文"
    print(
        f"{mode} {kind} 转换 {sum(sizes)} 字，合计 {sum(samples):.2f} ms，"
        f"末 40 包中位 {median(samples[-40:]):.3f} ms，全程 P95 {sorted(samples)[int(0.95 * len(samples))]:.3f} ms"
    )


@pytest.mark.parametrize("kind", ["table", "list", "ordered"])
@pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo 宿主")
def test_append_rows_servo_layout(qtbot, stream_card, kind):  # noqa: F811
    """在同一张消息卡里交错测全替换与行复用，读 offsetHeight 强制排版。"""
    card, js = stream_card
    table = kind == "table"
    header = "| 参数 | 默认 | 说明 |\n|---|---|---|\n" if table else ""
    rows = [f"| 参数{i} | 0.1 | **动态值** |\n" if table else f"- **描述** 条目{i} 的内容\n" for i in range(110)]
    if kind == "ordered":
        rows = [f"{i + 1}. **描述** 条目{i} 的内容\n" for i in range(110)]
    selector = {"table": "tbody > tr", "list": "ul > li", "ordered": "ol > li"}[kind]
    card.append_text(header + "".join(rows[:100]))
    qtbot.waitUntil(
        lambda: (
            js(f"document.querySelectorAll('.v2-live-text {selector}').length === 100 && !window._v2tw.buf.length")
            is True
        ),
        timeout=8000,
    )
    batches = [_render_inline_tail_uncached(header + "".join(rows[:end])) for end in range(100, 111)]
    times = {False: [], True: []}
    # 每组第一个样本重置为 100 行，不计入追加耗时。关闭逐字动画，只测 DOM 更新和排版。
    for reuse in (False, True, True, False):
        for index, html in enumerate(batches):
            result = js(
                """(([html, kind, selector]) => {
                    const start = performance.now();
                    const live = document.querySelector('.v2-live-text');
                    const key = live.closest('[data-block-key]').getAttribute('data-block-key');
                    window._v2LiveTailHtml('content-placeholder', key, html, false, kind);
                    if (!kind && html.startsWith('<table>')) window._wrapTablesIn([live]);
                    void live.offsetHeight;
                    return [performance.now()-start, live.querySelectorAll(selector).length];
                })("""
                + json.dumps([html, kind if reuse else None, selector], ensure_ascii=False)
                + ")"
            )
            assert result[1] == 100 + index
            if index:
                times[reuse].append(result[0])
    print(f"{kind} Servo 含布局中位，整段 {median(times[False]):.2f} ms，复用 {median(times[True]):.2f} ms")
