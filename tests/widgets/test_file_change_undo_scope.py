"""卡片被重新绑定或操作快照失效后，旧确认不得写回工作区。"""

from importlib import import_module
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5.QtCore import pyqtSignal
from PyQt5.QtWidgets import QWidget

from plugins.foundation.utils.file_operation_recorder import FileOperationRecorder
from plugins.qt_frontend.widgets import file_undo_review

panel_module = import_module("plugins.system-file-changes.ui.changes_panel")
undo_module = import_module("plugins.system-file-changes.ui.undo")


@pytest.fixture
def case(qtbot, tmp_path, monkeypatch):
    class Preview(QWidget):
        loadFinished = pyqtSignal(bool)

        def __init__(self, parent, root):
            super().__init__(parent)

    def owner(name):
        window = QWidget()
        qtbot.addWidget(window)
        window._window_id = name
        window._current_session_id = f"sid-{name}"
        window._current_session_id_for_extras = lambda: window._current_session_id
        window._get_current_workdir = lambda: tmp_path
        window.FILE_SNAPSHOT_MAX_BYTES = 0
        window._show_undo_result = Mock()
        return window

    a, b = owner("a"), owner("b")
    target = tmp_path / "sample.py"
    backup = tmp_path / "old.bak"
    target.write_bytes(b"new\n")
    backup.write_bytes(b"old\n")
    backup.with_suffix(".after.bak").write_bytes(b"new\n")
    op = dict(file_path=str(target), backup_path=str(backup), call_id="edit")
    row = dict(path=str(target), additions=1, deletions=1, operations=[op])
    scopes = []
    recorder = FileOperationRecorder(SimpleNamespace())

    def rollback(changes, selected):
        scopes.append(changes.scope_id)
        return recorder.rollback_operations(selected, keep_backups=True)

    monkeypatch.setattr(file_undo_review, "DiffReviewView", Preview)
    monkeypatch.setattr(undo_module.ChangesUndoReview, "open", lambda self: None)
    monkeypatch.setattr(panel_module.TabManagerWindow, "get_instance", lambda: None)
    monkeypatch.setattr(panel_module.Changes, "rollback", rollback)
    panel = panel_module.FileChangesPanel(a)
    panel.set_changes([row], a, a._current_session_id)
    return SimpleNamespace(panel=panel, target=target, op=op, row=row, scopes=scopes, a=a, b=b)


@pytest.mark.parametrize("change", ["owner", "session", "scope", "removed", "inline", "replacement", "mutated"])
def test_refresh_revokes_stale_undo(case, change):
    panel = case.panel
    panel.undo_changes()
    review = panel.undo_view
    host = case.a
    rows = [case.row]
    if change == "owner":
        host = case.b
        host._current_session_id = case.a._current_session_id
    elif change == "session":
        host._current_session_id = "next"
    elif change == "scope":
        host._window_id = "next"
    elif change == "removed":
        rows = []
    elif change == "inline":
        host = case.b
        rows = [dict(path="other.py", additions=1, deletions=1, inline_diff="--- a\n+++ b\n@@ -1 +1 @@\n-x\n+y")]
    elif change == "replacement":
        rows = [dict(case.row, operations=[dict(case.op, call_id="new")])]
    else:
        case.op["call_id"] = "new"
    panel.set_changes(rows, host, host._current_session_id)
    review.restore.click()
    assert case.target.read_bytes() == b"new\n" and not case.scopes
    assert review.closed and panel.undo_view is None and case.a._pending_file_undo is None


@pytest.mark.parametrize("change", ["operations", "scope", "permission", "pending"])
def test_confirmation_rechecks_scope_even_without_refresh(case, change):
    panel = case.panel
    panel.undo_changes()
    review = panel.undo_view
    if change == "operations":
        case.row["operations"].clear()
    elif change == "scope":
        case.a._window_id = "rebound"
    elif change == "permission":
        panel.undo.setEnabled(False)
    else:
        case.a._pending_file_undo = None
    review.restore.click()
    assert case.target.read_bytes() == b"new\n" and not case.scopes


def test_new_review_ignores_late_signal_and_preserves_equivalent_refresh(case):
    panel = case.panel
    panel.undo_changes()
    previous = panel.undo_view
    panel.undo_changes()
    review = panel.undo_view
    previous.confirmed.emit([case.op])
    assert previous.closed and not case.scopes
    panel.set_changes([dict(case.row, additions=2, operations=[dict(case.op)])], case.a, "sid-a")
    assert panel.undo_view is review and not review.closed
    review.restore.click()
    assert review.closed and case.scopes == ["a"] and case.target.read_bytes() == b"old\n"
    assert case.a._show_undo_result.call_args.args[0].success_count == 1
    assert case.a._pending_file_undo is None and panel.undo_view is None


@pytest.mark.parametrize("bad", [None, {}, {"file_path": "unknown"}, {"backup_path": None}, {"session_id": "other"}])
def test_incomplete_history_is_not_partially_reverted(case, bad):
    broken = dict(case.op, **bad) if bad else bad
    panel = case.panel
    panel.set_changes([dict(case.row, operations=[case.op, broken])], case.a, "sid-a")
    panel.undo_changes()
    assert not panel.undo.isEnabled() and not panel._operations()
    assert panel.undo_view is None and case.target.read_bytes() == b"new\n"


def test_cancelled_review_cannot_confirm_later(case):
    case.panel.undo_changes()
    review = case.panel.undo_view
    review.cancel.click()
    review.confirmed.emit([case.op])
    assert not case.scopes and case.target.read_bytes() == b"new\n"


@pytest.mark.parametrize("change", ["none", "rebound", "mutated"])
def test_version_check_in_flight_revalidates_undo(case, qtbot, tmp_path, monkeypatch, change):
    operations = []
    recorder = FileOperationRecorder(SimpleNamespace(record_file_operation=lambda **op: operations.append(op) or True))
    recorder._backup_base_dir = tmp_path / "backups" / "edits"
    case.target.write_bytes(b"old\n")
    with recorder.edit_transaction("sid-a", "edit", "edit", case.target, b"old\n", b"new\n"):
        case.target.write_bytes(b"new\n")
    started, release = Event(), Event()
    check = file_undo_review._review_changes

    def hold(histories):
        started.set()
        assert release.wait(5)
        return check(histories)

    monkeypatch.setattr(file_undo_review, "_review_changes", hold)
    panel = case.panel
    panel.set_changes([dict(case.row, operations=operations)], case.a, "sid-a")
    panel.undo_changes()
    review = panel.undo_view
    review.restore.click()
    task = review._checking
    try:
        qtbot.waitUntil(started.is_set)
        if change == "rebound":
            panel.set_changes([], case.b, "sid-b")
        elif change == "mutated":
            operations[0]["call_id"] = "replacement"
    finally:
        with qtbot.waitSignal(task.finished):
            release.set()
    qtbot.waitUntil(lambda: review.closed)
    if change == "none":
        assert case.scopes == ["a"] and case.target.read_bytes() == b"old\n"
    else:
        assert not case.scopes and case.target.read_bytes() == b"new\n"


def test_footer_preserves_qwidget_action_list(case):
    """文件工具栏不能覆盖 Qt 提供的快捷动作列表。"""
    from PyQt5.QtWidgets import QAction

    action = QAction("review", case.panel)
    case.panel.addAction(action)
    assert action in case.panel.actions()
    case.panel.set_changes([], case.a, case.a._current_session_id)
    assert action in case.panel.actions()
    assert not case.panel.undo.isEnabled()
