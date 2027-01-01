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
        SimpleNamespace(tab_id=i, accessibleName=lambda t=title: t, page_icon=icon, _closable=True)
        for _, title, i in items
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


@pytest.mark.parametrize("kind", ["plugin", "page"])
def test_menu_scroll(qtbot, qapp, kind):
    """连续滚过完整行，分别记录换绑回调和处理一轮 Qt 事件的耗时。"""
    anchor = QWidget()
    qtbot.addWidget(anchor)
    anchor.show()
    icon = get_icon("工具")
    items = [(icon, f"工具 {i} · 预览", i) for i in range(300)]

    def ignore(*args):
        pass

    if kind == "plugin":
        menu = _PluginGridMenu(anchor, items, ignore, ignore, max_height=620)
    else:
        pages = [
            SimpleNamespace(tab_id=i, accessibleName=lambda t=title: t, page_icon=icon, _closable=True)
            for _, title, i in items
        ]
        menu = _PageGridMenu(anchor, pages, 0, ignore, ignore, lambda: 0, host_width=350)
    menu.popup(QPoint(10, 10))
    qtbot.waitExposed(menu)
    bar = menu._area.verticalScrollBar()
    bar.setValue(menu._step)
    qapp.processEvents()
    dispatch, total, changed = [], [], []
    for row in [*range(2, 66), *range(64, 0, -1)]:
        previous = {cell: cell.entry for cell in menu._cells}
        start = perf_counter()
        bar.setValue(row * menu._step)
        middle = perf_counter()
        qapp.processEvents()
        end = perf_counter()
        dispatch.append(1000 * (middle - start))
        total.append(1000 * (end - start))
        changed.append(sum(previous[cell] is not cell.entry for cell in menu._cells))
        assert menu._cells[menu._cols].entry is menu._entries[row * menu._cols]
    menu.close()
    print(
        f"{kind} 300 项滚动 128 行，换绑 {median(changed):.0f}/{len(menu._cells)} 个按钮，"
        f"同步中位 {median(dispatch):.3f} ms，含一轮事件中位 {median(total):.3f} ms，P95 {sorted(total)[121]:.3f} ms"
    )
