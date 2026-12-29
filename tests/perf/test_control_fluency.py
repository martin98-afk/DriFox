"""反复刷新配置、侧栏连续移入移出和长消息搜索的离屏实测。"""

from statistics import median
from time import perf_counter_ns

import pytest
from PyQt5.QtCore import QEvent, QTimer
from PyQt5.QtWidgets import QWidget

from tests.widgets.test_message_search import search_page  # noqa: F401

pytestmark = pytest.mark.perf


def _sample(label, action, qapp):
    samples = []
    for _ in range(23):
        start = perf_counter_ns()
        action()
        samples.append((perf_counter_ns() - start) / 1e6)
        qapp.processEvents()
    print(f"{label} P50 {median(samples[3:]):.3f} ms  P95 {sorted(samples[3:])[-2]:.3f} ms")


def test_update_controls(qtbot, qapp):
    from plugins.qt_frontend.qt.controls import ComboBox, LineEdit, PrimaryPushButton, SpinBox, refresh_field_styles

    host = QWidget()
    qtbot.addWidget(host)
    buttons = [PrimaryPushButton("保存", host) for _ in range(60)]
    fields = [kind(host) for _ in range(80) for kind in (ComboBox, LineEdit, SpinBox)]
    _sample("240 个输入控件样式同步", lambda: refresh_field_styles(host), qapp)
    _sample("60 个主操作按钮样式同步", lambda: [b._sync_style() for b in buttons], qapp)
    assert all(field.styleSheet() for field in fields)


def test_hover_sweep(qtbot, qapp):
    from plugins.qt_frontend.widgets.tab_panel import TabItem

    host = QWidget()
    qtbot.addWidget(host)
    items = [TabItem(f"会话 {i}", parent=host) for i in range(80)]
    print("80 行初始计时器数量", len(host.findChildren(QTimer)))
    host.show()
    qapp.processEvents()
    enter, leave = QEvent(QEvent.Enter), QEvent(QEvent.Leave)

    def sweep():
        for item in items:
            item.eventFilter(item._title_label, enter)
            item.eventFilter(item._title_label, leave)

    _sample("快速扫过 80 个标题", sweep, qapp)
    print("扫过后仍运行的计时器数量", sum(t.isActive() for t in host.findChildren(QTimer)))


def test_find_near_start(search_page):  # noqa: F811
    from plugins.qt_frontend.widgets.message_search import search_highlight_script

    load, js = search_page
    load("<p>" + "开头 <b>结果</b> " * 12000 + "</p>")
    highlight = search_highlight_script("结果", 0)
    clear = search_highlight_script("", -1)
    times = []
    for _ in range(7):
        result = js(
            "(()=>{const t=performance.now();const top="
            + highlight
            + ";return [top,performance.now()-t,document.querySelectorAll('mark,[data-dfx-find-whole]').length]})()"
        )
        assert result[0] is not None and result[2] == 256
        times.append(result[1])
        js(clear)
    print(f"1.2 万个加粗命中定位首项 中位 {median(times):.2f} ms 最慢 {max(times):.2f} ms")


def test_scene_first_interval_includes_action_only(qapp, monkeypatch):
    from benchmarks import bench_scene_fluency as bench

    monitor = bench.JankMonitor()
    ticks = iter((1.0, 1.075, 1.083, 1.091))
    with monkeypatch.context() as patch:
        patch.setattr(bench.time, "perf_counter", lambda: next(ticks))
        cpu = iter((0.2, 0.210, 0.212, 0.213))
        patch.setattr(bench.time, "thread_time", lambda: next(cpu))
        monitor.mark("切换")
        for _ in range(3):
            monitor._tick()
    result = monitor.result()
    assert result["first_gap_ms"] == result["frame_max_ms"] == 75
    assert result["long_tasks"] == 1
    assert result["ui_cpu_total_ms"] == 13
    assert result["ui_cpu_p95_ms"] == 10
    assert result["long_task_cpu_total_ms"] == result["long_task_cpu_max_ms"] == 10
    monitor.mark("下一场")
    assert monitor.result()["long_task_cpu_total_ms"] == monitor.result()["ui_cpu_total_ms"] == 0
