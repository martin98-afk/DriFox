"""Qt 离屏实绘。使用合成监控记录，排除宿主查询成本。"""

from statistics import median
from time import perf_counter_ns

import pytest

from plugins.qt_frontend.widgets.cards.settings.plugin_runtime_monitor import PluginRuntimeMonitor
from plugins.qt_frontend.widgets.stop_button import SendStopButton

pytestmark = pytest.mark.perf


def _sample(title, action):
    times = []
    for i in range(35):
        start = perf_counter_ns()
        action(i)
        times.append((perf_counter_ns() - start) / 1e6)
    print(f"{title} P50 {median(times[5:]):.3f} ms  P95 {sorted(times[5:])[-2]:.3f} ms")


def test_send_button(qtbot):
    button = SendStopButton()
    qtbot.addWidget(button)
    button.show()

    def frames(i):
        for _ in range(40):
            if button.is_stop_mode():
                button._advance()
            button.grab()

    _sample("40 次发送按钮重绘", frames)
    button.set_stop_mode()
    qtbot.wait(210)
    _sample("40 次停止按钮重绘", frames)


def test_monitor_refresh(qtbot, monkeypatch, qapp):
    view = PluginRuntimeMonitor()
    qtbot.addWidget(view)
    monkeypatch.setattr(view, "refresh", lambda: None)
    monkeypatch.setattr(view, "_refresh_detail", lambda: None)
    view.resize(1050, 670)
    view.show()
    rows = [
        dict(
            name=f"demo-{i}",
            title=f"示例插件 {i}",
            state="active",
            services=3,
            resources=2,
            waiting=0,
            binding_errors=0,
            max_ms=0.1,
            errors=0,
            attention=False,
        )
        for i in range(30)
    ]
    view._set_rows(rows)
    qapp.processEvents()

    def change(i):
        view._set_rows([dict(rows[0], resources=i), *rows[1:]])

    _sample("监控单行变化", change)
    _sample("监控表格整屏抓图", lambda i: view._table.grab())
    assert view._table.item(0, 3).text() == "34"
