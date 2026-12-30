"""成员状态刷新时保留搜索、键盘选择和阅读位置。"""

from dataclasses import replace

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QAbstractItemView

from plugins.qt_frontend.widgets.team_member_tray import Member, TeamMemberTray, _MemberMenu


@pytest.fixture
def member_menu(qtbot):
    tray = TeamMemberTray(None)
    qtbot.addWidget(tray)
    members = tuple(Member(f"w{i}", "build" if i else "leader", f"团队 {i}", "idle") for i in range(20))
    tray.bind("team", members, "w0", True)
    tray.show()
    menu = _MemberMenu(tray)
    menu.show()
    qtbot.waitExposed(menu)
    return menu


def test_status_update_preserves_keyboard_selection_and_scroll(member_menu, qapp, qtbot):
    menu = member_menu
    rows = menu.projects
    menu.search.setText("团队")
    for _ in range(12):
        qtbot.keyClick(menu.search, Qt.Key.Key_Down)
    rows.scrollToItem(rows.currentItem(), QAbstractItemView.ScrollHint.PositionAtCenter)
    qapp.processEvents()
    assert rows.currentRow() == 12
    before = rows.visualItemRect(rows.currentItem())
    assert before.top() > 0
    scrolls, selections = [], []
    rows.verticalScrollBar().valueChanged.connect(scrolls.append)
    rows.currentRowChanged.connect(selections.append)

    members = list(menu.tray.members)
    members[9] = replace(members[9], state="streaming")
    menu.tray.bind("team", tuple(members), "w0", True)
    qapp.processEvents()
    assert menu.search.text() == "团队" and "执行中" in rows.item(9).text()
    assert not scrolls and not selections
    assert rows.visualItemRect(rows.currentItem()) == before
    with qtbot.waitSignal(menu.tray.selected) as chosen:
        qtbot.keyClick(menu.search, Qt.Key.Key_Return)
    assert chosen.args == ["w12"]


def test_reorder_to_previously_hidden_row_reveals_same_member(member_menu, qapp, qtbot):
    menu = member_menu
    rows = menu.projects
    members = list(menu.tray.members)
    members[18] = replace(members[18], state="streaming")
    menu.tray.bind("team", tuple(members), "w0", True)
    menu.search.setText("空闲")
    qtbot.keyClick(menu.search, Qt.Key.Key_Down)
    assert rows.currentRow() == 1 and rows.isRowHidden(18)

    members[1], members[18] = members[18], members[1]
    menu.tray.bind("team", tuple(members), "w0", True)
    qapp.processEvents()
    assert rows.currentRow() == 18 and rows.currentItem().isSelected()
    assert rows.viewport().rect().contains(rows.visualItemRect(rows.currentItem()).center())
    with qtbot.waitSignal(menu.tray.selected) as chosen:
        qtbot.keyClick(menu.search, Qt.Key.Key_Return)
    assert chosen.args == ["w1"]


@pytest.mark.parametrize("removed", [True, False])
def test_unavailable_selection_falls_back_to_matching_active_member(member_menu, removed, qtbot):
    menu = member_menu
    menu.search.setText("空闲")
    qtbot.keyClick(menu.search, Qt.Key.Key_Down)
    members = list(menu.tray.members)
    if removed:
        members.pop(1)
    else:
        members[1] = replace(members[1], state="streaming")
    menu.tray.bind("team", tuple(members), "w4", True)
    with qtbot.waitSignal(menu.tray.selected) as chosen:
        qtbot.keyClick(menu.search, Qt.Key.Key_Return)
    assert chosen.args == ["w4"]
