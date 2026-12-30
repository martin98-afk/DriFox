"""大项目列表首次筛选与连续输入分开计时，包含结果列表的实际绘制。"""

from statistics import median
from time import perf_counter_ns, thread_time_ns

import pytest

from plugins.qt_frontend.widgets.project_tray import ProjectTray, _ProjectMenu


@pytest.mark.perf
def test_choice_narrowing(qtbot, qapp):
    names = [f"feature/{i:05d}" for i in range(30000)]
    tray = ProjectTray(names[0], lambda: names, None)
    qtbot.addWidget(tray)
    tray.show()
    menu = _ProjectMenu(tray)
    menu.show()
    qapp.processEvents()
    samples = {"首轮": [], "后续三键": [], "清空": []}
    for _ in range(14):
        for label, queries in (("首轮", ["299"]), ("后续三键", ["2999", "29999", "299990"]), ("清空", [""])):
            start = perf_counter_ns(), thread_time_ns()
            for query in queries:
                menu.search.setText(query)
                qapp.processEvents()
                assert not menu.grab().isNull()
                if query == "29999":
                    assert menu.projects.currentRow() == 29999
            samples[label].append(((perf_counter_ns() - start[0]) / 1e6, (thread_time_ns() - start[1]) / 1e6))
        assert menu.projects.currentRow() == 0
    for label, values in samples.items():
        elapsed, cpu = zip(*values[2:])
        print(f"三万项目 {label} 中位 {median(elapsed):.3f} ms  主线程 CPU {median(cpu):.3f} ms")
    menu.close()
