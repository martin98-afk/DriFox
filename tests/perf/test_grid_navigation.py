"""通过菜单自身的大小提示、布局、绘制测量首帧和关页成本。"""

from statistics import median
from time import perf_counter
from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent, QPoint
from PyQt5.QtWidgets import QToolButton, QWidget

from plugins.qt_frontend.utils.appearance import get_icon
from plugins.qt_frontend.widgets.custom_title_bar import _PageGridMenu
from plugins.qt_frontend.widgets.tab_panel import _PluginGridMenu

pytestmark = pytest.mark.perf


@pytest.mark.parametrize("kind,count", [("plugin", 24), ("plugin", 240), ("page", 24), ("page", 120)])
def test_menu_open_close(qtbot, qapp, kind, count):
    anchor = QWidget()
    qtbot.addWidget(anchor)
    anchor.show()
    icon = get_icon("工具")
    items = [(icon, f"工具 {i} · 预览", i) for i in range(count)]
    pages = [
        SimpleNamespace(tab_id=i, toolTip=lambda t=title: t, page_icon=icon, _closable=True) for _, title, i in items
    ]
    first, close = [], []

    def ignore(*args):
        pass

    for _ in range(14):
        qapp.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        start = perf_counter()
        if kind == "plugin":
            menu = _PluginGridMenu(anchor, items, ignore, ignore, max_height=370)
        else:
            menu = _PageGridMenu(anchor, pages, 0, ignore, ignore, lambda: 0, host_width=350)
        menu.popup(QPoint(10, 10))
        menu.grab()
        first.append(1000 * (perf_counter() - start))
        if kind == "page":
            start = perf_counter()
            menu._close(2)
            menu.grab()
            close.append(1000 * (perf_counter() - start))
        buttons = len(menu.findChildren(QToolButton))
        menu.close()
        menu.deleteLater()
    for label, samples in (("打开", first), ("关页", close)):
        if samples:
            times = sorted(samples[2:])
            print(f"{kind} {count} {label} 中位 {median(times):.2f} ms  P95 {times[-2]:.2f} ms  按钮 {buttons}")
