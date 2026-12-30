"""工作区交互只修改目标行，未挂载的目录仍能参与保存。"""

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.new_project_dialog import NewProjectDialog, _ElidedLabel


@pytest.fixture
def host(qtbot):
    parent = QWidget()
    qtbot.addWidget(parent)
    parent.resize(1000, 800)
    parent.show()
    return parent


def _row(dialog, index):
    return dialog._rows.itemAt(index).widget()


def _verify(dialog):
    paths = []
    for index in range(dialog._rows.count()):
        row = _row(dialog, index)
        paths.append(row.findChild(_ElidedLabel).toolTip())
        assert row.promote.isEnabled() == (index != 0)
    assert paths == dialog.workspaces[: len(paths)]


def test_promote_and_remove_during_load_keep_callbacks_current(host, qtbot):
    paths = [f"/tmp/example-{i}" for i in range(60)]
    dialog = NewProjectDialog(host, workspaces=paths, project_name="测试")
    dialog.show()
    assert dialog._rows.count() < len(paths)
    first, second = _row(dialog, 0), _row(dialog, 1)
    dialog._make_primary(50)
    assert _row(dialog, 1) is first
    _verify(dialog)
    dialog._remove_workspace(47)
    second.promote.click()
    assert _row(dialog, 0) is second
    first.remove.click()
    assert paths[0] not in dialog.workspaces
    qtbot.waitUntil(lambda: dialog._rows.count() == len(dialog.workspaces))
    _verify(dialog)
    before = dialog._picked_state.widget()
    bar = dialog._picked_state.verticalScrollBar()
    bar.setValue(bar.maximum() // 2)
    position = bar.value()
    row = _row(dialog, 30)
    row.remove.click()
    assert dialog._picked_state.widget() is before
    assert bar.value() == position and position > 0
    assert dialog.workspaces[30] not in row.remove.toolTip()
    _verify(dialog)
    dialog.add_workspaces(["/tmp/new"])
    qtbot.waitUntil(lambda: not _row(dialog, len(dialog.workspaces) - 1).visibleRegion().isEmpty())
    _row(dialog, len(dialog.workspaces) - 1).promote.click()
    qtbot.waitUntil(lambda: bar.value() == 0)
    assert dialog.workspaces[0] == "/tmp/new"
    _verify(dialog)


def test_close_stops_building_and_return_commits_all_paths_once(host, monkeypatch, qtbot):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    paths = [f"/tmp/dir-{i}" for i in range(80)]
    dialog = NewProjectDialog(host, workspaces=paths)
    dialog.show()
    assert dialog._more_rows.isActive()
    dialog.hide()
    assert not dialog._more_rows.isActive()
    dialog.show()
    assert dialog._more_rows.isActive()
    dialog._name_edit.setText("示例")
    received = []

    def receive(name, value):
        received.append((name, value))
        if len(received) == 1:
            dialog._try_create()

    dialog.created.connect(receive)
    dialog._try_create()
    dialog._try_create()
    assert received == [("示例", paths)]
    qtbot.waitUntil(dialog.isHidden)
    assert not dialog._more_rows.isActive()


def test_primary_tint_reverses_and_respects_motion(host, qtbot, monkeypatch, qapp):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    dialog = NewProjectDialog(host)
    dialog.show()
    dialog.add_workspaces(["/tmp/photos", "/tmp/assets", "/tmp/web"])
    qapp.processEvents()
    first, second = _row(dialog, 0), _row(dialog, 1)
    second.promote.click()
    assert dialog.project_name == "assets"
    motion = second._motion
    motion.setCurrentTime(40)
    middle = second._level
    assert 0 < middle < 1 and not second.grab().isNull()
    first.promote.click()
    assert dialog.project_name == "photos"
    assert second._motion is motion and second._level == middle
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    second.promote.click()
    assert not motion.state() and second._level == 1 and first._level == 0
    dialog._add_btn.setFocus()
    qtbot.keyClick(dialog._add_btn, Qt.Key_Tab)
    assert second.replace.hasFocus()
    qtbot.keyClick(second.replace, Qt.Key_Tab)
    assert second.remove.hasFocus()
    qtbot.keyClick(second.remove, Qt.Key_Tab)
    assert first.promote.hasFocus()
    qtbot.keyClick(first.promote, Qt.Key_Space)
    assert first.remove.hasFocus()
    qtbot.keyClick(first.remove, Qt.Key_Space)
    assert second.remove.hasFocus() and dialog.project_name == "assets"
    _verify(dialog)


def test_edit_result_is_frozen_during_exit(host, monkeypatch, qtbot):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    paths = ["/tmp/photos", "/tmp/assets"]
    dialog = NewProjectDialog(host, project_name="原名", workspaces=paths)
    dialog.show()
    dialog._fade.setCurrentTime(dialog._fade.duration())
    dialog._name_edit.setText("新名字")
    dialog._try_create()
    assert not dialog._name_edit.isEnabled()
    dialog._name_edit.clear()
    dialog._remove_workspace(0)
    qtbot.waitUntil(dialog.isHidden)
    assert dialog.result() == dialog.Accepted
    assert (dialog.project_name, dialog.workspaces) == ("新名字", paths)
    dialog.show()
    assert dialog._name_edit.isEnabled() and dialog._submitted is None


def test_keyboard_focus_is_painted_without_resizing_buttons(host, qtbot, qapp, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    dialog = NewProjectDialog(host, project_name="示例", workspaces=["/tmp/photos", "/tmp/assets"])
    dialog.show()
    qapp.processEvents()
    assert _row(dialog, 1).promote.accessibleDescription() == "/tmp/assets"
    for button in (dialog._add_btn, _row(dialog, 0).remove, dialog._create_btn):
        dialog._name_edit.setFocus()
        qapp.processEvents()
        before = button.grab().toImage()
        position = button.geometry()
        button.setFocus(Qt.TabFocusReason)
        qapp.processEvents()
        assert button.hasFocus() and button.geometry() == position
        assert button.grab().toImage() != before
