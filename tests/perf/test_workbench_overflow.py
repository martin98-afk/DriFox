"""工作台菜单切换选中项和更新文档名，计入离屏首帧。"""

from statistics import median
from time import perf_counter_ns

import pytest
from PyQt5.QtCore import Qt

from tests.widgets.test_workbench_tab_drag import _make_panel

pytestmark = pytest.mark.perf


@pytest.mark.parametrize("rename", [True, False])
def test_reopen_tabs_menu(qapp, qtbot, rename):
    host, panel, _ = _make_panel()
    qtbot.addWidget(host)
    host.resize(740, 330)
    menu = panel._more_tabs_menu
    tabs = [(str(i), f"工作台文档 {i} · 预览") for i in range(500)]
    times = []
    for i in range(50):
        if rename:
            tabs[5] = ("5", str(i))
        start = perf_counter_ns()
        menu.set_tabs(tabs, i, lambda _: None)
        menu.resize(menu.sizeHint())
        frame = menu.grab()
        times.append((perf_counter_ns() - start) / 1e6)
        qapp.processEvents()
        assert not frame.isNull()
        assert menu._list.currentItem().data(Qt.UserRole) == str(i)
        assert menu._list.currentItem().data(menu._list.checked_role)
        assert menu._list.item(5).text() == tabs[5][1]
    samples = sorted(times[5:])
    print(f"500 页签菜单 改名={rename} P50 {median(samples):.2f} ms P95 {samples[42]:.2f} ms")
