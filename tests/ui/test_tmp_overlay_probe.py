# -*- coding: utf-8 -*-
"""临时真窗探针：历史页覆盖层在完整主窗口里播放时的 Paint 事件量（用完删除）。"""

import pytest

pytestmark = pytest.mark.ui


def test_tmp_overlay_real_window(ui_app, qtbot):
    from PyQt5.QtCore import QEvent, QObject

    from app.widgets.tab_panel import TabPanel

    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    tm = ui_app["tm"]
    panels = tm.findChildren(TabPanel) + chat.findChildren(TabPanel)
    print("PANELS", len(panels))
    if not panels:
        return
    from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

    qtbot.waitUntil(lambda: UIPluginRegistry.get_instance().get_service("history") is not None, timeout=20000)
    page = panels[0]._ensure_history_page()
    print("PAGE", type(page).__name__, page is not None)
    if page is None:
        return
    qtbot.waitUntil(lambda: bool(getattr(page, "_ready", False)), timeout=20000)
    qtbot.wait(1500)
    overlay = page._run_state_overlay
    print("OVERLAY", overlay.isVisible(), overlay.geometry().getRect(), "page", page.rect().getRect(), "pagevis", page.isVisible())

    class Counter(QObject):
        def __init__(self):
            super().__init__()
            self.n = 0
            self.by = {}

        def eventFilter(self, obj, ev):
            if ev.type() == QEvent.Paint:
                self.n += 1
                name = type(obj).__name__
                self.by[name] = self.by.get(name, 0) + 1
            return False

    counter = Counter()
    page.rpc_run_state_rects([{"kind": "waiting", "x": 100, "y": 100, "w": 14, "h": 14}])
    qtbot.wait(200)
    app = ui_app["app"]
    app.installEventFilter(counter)
    counter.n = 0
    counter.by.clear()
    qtbot.wait(2000)
    app.removeEventFilter(counter)
    print("PAINT_PER_SEC", counter.n / 2.0)
    print("PAINT_BY", sorted(counter.by.items(), key=lambda kv: -kv[1])[:24])
    print("TIMER", overlay._timer.isActive(), overlay._phase)
    page.rpc_run_state_rects([])
    qtbot.wait(100)
