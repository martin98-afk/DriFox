"""从 Qt 窗口投递文件拖放，覆盖真实子控件命中、跨区转移和模态新建项目。"""

from pathlib import Path

import pytest
from PyQt5.QtCore import QMimeData, QPoint, QPointF, Qt, QTimer, QUrl
from PyQt5.QtGui import QDragEnterEvent, QDragLeaveEvent, QDragMoveEvent, QDropEvent
from PyQt5.QtWidgets import QApplication

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.widgets.file_drop import FileDropOverlay
from plugins.qt_frontend.widgets.new_project_dialog import NewProjectDialog

pytestmark = pytest.mark.ui


def _send(window, kind, target, mime, point=None):
    pos = target.mapTo(window, point if point is not None else target.rect().center())
    args = Qt.CopyAction | Qt.MoveAction, mime, Qt.LeftButton, Qt.ShiftModifier
    event = kind(QPointF(pos) if kind is QDropEvent else pos, *args)
    QApplication.sendEvent(window.windowHandle(), event)
    if event.isAccepted():
        assert event.dropAction() == Qt.CopyAction
    return event.isAccepted()


def _leave(window):
    QApplication.sendEvent(window.windowHandle(), QDragLeaveEvent())


def _visible_overlays(window):
    return [layer for layer in window.findChildren(FileDropOverlay) if layer.isVisible()]


def test_chat_drop_across_composer_and_margins(ui_app, qtbot, tmp_path, ui_capture):
    from tests.ui.test_history_first_paint import _reset_to_empty_session

    tm, chat = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(chat)
    edit, area = chat.input_area, tm._chat_wrapper
    size, workbench_visible = tm.size(), tm.is_workbench_visible()
    paths = [tmp_path / name for name in ("第一份.txt", "第二份.txt")]
    for path in paths:
        path.touch()
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(p)) for p in [*paths, paths[0], tmp_path / "已删除"]])
    chat._clear_attachments()
    edit.setPlainText("请比较")
    edit.selectAll()
    try:
        tm.set_workbench_visible(False, animate=False)
        tm.resize(1660, 800)
        qtbot.waitUntil(lambda: area.width() > chat.width() + 30)
        edge = QPoint(5, area.height() // 2)
        assert _send(tm, QDragEnterEvent, area, mime, edge)
        (layer,) = _visible_overlays(tm)
        assert layer.parentWidget() is area and layer.geometry() == area.rect()
        assert layer.accessibleDescription() == "2 个文件"
        assert layer.testAttribute(Qt.WA_TransparentForMouseEvents)
        assert _send(tm, QDragMoveEvent, chat.chat_scroll_area.viewport(), mime)
        assert _send(tm, QDragMoveEvent, edit.viewport(), mime)
        assert _visible_overlays(tm) == [layer] and not chat._attachments
        assert _send(tm, QDragMoveEvent, area, mime, edge)
        ui_capture(tm, "chat-file-drag", delay=50)
        assert _send(tm, QDropEvent, area, mime, edge)
        assert not _visible_overlays(tm)
        assert chat._attachments == [str(p) for p in paths]
        assert edit.toPlainText() == "请比较[[第一份.txt]] [[第二份.txt]] "
        edit.undo()
        assert edit.toPlainText() == "请比较" and not chat._attachments
        assert _send(tm, QDragEnterEvent, edit.viewport(), mime)
        _leave(tm)
        assert not _visible_overlays(tm) and not chat._attachments

        tm.set_workbench_visible(True, animate=False)
        qtbot.waitUntil(tm.workbench_panel.isVisible)
        assert _send(tm, QDragEnterEvent, area, mime)
        assert not _send(tm, QDragMoveEvent, tm.workbench_panel, mime)
        assert not _visible_overlays(tm)
        _leave(tm)
        mime.setUrls([QUrl("https://example.org/document")])
        assert not _send(tm, QDragEnterEvent, area, mime, edge)
        assert not _visible_overlays(tm)
    finally:
        _leave(tm)
        tm.set_workbench_visible(workbench_visible, animate=False)
        tm.resize(size)
        chat._clear_input_area()
        chat._clear_attachments()


def test_conversation_drop_and_disappearing_file(ui_app, ui_session, tmp_path, ui_capture):
    chat, tm = ui_session, ui_app["tm"]
    edit = chat.input_area
    path = tmp_path / "项目说明.md"
    path.touch()
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(path))])
    viewport = chat.chat_scroll_area.viewport()
    try:
        assert _send(tm, QDragEnterEvent, viewport, mime)
        (layer,) = _visible_overlays(tm)
        assert layer.accessibleDescription() == path.name
        ui_capture(tm, "conversation-file-drag", delay=50)
        assert _send(tm, QDropEvent, viewport, mime)
        assert chat._attachments == [str(path)] and edit.inline_file_paths() == [str(path)]
        edit.undo()
        assert _send(tm, QDragEnterEvent, edit.viewport(), mime)
        path.unlink()
        assert not _send(tm, QDropEvent, edit.viewport(), mime)
        assert not _visible_overlays(tm) and not chat._attachments and not edit.toPlainText()
    finally:
        _leave(tm)
        chat._clear_input_area()
        chat._clear_attachments()


