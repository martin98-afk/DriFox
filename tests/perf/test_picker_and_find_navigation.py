"""用实际 Servo 页面交替操作，计时包含当前布局，排除 pytest 轮询间隔。"""

from statistics import median

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path

pytestmark = [pytest.mark.perf, pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")]


def _measure(qtbot, view, action):
    times = []
    for _ in range(14):
        result = []
        view.runJavaScript(
            "(()=>{const t=performance.now();" + action + ";return performance.now()-t})()", result.append
        )
        qtbot.waitUntil(lambda: bool(result), timeout=10000)
        assert isinstance(result[0], (float, int))
        times.append(result[0])
    return f"中位 {median(times[2:]):.2f} ms  最慢 {max(times[2:]):.2f} ms"


def test_revisit_reply(qtbot):
    from plugins.qt_frontend.widgets.message_search import search_highlight_script
    from plugins.qt_frontend.widgets.plugin_webview import WebView

    view = WebView()
    qtbot.addWidget(view)
    view.resize(680, 480)
    view.show()
    with qtbot.waitSignal(view.loadFinished, timeout=15000):
        view.setHtml('<!doctype html><meta charset="utf-8"><p>' + "条目 <b>结果</b> " * 1200 + "</p>")
    # 切换到另一张卡片时当前卡取消活跃高亮，返回时再定位。
    action = (
        search_highlight_script("结果", -1)
        + ";if ("
        + search_highlight_script("结果", 0)
        + "===null) throw Error('未定位'); void document.body.offsetHeight"
    )
    print("切出再返回同一条回复", _measure(qtbot, view.page(), action))


def test_picker_roundtrip(qtbot):
    from plugins.qt_frontend.widgets.cards.settings.model_selector_card import ModelSelectorCardContent

    picker = ModelSelectorCardContent()
    qtbot.addWidget(picker)
    picker.resize(562, 450)
    picker.set_providers_data(
        [(p, [f"model-{i:03}" for i in range(200)], True) for p in ("甲", "乙", "丙")], "乙", "model-166"
    )
    picker.show()
    qtbot.waitUntil(lambda: picker._ready and picker._web_height > 0, timeout=10000)
    try:
        for name, action in (
            (
                "逐键筛选再清空",
                """
                for (const q of ['1','16','166','']) {
                    input.value = q;
                    input.oninput();
                    void list.offsetHeight;
                }
                if (visible.length !== 600) throw Error('未还原');
            """,
            ),
            (
                "首屏和末屏往返",
                """
                for (const item of [visible[599],visible[0]]) {
                    point(item);
                    if (!item.node || !item.node.offsetHeight) throw Error('行未挂载');
                }
            """,
            ),
        ):
            print(name, _measure(qtbot, picker._view, action))
    finally:
        picker.hide()
        picker._release()
