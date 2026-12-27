"""选模浮层。数据准备与 Servo 内部操作分开采样，包含布局读取。"""

from statistics import median
from time import perf_counter

import pytest

from plugins.qt_frontend.widgets.cards.settings.model_selector_card import ModelSelectorCardContent
from plugins.qt_frontend.widgets.servo_view import servo_host_path

pytestmark = pytest.mark.perf


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_large_picker(qtbot):
    picker = ModelSelectorCardContent()
    qtbot.addWidget(picker)
    picker.resize(562, 450)
    rows = [(f"本地 {i}", [f"demo-model-{n:03}" for n in range(160)], i == 2) for i in range(4)]
    times = []
    for _ in range(6):
        started = perf_counter()
        picker.set_providers_data(rows, "本地 2", "demo-model-133")
        times.append(1000 * (perf_counter() - started))
    print(f"选模数据准备 640 行 首次 {times[0]:.2f} ms  重复中位 {median(times[1:]):.2f} ms")
    picker.show()
    qtbot.waitUntil(lambda: picker._ready and picker._web_height > 0, timeout=15000)

    def js(script):
        results = []
        picker._view.runJavaScript(script, results.append)
        qtbot.waitUntil(lambda: bool(results), timeout=15000)
        return results[0]

    assert js("visible.length") == 640
    script = """(() => {
        const timings = [];
        for (const q of ['1','13','133','','本地 2','xyz','']) {
            const start = performance.now();
            input.value = q;
            input.oninput();
            list.getBoundingClientRect();
            timings.push(performance.now() - start);
        }
        return timings;
    })()"""
    samples = [js(script) for _ in range(5)]
    timings = [round(median(series), 2) for series in zip(*samples)]
    mounted = js("list.querySelectorAll('.model').length")
    print("Servo 筛选 ms", timings, "已挂载行数", mounted)
    assert 0 < mounted < 80
    assert js("visible.length") == 640
    picker.hide()
    picker._release()
