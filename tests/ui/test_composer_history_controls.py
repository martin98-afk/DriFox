"""真实整窗回看输入时不挤动两侧按钮，键鼠退出都恢复原先的附件。"""

import pytest
from PyQt5.QtCore import QPoint, Qt

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.composer_history import HistoryControls

pytestmark = pytest.mark.ui


def test_history_navigation_and_focus(ui_app, qtbot, monkeypatch, tmp_path, ui_capture):
    host = ui_app["chat_window"]
    edit = host.input_area
    qtbot.waitUntil(lambda: not host._initialization_in_progress and edit.isVisible(), timeout=30000)
    strip = host._bottom_toolbar_strip
    controls = strip.findChild(HistoryControls)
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
        assert controls._position == 1 and controls.older.isVisible()
        qtbot.mouseClick(controls.older, Qt.MouseButton.LeftButton)
        motion = controls._motion
        motion.setCurrentTime(45)
        progress = controls._level
        assert edit.toPlainText() == "帮我比较这两次测试的结果" and 0 < progress < 2 / 3
        qtbot.keyClick(edit, Qt.Key.Key_Down)
        assert controls._level == progress and motion.endValue() == 1 / 3
        qtbot.keyClick(edit, Qt.Key.Key_Up)
        ui_capture(ui_app["tm"], "history-controls")
        assert edit.window().focusWidget() is edit and start == geometry()
        qtbot.mouseClick(controls.back, Qt.MouseButton.LeftButton)
        assert not motion.state() and controls.back.isHidden() and edit.toPlainText() == ""
        assert start == geometry() and edit.window().focusWidget() is edit

        monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
        edit.insert_attachments([str(path)])
        before = edit.toPlainText()
        edit._enter_history_mode()
        qtbot.keyClick(edit, Qt.Key.Key_Up)
        assert not motion.state() and controls._level == 2 / 3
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


def test_preview_does_not_replace_unsent_draft_on_switch(ui_app, qtbot, tmp_path, monkeypatch):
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
        switch(ids[1])
        assert edit._history_index == -1
        switch(ids[0])
        assert (edit.toPlainText(), host._attachments) == ("", paths[:1])
        qtbot.keyClick(edit, Qt.Key.Key_Up)
        edit.insertPlainText("，补充")
        switch(ids[1])
        switch(ids[0])
        assert (edit.toPlainText(), host._attachments) == ("上次的提问，补充", paths[1:])
    finally:
        host._clear_input_area()
        host._clear_attachments()
        _reset_to_empty_session(host)
