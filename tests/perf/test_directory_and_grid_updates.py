"""目录监听到批量变化后的定位，以及工作台修改偏好再返回的成本。"""

from importlib import import_module
from statistics import median
from time import perf_counter

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from plugins.qt_frontend.widgets.workbench_start_page import WorkbenchStartPage

pytestmark = pytest.mark.perf


def test_directory_change_and_navigation(qapp, tmp_path):
    cards = import_module("plugins.file-tree.ui.cards")
    model = cards.FileTreeModel()
    entries = [cards._DirEntry(f"dir{i:05}", str(tmp_path / f"dir{i:05}"), True) for i in range(12000)]
    extra = [cards._DirEntry(f"a{i:04}", str(tmp_path / f"a{i:04}"), True) for i in range(200)]
    model.set_project(str(tmp_path), entries)
    nodes = [model.find_node(entry.path) for entry in entries[-256:]]
    unchanged, changed = [], []
    for i in range(10):
        current = entries if i % 2 else extra + entries
        start = perf_counter()
        model.refresh_root(current)
        for offset, node in enumerate(reversed(nodes), 1):
            assert model._index_for_node(node).row() == len(current) - offset
        changed.append((perf_counter() - start) * 1000)
        start = perf_counter()
        model.refresh_root(current)
        unchanged.append((perf_counter() - start) * 1000)
    print(f"目录未变刷新 {median(unchanged):.3f} ms，头部增删后定位 256 个目录 {median(changed):.3f} ms")


@pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo 宿主")
def test_manager_return_to_grid(qtbot):
    page = WorkbenchStartPage()
    qtbot.addWidget(page)
    page.resize(480, 640)
    page.set_entries([dict(key=f"workbench:{i}", kind="workbench", id=str(i), title=f"工具 {i}") for i in range(240)])
    page.show()
    try:
        qtbot.waitUntil(lambda: page._ready and not page._push_pending, timeout=10000)
        results = []
        page._view.page().runJavaScript(
            """(() => {
                const grid = document.getElementById('grid'), times = [];
                for (let i=0; i<14; i++) {
                    document.getElementById('manageBtn').click();
                    document.querySelector('#mgrList .eye').click();
                    grid.getBoundingClientRect();
                    const t = performance.now();
                    document.getElementById('mgrDone').click();
                    grid.getBoundingClientRect();
                    times.push(performance.now()-t);
                    if (grid.children.length !== (i%2 ? 240 : 239)) return [];
                }
                return times;
            })()""",
            results.append,
        )
        qtbot.waitUntil(lambda: bool(results), timeout=20000)
        assert len(results[0]) == 14
        print(f"管理后回到 240 项网格含布局 {median(results[0][2:]):.3f} ms")
    finally:
        page.hide()
        page._release_view()
