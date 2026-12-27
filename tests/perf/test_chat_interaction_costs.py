"""真实 Servo 选模文档、流式混合文本和边缘刻度的局部开销。"""

from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import QEvent

pytestmark = pytest.mark.perf


def test_stream_fenced_text(qapp, monkeypatch):
    from plugins.qt_frontend.widgets import card_render_core
    from benchmarks.bench_scene_fluency import _long_md
    from tests.widgets.test_v2_stream_reveal_slice import _make_viewer

    blocks = [{"type": "text", "text": ""}]
    viewer = _make_viewer(monkeypatch, blocks)
    scan = card_render_core._scan_chart_fences
    scanned = 0

    def instrument(text):
        nonlocal scanned
        scanned += len(text)
        return scan(text)

    monkeypatch.setattr(card_render_core, "_scan_chart_fences", instrument)
    text = _long_md(96000)
    samples = []
    for end in range(120, len(text) + 1, 120):
        blocks[0]["text"] = text[:end]
        start = perf_counter()
        assert viewer._perform_update_v2()
        samples.append((perf_counter() - start) * 1000)
    print(f"围栏扫描 {scanned} 字符，800 次更新共 {sum(samples):.1f} ms，末 200 次中位 {median(samples[-200:]):.3f} ms")
    assert viewer._v2_live_formalized_len > 95000


def test_unrelated_edge_events(qapp, qtbot):
    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.widgets.edge_navigator import EdgeNavigator

    parent = QWidget()
    qtbot.addWidget(parent)
    edge = EdgeNavigator(parent)
    event = QEvent(QEvent.Paint)
    start = perf_counter()
    for _ in range(50000):
        edge.eventFilter(parent, event)
    print(f"刻度过滤 50000 次绘制事件 {(perf_counter() - start) * 1000:.1f} ms")


def test_model_picker_search(qtbot):
    from plugins.qt_frontend.widgets.cards.settings.model_selector_card import ModelSelectorCardContent
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    if servo_host_path() is None:
        pytest.skip("需要本地 Servo 宿主")
    card = ModelSelectorCardContent()
    qtbot.addWidget(card)
    card.resize(760, 470)
    providers = [(f"平台-{p}", [f"chat-{i:03d}" for i in range(200)], True) for p in range(3)]
    card.set_providers_data(providers, "平台-2", "chat-191")
    card.show()
    qtbot.waitUntil(lambda: card._ready and card._web_height > 0, timeout=15000)

    def js(script):
        results = []
        card._view.runJavaScript(script, results.append)
        qtbot.waitUntil(lambda: bool(results), timeout=20000)
        return results[0]

    for query in ("chat-", "chat-1", "chat-19", ""):
        samples = []
        for _ in range(8):
            duration = js(
                "(()=>{const t=performance.now();input.value="
                + repr(query)
                + ";input.oninput();void list.offsetHeight;return performance.now()-t})()"
            )
            samples.append(duration)
        print(f"600 模型列表 {query!r} 首次 {samples[0]:.1f} ms，重复查询中位 {median(samples[1:]):.3f} ms")
    assert js("visible.length") == 600


@pytest.mark.parametrize(
    ("html", "query", "start"),
    [("条目 <b>结果</b> " * 1200, "结果", 0), ("🐾 log " * 10000, "log", 9976)],
    ids=["inline", "long-text-node"],
)
def test_repeat_find_in_detailed_reply(qtbot, html, query, start):
    from plugins.qt_frontend.widgets.message_search import search_highlight_script
    from plugins.qt_frontend.widgets.plugin_webview import WebView
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    if servo_host_path() is None:
        pytest.skip("需要本地 Servo 宿主")
    view = WebView()
    qtbot.addWidget(view)
    view.resize(680, 480)
    view.show()
    with qtbot.waitSignal(view.loadFinished, timeout=15000):
        view.setHtml('<!doctype html><meta charset="utf-8"><p>' + html + "</p>")
    samples = []
    for i in range(24):
        script = search_highlight_script(query, start + i)
        results = []
        view.page().runJavaScript(
            "(()=>{const t=performance.now();const top=" + script + ";return [top,performance.now()-t]})()",
            results.append,
        )
        qtbot.waitUntil(lambda: bool(results), timeout=15000)
        assert results[0][0] is not None
        samples.append(results[0][1])
    print(f"{html.count(query)} 个匹配 首次 {samples[0]:.1f} ms  连续定位中位 {median(samples[1:]):.3f} ms")
    result = []
    clear = search_highlight_script("", -1)
    view.page().runJavaScript(
        "(()=>{const t=performance.now();"
        + clear
        + ";return [performance.now()-t,document.querySelectorAll('mark').length]})()",
        result.append,
    )
    qtbot.waitUntil(lambda: bool(result), timeout=15000)
    assert result[0][1] == 0
    print(f"{html.count(query)} 个匹配 清除标记脚本 {result[0][0]:.2f} ms")


def test_repeat_find_in_user_text(qtbot):
    from types import SimpleNamespace

    from PyQt5.QtWidgets import QTextEdit

    from plugins.qt_frontend.widgets.message_card import MessageCard

    edit = QTextEdit()
    qtbot.addWidget(edit)
    edit.setPlainText("🐾 log " * 50000)
    card = SimpleNamespace(role="user", viewer=SimpleNamespace(text_edit=edit))
    samples = []
    for i in range(25):
        start = perf_counter()
        assert MessageCard.apply_search_highlight(card, "log", scroll=True, occurrence_index=49000 + i) == 50000
        samples.append((perf_counter() - start) * 1000)
    print(f"5 万处用户消息匹配 首次 {samples[0]:.1f} ms  连续定位中位 {median(samples[1:]):.3f} ms")
    assert edit.textCursor().position() == 49024 * 7 + 6
