# -*- coding: utf-8 -*-
"""工作台页签拖拽排序：_reorder_tab 同步 _tab_order / stack / 当前选中页签。"""
from PyQt5.QtWidgets import QWidget

from app.widgets.workbench_panel import WorkbenchPanel


class _Host(QWidget):
    def __init__(self):
        super().__init__()
        self._window_id = "drag-win"
        self.workbench_panel = None

    def is_workbench_visible(self):
        return True

    def set_workbench_visible(self, visible):
        pass


def _make_panel():
    host = _Host()
    panel = WorkbenchPanel(host)
    host.workbench_panel = panel
    widgets = {}
    for cid, label in (("a", "A"), ("b", "B"), ("c", "C")):
        w = QWidget()
        widgets[cid] = w
        panel.open_card_tab(cid, label, w)
    return host, panel, widgets


def _stack_order(panel):
    out = []
    for i in range(panel._stack.count()):
        w = panel._stack.widget(i)
        for cid, entry in panel._card_tabs.items():
            if entry["widget"] is w:
                out.append(cid)
                break
    return out


def test_reorder_tab_keeps_order_and_current(qapp):
    host, panel, widgets = _make_panel()
    try:
        assert panel._tab_order == ["a", "b", "c"]
        assert panel.current_tab_id() == "c"
        assert _stack_order(panel) == ["a", "b", "c"]

        # 把末尾的 c 拖到最前：当前页签仍是 c，stack 顺序与 _tab_order 对齐
        assert panel._reorder_tab("c", 0) is True
        assert panel._tab_order == ["c", "a", "b"]
        assert _stack_order(panel) == ["c", "a", "b"]
        assert panel._tab_ids == ["c", "a", "b"]
        assert panel.current_tab_id() == "c"
        assert panel._stack.currentWidget() is widgets["c"]

        # 把 b（末尾）拖到中间
        assert panel._reorder_tab("b", 1) is True
        assert panel._tab_order == ["c", "b", "a"]
        assert _stack_order(panel) == ["c", "b", "a"]
        assert panel.current_tab_id() == "c"

        # 原位放置：无操作
        assert panel._reorder_tab("c", 0) is False

        # 切到另一个页签再拖当前页签，选中跟随 tab_id
        panel.set_current_tab(panel._tab_id_index("a"), user=True)
        assert panel.current_tab_id() == "a"
        assert panel._reorder_tab("a", 0) is True
        assert panel._tab_order == ["a", "c", "b"]
        assert panel.current_tab_id() == "a"
        assert panel._stack.currentWidget() is widgets["a"]
    finally:
        host.deleteLater()
        panel.deleteLater()


def test_drag_flow_moves_tab_with_animation(qapp):
    from PyQt5.QtCore import QPoint

    host, panel, widgets = _make_panel()
    try:
        host.resize(700, 500)
        panel.setGeometry(0, 0, 640, 400)
        host.show()
        qapp.processEvents()
        panel._sync_tab_scroll()
        qapp.processEvents()
        assert len(panel._tab_buttons) == 3
        btn_a = panel._tab_buttons[0]
        assert btn_a.tab_id == "a"
        panel.set_current_tab(0, user=True)
        state = {
            "btn": btn_a,
            "tab_id": "a",
            "start": btn_a.mapToGlobal(btn_a.rect().center()),
            "active": False,
            "settling": False,
            "target": -1,
        }
        panel._tab_drag = state
        panel._begin_tab_drag(state)
        assert state["active"] is True
        assert state.get("placeholder") is not None
        assert state["target"] == 0

        # 拖到最右：跨过 b、c 的中心 → 目标下标 2，并生成让位动画
        right_global = panel._tab_host.mapToGlobal(QPoint(panel._tab_host.width() - 1, 10))
        panel._update_tab_drag(right_global)
        assert state["target"] == 2
        assert state["anims"], "其它页签让位应创建 QPropertyAnimation"

        # 松手收拢并落位
        panel._settle_tab_drag()
        assert state["settling"] is True
        panel._finalize_tab_drag(state)
        assert panel._tab_drag is None
        assert panel._tab_order == ["b", "c", "a"]
        assert _stack_order(panel) == ["b", "c", "a"]
        assert panel.current_tab_id() == "a"
    finally:
        panel.close()
        host.deleteLater()
        panel.deleteLater()
