"""工作台大目录连续搜索，在本地页面内同步读取最终布局。"""

from statistics import median

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from plugins.qt_frontend.widgets.workbench_start_page import WorkbenchStartPage

pytestmark = [pytest.mark.perf, pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")]


def test_catalog_filter_and_backspace(qtbot):
    page = WorkbenchStartPage()
    qtbot.addWidget(page)
    page.resize(420, 470)
    page.set_entries([dict(key=f"workbench:{i}", kind="workbench", id=str(i), title=f"工具 {i}") for i in range(600)])
    page.show()
    try:
        qtbot.waitUntil(lambda: page._ready and not page._push_pending, timeout=10000)
        results = []
        page._view.page().runJavaScript(
            """(() => {
                const input=document.getElementById('q');
                const samples=[];
                input.focus();
                for(let i=0;i<18;i++) {
                    const t=performance.now();
                    input.value=i%2?'工具 11':'工具';
                    input.dispatchEvent(new Event('input'));
                    const row=document.querySelector('.pop-item.sel');
                    if (!row.offsetHeight || row.title!==(i%2?'工具 11':'工具 0')) return null;
                    samples.push(performance.now()-t);
                }
                return samples;
            })()""",
            results.append,
        )
        qtbot.waitUntil(lambda: bool(results), timeout=20000)
        assert results[0] and len(results[0]) == 18
        print(f"600 项工作台筛选和退格 中位 {median(results[0][2:]):.2f} ms  最慢 {max(results[0][2:]):.2f} ms")
    finally:
        page.hide()
        page._release_view()


def test_medium_picker_search(qtbot):
    from plugins.qt_frontend.widgets.cards.settings.model_selector_card import ModelSelectorCardContent

    picker = ModelSelectorCardContent()
    qtbot.addWidget(picker)
    picker.resize(562, 450)
    picker.set_providers_data([("示例", [f"model-{i:03}" for i in range(80)], True)], "示例", "model-060")
    picker.show()
    try:
        qtbot.waitUntil(lambda: picker._ready and picker._web_height > 0, timeout=10000)
        results = []
        picker._view.runJavaScript(
            """(() => {
                const samples=[];
                for(let i=0;i<18;i++) {
                    const t=performance.now();
                    input.value=i%2?'model-01':'';
                    input.oninput();
                    if (!visible[0].node.offsetHeight || visible.length!==(i%2?10:80)) return null;
                    samples.push(performance.now()-t);
                }
                return samples;
            })()""",
            results.append,
        )
        qtbot.waitUntil(lambda: bool(results), timeout=20000)
        assert results[0] and len(results[0]) == 18
        print(f"80 个模型筛选和退格 中位 {median(results[0][2:]):.2f} ms  最慢 {max(results[0][2:]):.2f} ms")
    finally:
        picker.hide()
        picker._release()