@pytest.mark.parametrize("mode", ["native", "tree", "web"])
def test_folder_drop_on_history_opens_project(ui_app, qtbot, tmp_path, ui_capture, monkeypatch, mode):
    from plugins.qt_frontend.widgets.tab_panel import PANEL_MODE_TREE

    web = mode == "web"
    tm, chat = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    registry = UIPluginRegistry.get_instance()
    plugin = "history-manager"
    loaded = registry.is_loaded(plugin)
    panel = tm._tab_panel
    old_mode = panel.current_mode()
    prior = chat._current_project, chat.input_area.toPlainText(), chat._attachments.copy()
    folders = [tmp_path / "星野相册"]
    if web:
        folders.append(tmp_path / "素材库")
    for path in folders:
        path.mkdir()
    file = tmp_path / "备注.md"
    file.touch()
    mime = QMimeData()
    observed = []

    def inspect_dialog():
        for dialog in tm.findChildren(NewProjectDialog):
            if dialog.isVisible():
                timer.stop()
                try:
                    observed.append((dialog.project_name, dialog.workspaces))
                    if web:
                        ui_capture(dialog.widget, "history-folder-new-project", delay=50)
                finally:
                    dialog.reject()

    timer = QTimer()
    timer.timeout.connect(inspect_dialog)
    try:
        if web:
            assert registry.ensure_plugin_loaded(plugin, Path(__file__).resolve().parents[2] / "plugins" / plugin)
            tm._update_shared_launcher()
            qtbot.waitUntil(
                lambda: panel._history_page is not None and panel._history_page._frame_received, timeout=15000
            )
            target = panel._history_host
        elif mode == "tree":
            monkeypatch.setattr(panel, "_warn_tree_mode_in_dev", lambda: None)
            panel.set_mode(PANEL_MODE_TREE, persist=False)
            target = panel._tree_scroll.viewport()
        else:
            target = panel._scroll_area.viewport()
        assert target.isVisible()
        mime.setUrls([QUrl.fromLocalFile(str(file))])
        assert not _send(tm, QDragEnterEvent, target, mime)
        assert not _visible_overlays(tm)
        _leave(tm)
        items = [*folders, file, folders[0]] if web else folders
        mime.setUrls([QUrl.fromLocalFile(str(p)) for p in items])
        assert _send(tm, QDragEnterEvent, tm._chat_wrapper, mime)
        assert _send(tm, QDragMoveEvent, target, mime)
        (layer,) = _visible_overlays(tm)
        assert layer.parentWidget() is target and layer.geometry() == target.rect()
        assert layer.accessibleDescription() == ("2 个文件夹" if web else "星野相册")
        if web:
            ui_capture(tm, "history-folder-drag", delay=50)
        timer.start(50)
        assert _send(tm, QDropEvent, target, mime)
        assert not _visible_overlays(tm)
        qtbot.waitUntil(lambda: bool(observed))
        assert observed == [("星野相册", [str(p) for p in folders])]
        assert prior == (chat._current_project, chat.input_area.toPlainText(), chat._attachments)
        assert "星野相册" not in chat.history_manager.get_projects()
    finally:
        timer.stop()
        _leave(tm)
        if panel.current_mode() != old_mode:
            panel.set_mode(old_mode, persist=False)
        if web and not loaded:
            registry.unload_plugin(plugin)
            tm._update_shared_launcher()
