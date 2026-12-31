"""大列表连续筛选、重建以及项目菜单回车提示的回归。"""

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import QPushButton

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.choice_list import ChoiceList
from plugins.qt_frontend.widgets.project_tray import ProjectTray, _ProjectMenu
from plugins.qt_frontend.widgets.workspace_selector import WorkspaceSelector, _WorkspaceMenu


def test_narrow_scan_preserves_order_selection_and_async_changes(qtbot):
    class Counted(str):
        probes = 0

        def casefold(self):
            return Counted(super().casefold())

        def __contains__(self, value):
            Counted.probes += 1
            return super().__contains__(value)

    rows = ChoiceList()
    qtbot.addWidget(rows)
    names: list[str] = [Counted(f"task-{i:04d}") for i in range(3000)]
    rows.set_names(names, QIcon(), checked=2026)
    assert rows.filter_rows("") == 3000 and rows.currentRow() == 2026
    assert Counted.probes == 0
    assert rows.filter_rows("20") > 100 and rows.currentRow() == 2026
    Counted.probes = 0
    rows.setCurrentRow(2029)
    assert rows.filter_rows(" 20  ") > 100 and rows.currentRow() == 2026
    assert Counted.probes == 0
    assert rows.filter_rows("task-202") == 10
    rows.setCurrentRow(2029)
    Counted.probes = 0
    assert rows.filter_rows("TASK-2029", keep_current=True) == 1
    assert Counted.probes == 10 and rows.currentRow() == 2029
    assert rows.filter_rows("task-20290") == 0 and rows.currentItem() is None
    Counted.probes = 0
    assert rows.filter_rows("task-202900") == 0 and Counted.probes == 0
    rows.append_names(["task-202900"], QIcon(), 30)
    assert rows.filter_rows("task-202900") == 1 and rows.currentRow() == 3000
    assert rows.filter_rows("task-202") == 11 and rows.currentRow() == 2026
    changed = rows.item(100)
    assert changed is not None
    changed.setText("task-2029001")
    assert rows.filter_rows("task-2029001") == 1 and rows.currentRow() == 100
    rows.takeItem(0)
    assert rows.filter_rows("task-2029001") == 1 and rows.currentRow() == 99
    rows.set_names(["Straße", "Bahn"], QIcon(), checked=1)
    assert rows.filter_rows("str") == rows.filter_rows("STRASSE") == 1
    assert rows.filter_rows("") == 2 and rows.currentRow() == 1


def test_create_hint_retargets_without_moving_the_action(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    tray = ProjectTray("当前", lambda: ["当前", "图纸"], None)
    qtbot.addWidget(tray)
    tray.show()
    menu = _ProjectMenu(tray)
    menu.show()
    field, button = menu.search, menu.create_action
    field.setText("图")
    match = menu.projects.currentItem()
    assert button is not None and match is not None and match.text() == "图纸"
    assert menu.projects.return_hint
    start = button.geometry()
    field.setText("图集")
    motion = button._hint_motion
    assert motion is not None
    motion.setCurrentTime(40)
    level = button._hint_level
    assert 0 < level < 1 and "回车" in button.accessibleDescription()
    assert not menu.projects.return_hint
    halfway = button.grab().toImage()
    field.setText("图")
    assert motion.startValue() == level and not button.accessibleDescription()
    motion.setCurrentTime(motion.duration())
    assert menu.projects.geometry().top() > field.geometry().bottom()
    assert button._hint_level == 0 and button.geometry() == start
    assert button.grab().toImage() != halfway
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    field.setText("图集")
    assert not motion.state() and button._hint_level == 1
    with qtbot.waitSignal(tray.createNamedRequested) as result:
        qtbot.keyClick(field, Qt.Key.Key_Return)
    assert result.args == ["图集"]


def test_hide_stops_create_hint(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    tray = ProjectTray("当前", lambda: ["当前"], None)
    qtbot.addWidget(tray)
    tray.show()
    menu = _ProjectMenu(tray)
    menu.show()
    menu.search.setText("图集")
    assert menu.create_action is not None
    motion = menu.create_action._hint_motion
    assert motion is not None and motion.state()
    menu.hide()
    assert not motion.state()
    menu.close()


@pytest.mark.parametrize("temporary", [True, False])
@pytest.mark.parametrize("from_title", [True, False])
def test_switch_session_closes_obsolete_menu(qtbot, temporary, from_title):
    tray = ProjectTray("当前", lambda: ["当前"], None)
    qtbot.addWidget(tray)
    tray.refresh("当前", temporary)
    tray.show()
    anchor = QPushButton(tray) if from_title else None
    menu = _ProjectMenu(tray, anchor=anchor, parent=anchor)
    menu.show()
    menu.search.setText("新名字")
    tray.refresh("当前", temporary)
    assert menu.isVisible()
    tray.refresh("当前", not temporary)
    assert not menu.isVisible()
    # close 到延迟销毁之间仍可能收到排队的输入法事件。
    with qtbot.assertNotEmitted(tray.createNamedRequested):
        menu.search.setText("别的名字")
        menu.search.returnPressed.emit()


def test_workspace_uses_same_keyboard_hint_without_covering_check(qtbot):
    picker = WorkspaceSelector()
    qtbot.addWidget(picker)
    picker.set_paths("demo", ["/demo/work", "/demo/staging"])
    picker.show()
    menu = _WorkspaceMenu(picker)
    menu.show()
    rows = menu.projects

    def tail():
        rect = rows.visualRect(rows.currentIndex())
        rect.setLeft(rect.right() - 29)
        viewport = rows.viewport()
        assert viewport is not None
        return viewport.grab(rect).toImage()

    menu.search.setText("staging")
    assert rows.currentRow() == 1
    hinted = tail()
    rows.return_hint = False
    assert hinted != tail()
    menu.search.setText("/work")
    assert rows.currentRow() == 0
    checked = tail()
    rows.return_hint = False
    assert checked == tail()
    menu.close()
