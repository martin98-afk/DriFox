"""离屏交互延迟。测到实际派发或网页确认版本，不推算屏幕帧率。"""

from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import QEventLoop, QTimer

from plugins.qt_frontend.utils.motion import Animations
from plugins.qt_frontend.widgets.cards.settings.model_selector_card import ModelSelectorCardContent
from plugins.qt_frontend.widgets.servo_view import servo_host_path
from plugins.qt_frontend.widgets.tab_manager_window import CHAT_TAB_ID, TabManagerWindow

pytestmark = pytest.mark.perf


def test_chat_tab_dispatch(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    monkeypatch.setattr(TabManagerWindow, "_instance", None)
    tm = TabManagerWindow.create_instance()
    qtbot.addWidget(tm)
    tm.complete_construction()
    tm.resize(1152, 760)
    tm.titleBar.add_tab("probe", "预览", closable=True)
    tm.show()
    qtbot.waitExposed(tm)
    qtbot.wait(300)
    show = tm._show_conversation_view
    times = []

    def dispatch():
        times.append(1000 * (perf_counter() - start))
        show()

    monkeypatch.setattr(tm, "_show_conversation_view", dispatch)
    for i in range(8):
        tm.titleBar.set_active_tab("probe", animate=False)
        qtbot.wait(30)
        start = perf_counter()
        tm.titleBar._tabs[CHAT_TAB_ID].clicked.emit(CHAT_TAB_ID)
        qtbot.waitUntil(lambda: len(times) > i)
        qtbot.waitUntil(lambda: not tm.titleBar._indicator_ctl.running)
    assert len(times) == 8
    print(f"顶栏回到聊天，点击至开始处理  中位 {median(times):.2f} ms  最慢 {max(times):.2f} ms")


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_picker_selection_round_trip(qtbot):
    picker = ModelSelectorCardContent()
    qtbot.addWidget(picker)
    picker.resize(620, 460)
    rows = [("示例", [f"model-{i}" for i in range(500)], True)]
    picker.set_providers_data(rows, "示例", "model-13")
    picker.show()
    try:
        qtbot.waitUntil(lambda: picker._web_height > 0, timeout=15000)
        qtbot.wait(150)
        times = []
        for i in range(7):
            # 避免把 waitUntil 的轮询间隔计入确认时间。
            loop = QEventLoop()
            timeout = QTimer()
            timeout.setSingleShot(True)
            timeout.timeout.connect(loop.quit)
            result = []

            def done(value):
                result.append(value)
                loop.quit()

            timeout.start(5000)
            start = perf_counter()
            picker.set_providers_data(rows, "示例", "model-13" if i % 2 else "model-15")
            picker._view.runJavaScript("version", done)
            if not result:
                loop.exec_()
            times.append(1000 * (perf_counter() - start))
            timeout.stop()
            assert result == [picker._revision]
        print(f"500 个模型，切换选中项至网页确认  中位 {median(times[1:]):.2f} ms  最慢 {max(times[1:]):.2f} ms")
    finally:
        picker.hide()
        picker._release()


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_start_page_keyboard(qtbot):
    from plugins.qt_frontend.widgets.workbench_start_page import WorkbenchStartPage

    page = WorkbenchStartPage()
    qtbot.addWidget(page)
    page.resize(420, 470)
    page.set_entries([dict(key=f"workbench:{i}", kind="workbench", id=str(i), title=f"工具 {i}") for i in range(120)])
    page.show()
    try:
        qtbot.waitUntil(lambda: page._ready and not page._push_pending, timeout=10000)
        results = []
        page._view.page().runJavaScript(
            """(() => {
                const input = document.getElementById('q');
                input.focus();
                input.value = '工具';
                input.dispatchEvent(new Event('input'));
                const timings = [];
                for (let i=0; i<33; i++) {
                    const start=performance.now();
                    input.dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowDown'}));
                    document.querySelector('.pop-item.sel').getBoundingClientRect();
                    timings.push(performance.now()-start);
                }
                return [document.querySelector('.pop-item.sel').dataset.pick, timings];
            })()""",
            results.append,
        )
        qtbot.waitUntil(lambda: bool(results), timeout=15000)
        index, samples = results[0]
        assert index == "33"
        times = sorted(samples[1:])
        print(f"工作台 120 项搜索，方向键含布局  中位 {median(times):.2f} ms  P95 {times[30]:.2f} ms")
    finally:
        page.hide()
        page._release_view()
