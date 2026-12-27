"""复现内嵌任务卡在长清单中连续收到进度更新的开销。"""

from importlib import import_module
from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtWidgets import QVBoxLayout, QWidget

module = import_module("plugins.system-core.ui.todo_panel")
pytestmark = pytest.mark.perf


@pytest.mark.parametrize("expanded", [False, True])
def test_task_updates(qtbot, qapp, expanded):
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(640, 180)
    panel = module.InlineTodoPanel(host)
    QVBoxLayout(host).addWidget(panel)
    panel.set_tabbed(True)
    rows = [dict(content=f"同步工作目录第 {index} 项配置", status="pending") for index in range(100)]
    host.show()
    qapp.processEvents()
    start = perf_counter()
    panel.update_todos(rows)
    qapp.processEvents()
    first = (perf_counter() - start) * 1000
    if expanded:
        panel._more.click()
        qtbot.waitUntil(lambda: panel._list_layout.count() == len(rows))
    costs = []
    for i in range(14):
        rows[i] = dict(rows[i], status="completed")
        rows[i + 1] = dict(rows[i + 1], status="in_progress")
        start = perf_counter()
        panel.update_todos(rows)
        qapp.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        costs.append((perf_counter() - start) * 1000)
        assert panel._tab_count == f"{i + 1}/100"
        assert panel._running_layout.count() == 1
        assert panel._list_layout.itemAt(0).widget().property("status") == "completed"
    print(
        f"100 项任务{'展开' if expanded else '折叠'} 首次渲染 {first:.2f} ms  "
        f"状态更新中位 {median(costs[2:]):.2f} ms  最慢 {max(costs):.2f} ms"
    )
