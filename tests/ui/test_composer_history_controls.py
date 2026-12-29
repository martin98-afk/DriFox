"""真实整窗回看输入时不挤动两侧按钮，键盘退出时恢复原先的附件。"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtGui import QImage
from PyQt5.QtWidgets import QCheckBox, QWidget

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.composer_history import HistoryProgress

pytestmark = pytest.mark.ui


def test_history_navigation_and_focus(ui_app, qtbot, monkeypatch, tmp_path, ui_capture):
    host = ui_app["chat_window"]
    edit = host.input_area
    qtbot.waitUntil(lambda: not host._initialization_in_progress and edit.isVisible(), timeout=30000)
    strip = host._bottom_toolbar_strip
    assert strip.findChild(HistoryProgress) is None
    indicator = host._composer_tray.findChild(HistoryProgress)
    assert indicator.isHidden()
    original_history = edit._history_list
    draft = edit.toPlainText()
    paths = host._attachments.copy()
    path = tmp_path / "记录.md"
    path.touch()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)

    def geometry():
        return [w.mapTo(host, QPoint()).x() for w in (host.current_model_btn, host.attachment_btn, edit.send_btn)]

    try:
        edit.clear()
        edit.setFocus()
        edit.load_history(["总结这次讨论", "帮我比较这两次测试的结果", "按耗时从高到低排序"])
        qtbot.wait(250)
        start = geometry()
        qtbot.keyClick(edit, Qt.Key.Key_Up)
        qtbot.waitUntil(indicator.isVisible)
        assert not indicator.findChildren(QWidget)
        assert indicator.testAttribute(Qt.WA_TransparentForMouseEvents)
        assert indicator._position == 1 and indicator.isVisible()
        assert indicator.mapTo(host, QPoint(0, indicator.height())).y() <= host._input_card.mapTo(host, QPoint()).y()
        qtbot.keyClick(edit, Qt.Key.Key_Up)
        motion = indicator._motion
        motion.setCurrentTime(45)
        progress = indicator._level
        assert edit.toPlainText() == "帮我比较这两次测试的结果" and 0 < progress < 2 / 3
        qtbot.keyClick(edit, Qt.Key.Key_Down)
        assert indicator._level == progress and motion.endValue() == 1 / 3
        qtbot.keyClick(edit, Qt.Key.Key_Up)
        if os.environ.get("DRIFOX_SELFTEST_OUTPUT"):
            from plugins.qt_frontend.utils import theme_mode

            original_mode = theme_mode.current_mode()
            try:
                for mode in ("light", "dark"):
                    theme_mode.set_mode(mode, save=False)
                    ui_capture(ui_app["tm"], f"history-indicator-{mode}")
            finally:
                theme_mode.set_mode(original_mode, save=False)
        assert edit.window().focusWidget() is edit and start == geometry()
        qtbot.keyClick(edit, Qt.Key.Key_Escape)
        assert not motion.state() and indicator.isHidden() and edit.toPlainText() == ""
        assert start == geometry() and edit.window().focusWidget() is edit

        monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
        edit.insert_attachments([str(path)])
        before = edit.toPlainText()
        edit._enter_history_mode()
        qtbot.keyClick(edit, Qt.Key.Key_Up)
        assert not motion.state() and indicator._level == 2 / 3
        # 窄栏只显示进度条，方向键和 Esc 仍由输入框处理。
        original_width = indicator.maximumWidth()
        try:
            indicator.setMaximumWidth(28)
            qtbot.waitUntil(lambda: indicator.width() == 28)
            assert start == geometry() and indicator._level == 2 / 3
            qtbot.keyClick(edit, Qt.Key.Key_Down)
            assert indicator._level == 1 / 3 and indicator.isVisible()
        finally:
            indicator.setMaximumWidth(original_width)
        qtbot.keyClick(edit, Qt.Key.Key_Escape)
        assert edit.toPlainText() == before and edit.inline_file_paths() == [str(path)]
        assert host._attachments == [str(path)] and indicator._position == 0
        edit._enter_history_mode()
        edit.insertPlainText("。")
        assert indicator.isHidden() and edit.toPlainText().endswith("。")
    finally:
        edit.clear()
        edit.load_history(original_history)
        edit.setPlainText(draft)
        host._on_history_attachments_restored(paths)


def test_preview_does_not_replace_unsent_draft_on_switch(ui_app, qtbot, tmp_path, monkeypatch, ui_capture):
    from tests.ui.test_attachment_feedback import _color_cards
    from tests.ui.test_history_first_paint import _make_messages, _reset_to_empty_session, _seed_history

    host = ui_app["chat_window"]
    edit = host.input_area
    qtbot.waitUntil(lambda: not host._initialization_in_progress, timeout=30000)
    ids = [_seed_history(host, _make_messages(2, False), name) for name in ("回看甲", "回看乙")]
    monkeypatch.setattr(edit, "_history_list", [])
    paths, _ = _color_cards(tmp_path, 2)

    def switch(sid):
        host._switch_to_session_by_id(sid)
        qtbot.waitUntil(lambda: host._displayed_session_id == sid and not host._loading_session, timeout=10000)

    try:
        switch(ids[0])
        edit.insert_attachments(paths[:1])
        edit.load_history([dict(text="上次的提问", attachments=paths[1:])])
        qtbot.keyClick(edit, Qt.Key.Key_Up)
        assert host._attachments == paths[1:] and edit.toPlainText() == "上次的提问"
        indicator = host._composer_tray.findChild(HistoryProgress)
        qtbot.waitUntil(indicator.isVisible)
        assert (
            indicator.mapTo(host, QPoint(0, indicator.height())).y() <= host._attach_container.mapTo(host, QPoint()).y()
        )
        ui_capture(ui_app["tm"], "history-above-attachment")
        switch(ids[1])
        assert edit._history_index == -1 and indicator.isHidden()
        switch(ids[0])
        assert (edit.toPlainText(), host._attachments) == ("", paths[:1])
        qtbot.keyClick(edit, Qt.Key.Key_Up)
        host._remove_attachment(paths[1])
        assert edit._history_index == -1 and not host._attachments
        switch(ids[1])
        switch(ids[0])
        assert (edit.toPlainText(), host._attachments) == ("上次的提问", [])
        edit.clear()
        qtbot.keyClick(edit, Qt.Key.Key_Up)
        edit.insertPlainText("，补充")
        switch(ids[1])
        switch(ids[0])
        assert (edit.toPlainText(), host._attachments) == ("上次的提问，补充", paths[1:])
    finally:
        host._clear_input_area()
        host._clear_attachments()
        _reset_to_empty_session(host)


def test_reused_history_images_follow_file_changes(ui_app, qtbot, tmp_path, monkeypatch):
    from tests.ui.test_attachment_feedback import _color_cards

    host = ui_app["chat_window"]
    edit = host.input_area
    qtbot.waitUntil(lambda: not host._initialization_in_progress, timeout=30000)
    monkeypatch.setattr(edit, "_history_list", [])
    paths, _ = _color_cards(tmp_path, 2)
    original, attachments = edit.toPlainText(), host._attachments.copy()
    try:
        edit.clear()
        edit.load_history([dict(text=f"回看 {i}", attachments=paths) for i in range(3)])
        qtbot.keyClick(edit, Qt.Key.Key_Up)
        chip = host._attach_layout.itemAt(0).widget()
        preview = chip._preview

        def color():
            pixmap = preview.pixmap()
            return pixmap.toImage().pixelColor(8, 8).name() if pixmap else None

        qtbot.waitUntil(lambda: color() == "#367988")
        assert QImage(paths[1]).save(paths[0])
        qtbot.keyClick(edit, Qt.Key.Key_Up)
        assert host._attach_layout.itemAt(0).widget() is chip
        qtbot.waitUntil(lambda: color() == "#4263a5")
        os.remove(paths[0])
        qtbot.keyClick(edit, Qt.Key.Key_Up)
        assert host._attachments == paths[1:] and host._rendered_chips()[0] == paths[1:]
        qtbot.keyClick(edit, Qt.Key.Key_Down)
        qtbot.keyClick(edit, Qt.Key.Key_Down)
        indicator = host._composer_tray.findChild(HistoryProgress)
        assert indicator._position == 1 and indicator.isVisible()
        qtbot.keyClick(edit, Qt.Key.Key_Down)
        assert edit._history_index == -1 and not indicator._position
    finally:
        edit.clear()
        edit.setPlainText(original)
        host._on_history_attachments_restored(attachments)


def test_history_leaves_room_for_team_and_plugin_actions(ui_app, qtbot, monkeypatch):
    from PyQt5.QtWidgets import QPushButton

    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.widgets.team_member_tray import Member, TeamMemberTray

    host = ui_app["chat_window"]
    tray, edit = host._composer_tray, host.input_area
    qtbot.waitUntil(lambda: not host._initialization_in_progress and edit.isVisible(), timeout=30000)
    registry = UIPluginRegistry.get_instance()
    monkeypatch.setattr(edit, "_history_list", [])
    edit.load_history(["上一次", "再上一条"])
    members = TeamMemberTray(host)
    members.bind("history-review", (Member("1", "leader", "leader", "idle"),), "1", False)
    indicator = tray.findChild(HistoryProgress)
    try:
        edit._enter_history_mode()
        tray.mount_members(members)
        qtbot.waitUntil(lambda: indicator.isVisible() and indicator.x() > members.geometry().right())
        assert abs(indicator.geometry().center().y() - members.geometry().center().y()) <= 1
        registry.register_slot_entry(
            "toolbar:composer_tray",
            "history-test",
            "history-test",
            payload=lambda host: QPushButton("插件入口"),
            metadata={"scope": "all"},
        )
        qtbot.waitUntil(lambda: tray._plugins is not None and tray._plugins.isVisible())
        tray.unmount_members(members)
        qtbot.waitUntil(lambda: indicator.x() > tray._plugins.geometry().right())
        assert abs(indicator.geometry().center().y() - tray._plugins.geometry().center().y()) <= 1
        tray.set_suspended(True)
        assert not indicator.isVisible()
        tray.set_suspended(False)
        assert indicator.isVisible() and indicator._position == 1
    finally:
        tray.set_suspended(False)
        tray.unmount_members(members)
        registry.unload_plugin("history-test")
        edit.return_from_history()
        members.deleteLater()


@pytest.mark.skipif(not shutil.which("git"), reason="需要 Git")
def test_history_progress_shares_project_and_worktree_row(ui_app, qtbot, tmp_path, monkeypatch, request, ui_capture):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    subprocess.run(["git", "init", "-qb", "dev"], cwd=tmp_path, check=True)
    host = ui_app["chat_window"]
    tray, edit = host._composer_tray, host.input_area
    qtbot.waitUntil(lambda: not host._initialization_in_progress, timeout=30000)
    registry = UIPluginRegistry.get_instance()
    if not registry.is_loaded("worktree-manager"):
        plugin = Path(__file__).resolve().parents[2] / "plugins/worktree-manager"
        assert registry.load_plugin("worktree-manager", plugin)
        request.addfinalizer(lambda: registry.unload_plugin("worktree-manager"))
    host._create_new_session()
    host._show_initial_welcome()
    host._install_titlebar_widgets()
    monkeypatch.setitem(host._current_workdir, host._current_project, str(tmp_path))
    monkeypatch.setattr(edit, "_history_list", [])
    host._update_branch()
    project = host._project_tray
    branch = host._branch_widget
    indicator = tray.findChild(HistoryProgress)
    try:
        project.refresh("DriFox")
        worktree = tray.findChild(QCheckBox, "independentWorktreeChip")
        qtbot.waitUntil(lambda: branch.isVisible() and branch.text() == "dev" and worktree.isVisible(), timeout=5000)
        edit.load_history(["帮我整理这一轮的修改，列出需要验证的操作。"] * 50)
        qtbot.wait(100)
        height = tray.height()
        for _ in range(7):
            qtbot.keyClick(edit, Qt.Key.Key_Up)
        qtbot.waitUntil(lambda: indicator.isVisible() and indicator._position == 7)
        ui_capture(ui_app["tm"], "history-project-row")
        items = (project.handle, branch, worktree, indicator)
        assert all(w.isVisible() for w in items)
        centers = [w.mapTo(tray, w.rect().center()).y() for w in items]
        assert max(centers) - min(centers) <= 1
        assert tray.height() == height
        assert indicator.x() > worktree.mapTo(tray, worktree.rect().topRight()).x()
        geometry = [w.geometry() for w in items]
        for _ in range(3):
            qtbot.keyClick(edit, Qt.Key.Key_Up)
        assert indicator._position == 10 and geometry == [w.geometry() for w in items]
        qtbot.keyClick(edit, Qt.Key.Key_Escape)
        assert indicator.isHidden() and tray.height() == height
    finally:
        edit.return_from_history()
        project.refresh(host._current_project, host._is_temp_scope)
