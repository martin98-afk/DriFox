"""通过实际菜单和命令卡验证键盘定位、列表复用与过渡。"""

from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtWidgets import QVBoxLayout, QWidget

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.project_tray import ProjectTray, _ProjectMenu
from tests.widgets.test_workbench_tab_drag import _make_panel


def test_overflow_reopens_at_active_tab_and_chooses_by_identity(qtbot, qapp, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    host, panel, _ = _make_panel()
    qtbot.addWidget(host)
    host.resize(740, 330)
    panel.setGeometry(0, 0, 640, 300)
    for i in range(50):
        panel.open_card_tab(str(i), f"第 {i} 个 <目录> & 文件", QWidget())
    host.show()
    menu = panel._more_tabs_menu
    menu.popup(host.mapToGlobal(QPoint(10, 10)))
    qapp.processEvents()
    assert len(menu.findChildren(QWidget)) < 20
    rows = menu._list
    assert rows.currentRow() == 52
    assert rows.visualItemRect(rows.currentItem()).intersects(rows.viewport().rect())
    assert menu.height() <= host.height() - 16
    qtbot.keyClick(menu, Qt.Key_Up)
    assert rows.currentItem().data(Qt.UserRole) == "48"
    panel._reorder_tab("48", 0)
    qtbot.keyClick(menu, Qt.Key_Return)
    assert panel.current_tab_id() == "48"
    assert not menu.isVisible()
    menu.popup(host.mapToGlobal(QPoint(10, 10)))
    qapp.processEvents()
    assert rows.currentRow() == 0
    qtbot.keyClick(menu, Qt.Key_Up)
    assert rows.currentRow() == 0
    qtbot.keyClick(menu, Qt.Key_End)
    qtbot.keyClick(menu, Qt.Key_Down)
    assert rows.currentRow() == rows.count() - 1
    qtbot.keyClick(rows, Qt.Key_Home)
    assert rows.currentRow() == 0
    qtbot.keyClick(rows, Qt.Key_Escape)
    assert not menu.isVisible()


def test_overflow_click_and_closed_target(qtbot, qapp, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    host, panel, _ = _make_panel()
    qtbot.addWidget(host)
    host.resize(720, 480)
    host.show()
    menu = panel._more_tabs_menu
    menu.popup(QPoint(10, 10))
    qapp.processEvents()
    rows = menu._list
    qtbot.mouseClick(rows.viewport(), Qt.LeftButton, pos=rows.visualItemRect(rows.item(0)).center())
    assert panel.current_tab_id() == "a"
    assert not menu.isVisible()
    menu.popup(QPoint(10, 10))
    qapp.processEvents()
    qtbot.keyClick(menu, Qt.Key_Down)
    panel.close_card_tab("b")
    qtbot.keyClick(menu, Qt.Key_Return)
    assert panel.current_tab_id() == "a"
    assert not menu.isVisible()


def test_projects_filter_restores_current_and_confirms_immediately(qtbot):
    tray = ProjectTray("当前项目", lambda: ["当前项目", "Straße", "文档", "文档二"], None)
    qtbot.addWidget(tray)
    tray.show()
    menu = _ProjectMenu(tray)
    menu.show()
    menu.search.setText("STRASSE")
    assert menu.projects.currentItem().text() == "Straße"
    menu.search.setText("missing")
    assert menu.empty.isVisible() and menu.projects.currentItem() is None
    menu.search.clear()
    assert menu.projects.currentItem().text() == tray.project
    menu.search.setText("文档")
    qtbot.keyClick(menu.search, Qt.Key_Down)
    with qtbot.waitSignal(tray.projectSelected) as chosen:
        qtbot.keyClick(menu.search, Qt.Key_Return)
    assert chosen.args == ["文档二"]


def test_jump_to_section_paints_correct_row_and_survives_recycling(qtbot, qapp):
    from plugins.qt_frontend.widgets.cards.floating.command_card import CommandCard, CommandItemWidget

    host = QWidget()
    qtbot.addWidget(host)
    host.resize(710, 520)
    card = CommandCard()
    QVBoxLayout(host).addWidget(card)
    card._all_items = [
        {"type": kind, "name": f"{kind}{i:03d}", "description": "搜索项目"}
        for kind in ("command", "skill", "agent")
        for i in range(100)
    ]
    host.show()
    card.load_items()
    card.show()
    qapp.processEvents()
    assert card.select_group(1)
    bar = card._scroll_area.verticalScrollBar()
    top = bar.value()
    assert top > 0
    for _ in range(2):
        picked = [w for w in card._slot_widgets.values() if isinstance(w, CommandItemWidget) and w._selected]
        assert [w.item_data["name"] for w in picked] == ["skill000"]
        bar.setValue(0)
        bar.setValue(top)
    card.dismiss()


def test_command_group_moves_once_and_pin_updates_divider(qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.cards.floating import command_card

    pins = set()
    monkeypatch.setattr(command_card, "get_pinned_keys", lambda: pins.copy())
    card = command_card.CommandCard()
    qtbot.addWidget(card)
    card._all_items = [
        {"type": kind, "name": f"{kind}{i:03d}", "description": ""} for kind in ("command", "skill") for i in range(300)
    ]
    card.resize(540, 300)
    card.show()
    card.load_items()
    assert card._divider_count == 1
    pins.add("command:command000")
    card.load_items()
    assert card._divider_count == 2
    assert card.select_group(1) and card._selected_index == 1
    positions = []
    card._scroll_area.verticalScrollBar().valueChanged.connect(positions.append)
    assert card.select_group(1) and card._selected_index == 300
    assert positions == [300 * command_card.ITEM_HEIGHT + 2]
    card.dismiss()


def test_choice_mark_interrupt_and_live_rows(qtbot, monkeypatch):
    from drifox_zero.sdk import ChoiceList

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    rows = ChoiceList(None)
    qtbot.addWidget(rows)
    rows.resize(260, 200)
    rows.addItems(["项目 A", "项目 B", "项目 C"])
    rows.setCurrentRow(0)
    rows.show()
    rows.setCurrentRow(1)
    rows._slide.setCurrentTime(40)
    mid = rows._mark_y
    assert rows.visualItemRect(rows.item(0)).center().y() < mid < rows.visualItemRect(rows.item(1)).center().y()
    rows.setCurrentRow(0)
    assert rows._mark_y == mid
    rows.hide()
    assert rows._mark_y is None and not rows._slide.state()
    rows.show()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    rows.setCurrentRow(1)
    assert rows._mark_y is None and not rows._slide.state()
    assert rows.filter_rows("a") == 1
    rows.item(1).setText("项目 AA")
    rows.addItem("项目 aaa")
    rows.takeItem(0)
    assert rows.filter_rows("A") == 2
    assert rows.currentItem().text() == "项目 AA"


def test_large_project_menu_does_not_read_back_each_native_row(qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.choice_list import ChoiceList

    reads = []
    item = ChoiceList.item

    def counted(self, index):
        reads.append(index)
        return item(self, index)

    monkeypatch.setattr(ChoiceList, "item", counted)
    tray = ProjectTray("当前", lambda: [f"项目 {i:04}" for i in range(2000)], None)
    qtbot.addWidget(tray)
    tray.show()
    menu = _ProjectMenu(tray)
    menu.show()
    assert menu.projects.count() == 2001
    assert menu.projects.currentItem().data(Qt.UserRole)
    menu.search.setText("1999")
    assert menu.projects.currentItem().text() == "项目 1999"
    assert len(reads) < 10
    menu.search.clear()
    menu.projects.item(2000).setText("已改名")
    menu.search.setText("已改名")
    assert menu.projects.currentRow() == 2000
    menu.close()


def test_menu_search_count_focus_reverse_and_clear(qtbot, qapp, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    tray = ProjectTray("当前", lambda: [f"项目 {i:03}" for i in range(120)], None)
    qtbot.addWidget(tray)
    tray.show()
    menu = _ProjectMenu(tray)
    menu.show()
    field = menu.search
    qapp.processEvents()
    field.setFocus()
    assert field.hasFocus()
    field.setText("项目 11")
    assert "10" in field.accessibleDescription()
    qtbot.keyClick(field, Qt.Key_PageDown)
    assert menu.projects.currentItem().text() != "项目 110"
    assert field.hasFocus()
    field.setText("不存在")
    assert menu.empty.isVisible() and field.clear_button.isVisible()
    qtbot.mouseClick(field.clear_button, Qt.LeftButton)
    assert field.hasFocus() and not field.text() and not field.clear_button.isVisible()
    assert menu.projects.currentRow() == 0
    field._focus_anim.setCurrentTime(field._focus_anim.duration())
    menu.projects.setFocus()
    field._focus_anim.setCurrentTime(45)
    halfway = field._focus_level
    assert 0 < halfway < 1
    field.setFocus()
    assert field._focus_level == halfway
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    menu.projects.setFocus()
    field.setFocus()
    assert field._focus_level == 1 and not field._focus_anim.state()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    menu.projects.setFocus()
    assert field._focus_anim.state()
    menu.hide()
    assert not field._focus_anim.state() and field._focus_level == 0
    menu.close()


def test_project_search_can_reopen_during_focus_transition(qtbot, qapp, monkeypatch):
    from PyQt5 import sip
    from PyQt5.QtCore import QCoreApplication, QEvent

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    tray = ProjectTray("当前", lambda: ["甲", "乙", "丙"], None)
    qtbot.addWidget(tray)
    tray.show()
    for _ in range(20):
        menu = _ProjectMenu(tray)
        menu.show()
        qapp.processEvents()
        menu.search.setFocus()
        menu.search.setText("乙")
        assert menu.projects.currentItem().text() == "乙"
        menu.close()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        assert sip.isdeleted(menu)
