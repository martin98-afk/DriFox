"""工作台溢出菜单复用行，页签指示器只在同屏滑动。"""

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.utils.design_tokens import Animations
from tests.widgets.test_workbench_tab_drag import _make_panel


def test_reopen_uses_selection_not_keyboard_cursor(qtbot):
    host, panel, _ = _make_panel()
    qtbot.addWidget(host)
    host.resize(740, 330)
    menu = panel._more_tabs_menu
    rows = menu._list
    tabs = [(str(i), f"页签 {i}") for i in range(60)]
    menu.set_tabs(tabs, 5, lambda _: None)
    original = rows.item(5)
    assert original.data(rows.checked_role)
    rows.setCurrentRow(32)
    resets = []
    rows.model().modelReset.connect(lambda: resets.append(True))
    menu.set_tabs(tabs, 6, lambda _: None)
    assert not resets and rows.item(5) is original
    assert not original.data(rows.checked_role) and not original.font().bold()
    assert rows.currentRow() == 6 and rows.currentItem().data(rows.checked_role)
    assert rows.currentItem().font().bold()
    rows.setCurrentRow(20)
    host.resize(340, 210)
    menu.set_tabs(tabs, 6, lambda _: None)
    assert rows.currentRow() == 6 and rows.height() < host.height()
    tabs[6] = ("replaced", "换名")
    menu.set_tabs(tabs, 6, lambda _: None)
    assert rows.currentItem().data(Qt.UserRole) == "replaced"
    assert rows.currentItem().toolTip() == "换名"
    rows.setStyleSheet("font-size: 36px;")
    assert rows.font().pixelSize() == 36
    menu.set_tabs(tabs, 6, lambda _: None)
    assert rows.currentItem().sizeHint().height() >= 36
    menu.set_tabs(tabs[:4], 0, lambda _: None)
    assert rows.count() == 4 and rows.currentItem().data(rows.checked_role)
    menu.set_tabs(tabs, 6, lambda _: None)
    assert rows.count() == 60 and not rows.item(0).data(rows.checked_role)
    assert rows.currentItem().data(rows.checked_role)


def test_indicator_jumps_across_screens_then_glides_locally(qtbot, qapp, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    host, panel, _ = _make_panel()
    qtbot.addWidget(host)
    host.resize(700, 500)
    panel.setGeometry(0, 0, 480, 400)
    for i in range(30):
        panel.open_card_tab(str(i), f"工作文档 {i}", QWidget())
    host.show()
    qapp.processEvents()
    panel._sync_tab_scroll()
    ctl = panel._indicator_ctl
    panel.set_current_tab(len(panel._tab_buttons) - 2, user=True)
    assert ctl.running
    ctl._anim.setCurrentTime(ctl._anim.duration() // 3)
    panel.set_current_tab(0, user=True)
    panel._sync_tab_scroll()
    assert not ctl.running
    assert ctl.indicator.geometry() == panel._tab_buttons[0].geometry()
    assert panel._tab_scroll.horizontalScrollBar().value() == 0
    panel.set_current_tab(1, user=True)
    assert ctl.running
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    panel.set_current_tab(2, user=True)
    assert not ctl.running
    assert ctl.indicator.geometry() == panel._tab_buttons[2].geometry()


def test_find_tabs_keeps_geometry_and_selects_by_stable_id(qtbot, qapp, monkeypatch):
    from PyQt5.QtCore import QPoint
    from PyQt5.QtGui import QInputMethodEvent

    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    host, panel, _ = _make_panel()
    qtbot.addWidget(host)
    host.resize(740, 330)
    panel.setGeometry(0, 0, 640, 300)
    host.show()
    menu = panel._more_tabs_menu

    def show():
        menu.popup(host.mapToGlobal(QPoint(10, 10)))
        qapp.processEvents()

    show()
    assert menu._search.isHidden()
    menu.hide()
    for i in range(25):
        panel.open_card_tab(str(i), f"记录 {i:02} · 工作台", QWidget())
    show()
    search, rows = menu._search, menu._list
    assert search.isVisible() and menu.focusWidget() is search
    bounds = menu.geometry()
    assert menu._window_bounds().contains(bounds)
    assert rows.height() % rows.sizeHintForRow(0) == 0
    event = QInputMethodEvent()
    event.setCommitString("记录 1")
    qapp.sendEvent(search, event)
    assert rows.currentItem().data(Qt.UserRole) == "10"
    assert search.accessibleDescription() == "共 28 项，匹配 10 项"
    qtbot.keyClick(search, Qt.Key_Down)
    assert rows.currentItem().data(Qt.UserRole) == "11" and search.hasFocus()
    search.setText("不存在")
    qtbot.keyClick(search, Qt.Key_Return)
    assert rows.currentItem() is None and menu.isVisible() and menu._empty.isVisible()
    assert menu.geometry() == bounds
    assert menu._empty.geometry() == rows.rect()
    qtbot.keyClick(search, Qt.Key_Escape)
    assert menu.isVisible() and not search.text() and not menu._empty.isVisible()
    assert rows.currentItem().data(Qt.UserRole) == "24"
    search.setText("记录 14")
    panel._reorder_tab("14", 0)
    qtbot.keyClick(search, Qt.Key_Return)
    assert panel.current_tab_id() == "14" and menu.isHidden()
    show()
    assert not search.text() and rows.currentRow() == 0 and not rows.isRowHidden(1)
    qtbot.keyClick(search, Qt.Key_Escape)
    assert menu.isHidden()
