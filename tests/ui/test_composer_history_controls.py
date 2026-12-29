"""真实整窗回看输入时不挤动两侧按钮，键鼠退出都恢复原先的附件。"""

import os

import pytest
from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtGui import QImage

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.composer_history import HistoryControls

pytestmark = pytest.mark.ui


def test_history_navigation_and_focus(ui_app, qtbot, monkeypatch, tmp_path, ui_capture):
    host = ui_app["chat_window"]
    edit = host.input_area
    qtbot.waitUntil(lambda: not host._initialization_in_progress and edit.isVisible(), timeout=30000)
    strip = host._bottom_toolbar_strip
    assert strip.findChild(HistoryControls) is None
    controls = host._composer_tray.findChild(HistoryControls)
    assert controls.isHidden()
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
        qtbot.waitUntil(controls.older.isVisible)
        assert controls._position == 1 and controls.isVisible()
        assert controls.mapTo(host, QPoint(0, controls.height())).y() <= host._input_card.mapTo(host, QPoint()).y()
        qtbot.mouseClick(controls.older, Qt.MouseButton.LeftButton)
        motion = controls._motion
        motion.setCurrentTime(45)
        progress = controls._level
        assert edit.toPlainText() == "帮我比较这两次测试的结果" and 0 < progress < 2 / 3
        qtbot.keyClick(edit, Qt.Key.Key_Down)
        assert controls._level == progress and motion.endValue() == 1 / 3
        qtbot.keyClick(edit, Qt.Key.Key_Up)
        if os.environ.get("DRIFOX_SELFTEST_OUTPUT"):
            from plugins.qt_frontend.utils import theme_mode

            original_mode = theme_mode.current_mode()
            try:
                for mode in ("light", "dark"):
                    theme_mode.set_mode(mode, save=False)
                    ui_capture(ui_app["tm"], f"history-controls-{mode}")
            finally:
                theme_mode.set_mode(original_mode, save=False)
        assert edit.window().focusWidget() is edit and start == geometry()
        qtbot.mouseClick(controls.back, Qt.MouseButton.LeftButton)
        assert not motion.state() and controls.isHidden() and edit.toPlainText() == ""
        assert start == geometry() and edit.window().focusWidget() is edit

        monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
        edit.insert_attachments([str(path)])
        before = edit.toPlainText()
        edit._enter_history_mode()
        qtbot.keyClick(edit, Qt.Key.Key_Up)
        assert not motion.state() and controls._level == 2 / 3
        # 空白区被收窄后只显示返回键，展开时恢复位置与按钮，不打断编辑。
        original_width = controls.maximumWidth()
        try:
            controls.setMaximumWidth(controls._key_width + 5)
            qtbot.waitUntil(lambda: controls.older.isHidden())
            assert controls._caption.isEmpty() and controls.back.isVisible()
            assert controls.rect().contains(controls.back.geometry())
        finally:
            controls.setMaximumWidth(original_width)
        qtbot.waitUntil(controls.newer.isVisible)
        assert start == geometry() and controls._level == 2 / 3
        qtbot.mouseClick(controls.newer, Qt.MouseButton.LeftButton)
        qtbot.keyClick(edit, Qt.Key.Key_Escape)
        assert edit.toPlainText() == before and edit.inline_file_paths() == [str(path)]
        assert host._attachments == [str(path)] and controls._position == 0
        edit._enter_history_mode()
        edit.insertPlainText("。")
        assert controls.back.isHidden() and edit.toPlainText().endswith("。")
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
        controls = host._composer_tray.findChild(HistoryControls)
        qtbot.waitUntil(controls.isVisible)
        assert (
            controls.mapTo(host, QPoint(0, controls.height())).y() <= host._attach_container.mapTo(host, QPoint()).y()
        )
        ui_capture(ui_app["tm"], "history-above-attachment")
        switch(ids[1])
        assert edit._history_index == -1 and controls.isHidden()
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
        controls = host._composer_tray.findChild(HistoryControls)
        assert controls.newer.isEnabled() and "返回" in controls.newer.toolTip()
        qtbot.mouseClick(controls.newer, Qt.MouseButton.LeftButton)
        assert edit._history_index == -1 and not controls._position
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
    controls = tray.findChild(HistoryControls)
    try:
        edit._enter_history_mode()
        tray.mount_members(members)
        qtbot.waitUntil(lambda: controls.isVisible() and controls.y() > members.geometry().bottom())
        registry.register_slot_entry(
            "toolbar:composer_tray",
            "history-test",
            "history-test",
            payload=lambda host: QPushButton("插件入口"),
            metadata={"scope": "all"},
        )
        qtbot.waitUntil(lambda: tray._plugins is not None and tray._plugins.isVisible())
        tray.unmount_members(members)
        qtbot.waitUntil(lambda: controls.y() > tray._plugins.geometry().bottom())
        assert controls.newer.isVisible() and controls.back.isVisible()
        tray.set_suspended(True)
        assert not controls.isVisible()
        tray.set_suspended(False)
        assert controls.isVisible() and controls._position == 1
    finally:
        tray.set_suspended(False)
        tray.unmount_members(members)
        registry.unload_plugin("history-test")
        edit.return_from_history()
        members.deleteLater()
