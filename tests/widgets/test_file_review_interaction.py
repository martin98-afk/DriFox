"""文件列表增量更新、跨会话切换和异步预览的竞态。"""

from importlib import import_module
from pathlib import Path
from threading import Event, get_ident
from unittest.mock import Mock

import pytest
from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import QVBoxLayout, QWidget

from plugins.qt_frontend.widgets import file_undo_review, ui_helpers
from plugins.qt_frontend.widgets.diff_report_task import DiffReportQueue
from plugins.qt_frontend.widgets.diff_snapshot import SnapshotReport
from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow
from tools.eol_guard import write_text_keep_eol

panel_module = import_module("plugins.system-file-changes.ui.changes_panel")


@pytest.fixture
def owner(qtbot, tmp_path, monkeypatch):
    # 模拟本用例的活动窗口，避免绑定到其他测试留下的标签管理器。
    host = QWidget()
    host.get_current_window = lambda: host
    monkeypatch.setattr(TabManagerWindow, "get_instance", staticmethod(lambda: host))
    host._get_current_workdir = lambda: tmp_path
    host._current_session_id = "test"
    host._current_session_id_for_extras = lambda: host._current_session_id
    host.FILE_SNAPSHOT_MAX_BYTES = 100000
    qtbot.addWidget(host)
    return host


@pytest.fixture
def changes(tmp_path):
    rows = []
    for index in range(3):
        path, backup = tmp_path / f"part{index}.py", tmp_path / f"part{index}.bak"
        write_text_keep_eol(path, f"working_{index}\n")
        write_text_keep_eol(backup, "original\n")
        write_text_keep_eol(backup.with_suffix(".after.bak"), f"snapshot_{index}\n")
        op = dict(file_path=str(path), backup_path=str(backup))
        rows.append(dict(path=str(path), additions=1, deletions=0, operations=[op]))
    return rows


@pytest.fixture
def delayed(monkeypatch):
    """把后台生成暂时挂起，断言 UI 线程在此期间仍能接收操作。"""
    started, release = Event(), Event()
    main_thread = get_ident()
    calls = []

    def delay(*args, **kwargs):
        assert get_ident() != main_thread
        calls.append((args, kwargs))
        started.set()
        assert release.wait(5)
        return args[0]

    monkeypatch.setattr(file_undo_review, "generate_diff_html", delay)
    yield started, release, calls
    release.set()


@pytest.fixture
def review(owner, changes, delayed, monkeypatch):
    class Preview(QWidget):
        loadFinished = pyqtSignal(bool)

        def __init__(self, parent, root):
            super().__init__(parent)
            self.load_report = Mock()

    monkeypatch.setattr(file_undo_review, "DiffReviewView", Preview)
    return file_undo_review.FileUndoReview(owner, owner, [row["operations"][0] for row in changes])


def test_fast_switch_only_loads_latest_file(qtbot, review, delayed):
    started, release, calls = delayed
    qtbot.waitUntil(started.is_set)
    review.files.setCurrentRow(1)
    review.files.setCurrentRow(2)
    assert len(calls) == 1 and review.pages.currentWidget() is review.notice
    release.set()
    qtbot.waitUntil(lambda: review._running_preview is None)
    review.preview.load_report.assert_called_once_with("working_2\n")
    assert len(calls) == 2 and review.pages.currentWidget() is review.notice
    review.preview.loadFinished.emit(True)
    assert review.pages.currentWidget() is review.preview


def test_stale_warning_survives_late_result(qtbot, review, delayed, changes):
    started, release, _ = delayed
    qtbot.waitUntil(started.is_set)
    write_text_keep_eol(Path(changes[0]["path"]), "external change\n")
    review.restore.click()
    assert not review.closed and "已变化" in review.notice.text()
    release.set()
    qtbot.waitUntil(lambda: review._running_preview is None)
    review.preview.loadFinished.emit(True)
    assert review.pages.currentWidget() is review.notice and "已变化" in review.notice.text()
    review.preview.load_report.assert_not_called()


def test_close_with_pending_selection_drops_both_previews(qtbot, review, delayed):
    started, release, calls = delayed
    qtbot.waitUntil(started.is_set)
    review.files.setCurrentRow(2)
    load = review.preview.load_report
    with qtbot.waitSignal(review._running_preview.finished):
        review.close_review()
        release.set()
    assert len(calls) == 1
    load.assert_not_called()


def test_file_keys_keep_focus_and_feedback_after_refresh(qtbot, monkeypatch, owner, changes):
    monkeypatch.setattr(panel_module.Animations, "motion_enabled", staticmethod(lambda: False))
    panel = panel_module.FileChangesPanel(owner)
    QVBoxLayout(owner).addWidget(panel)
    panel.set_changes(changes, owner, "test")
    owner.show()
    first, second, last = (panel.files.itemAt(i).widget() for i in range(3))
    first.setFocus()
    qtbot.waitUntil(first.hasFocus)
    qtbot.keyClick(first, Qt.Key_Down)
    assert second.hasFocus() and second._chevron.progress == 1
    assert not second._chevron._slide.state()
    panel.set_changes([changes[0], dict(changes[1], deletions=3), changes[2]], owner, "test")
    assert second.hasFocus() and second._removed.text() == "−3"
    qtbot.keyClick(second, Qt.Key_End)
    assert last.hasFocus()
    qtbot.keyClick(last, Qt.Key_Down)
    assert last.hasFocus()
    qtbot.keyClick(last, Qt.Key_Up)
    assert second.hasFocus()
    qtbot.keyClick(second, Qt.Key_Home)
    assert first.hasFocus()


def test_more_files_clips_rows_and_reverses(qtbot, monkeypatch, owner, changes):
    monkeypatch.setattr(panel_module.Animations, "motion_enabled", staticmethod(lambda: True))
    panel = panel_module.FileChangesPanel(owner)
    QVBoxLayout(owner).addWidget(panel, 0, Qt.AlignTop)
    owner.resize(660, 760)
    rows = changes + [dict(changes[0], path=f"extra{i}.py") for i in range(5)]
    panel.set_changes(rows, owner, "test")
    owner.show()
    qtbot.waitExposed(owner)
    first = panel.files.itemAt(0).widget()
    pitch = panel.files.itemAt(1).widget().y() - first.y()
    closed = panel.more.y()
    positions = []
    panel.heightChanged.connect(lambda: positions.append(panel.sizeHint().height()))
    panel.more.setFocus()
    qtbot.keyClick(panel.more, Qt.Key_Space)
    motion = panel._file_motion
    motion.pause()
    qtbot.waitUntil(lambda: panel.files.count() == len(rows))
    motion.setCurrentTime(motion.duration() // 3)
    qtbot.waitUntil(lambda: panel.more.y() > closed)
    full = closed + 5 * pitch
    assert closed < panel.more.y() < full
    assert [panel.files.itemAt(i).widget().y() for i in range(8)] == [first.y() + i * pitch for i in range(8)]
    mid = panel.sizeHint().height()
    panel.more.click()
    assert abs(panel.sizeHint().height() - mid) <= 1
    qtbot.waitUntil(lambda: panel.files.count() == 3 and panel.more.y() == closed)
    assert first is panel.files.itemAt(0).widget()
    assert len(set(positions)) >= 3

    panel.more.click()
    qtbot.waitUntil(lambda: panel.more.y() == full and motion.state() == motion.Stopped)
    panel.more.click()
    motion.pause()
    motion.setCurrentTime(motion.duration() // 3)
    qtbot.waitUntil(lambda: panel.more.y() < full)
    panel.set_changes([dict(rows[0], additions=7), *rows[1:]], owner, "test")
    assert first._added.text() == "+7"
    assert panel.files.count() == 8 and panel.more.y() > closed
    panel.more.click()
    qtbot.waitUntil(lambda: panel.more.y() == full and motion.state() == motion.Stopped)
    monkeypatch.setattr(panel_module.Animations, "motion_enabled", staticmethod(lambda: False))
    panel.more.click()
    assert panel.files.count() == 3
    panel.more.click()
    qtbot.waitUntil(lambda: panel.files.count() == len(rows))
    assert panel.sizeHint().height() >= full


def test_keeps_updated_row_and_cancels_pending_batches(qtbot, monkeypatch, owner, changes):
    panel = panel_module.FileChangesPanel(owner)
    rows = [*changes, *[dict(changes[0], path=f"new{i}") for i in range(64)]]
    panel.set_changes(rows, owner, "test")
    row = panel.files.itemAt(0).widget()
    # 每次检查预算都超时，确保测试在任何机器上都能截获中间帧。
    ticks = iter(range(10000))
    monkeypatch.setattr(panel_module, "perf_counter", lambda: next(ticks))
    panel.more.click()
    assert 3 < panel.files.count() < len(rows) and panel._row_timer.isActive()
    rows = [dict(rows[0], additions=0, deletions=4, operations=changes[1]["operations"]), *rows[1:]]
    panel.set_changes(rows, owner, "test")
    panel.more.click()
    assert panel.files.count() == 3 and not panel._row_timer.isActive()
    assert panel.files.itemAt(0).widget() is row
    assert row._added.isHidden() and row._removed.text() == "−4" and not row._removed.isHidden()
    monkeypatch.setattr(panel, "_queue_diff", Mock())
    with qtbot.waitSignal(row.activated) as result:
        qtbot.keyClick(row, Qt.Key_Space)
    assert result.args == [rows[0]]
    panel.more.click()
    panel.deactivate()
    assert not panel._row_timer.isActive()
    panel.set_changes(rows, owner, "test")
    qtbot.waitUntil(lambda: panel.files.count() == len(rows))
    panel.set_changes(changes[:2], owner, "test")
    assert panel.files.count() == 2 and panel.more.isHidden()


@pytest.mark.parametrize("cancel", ["switch", "background", "deactivate", "none"])
def test_open_diff_in_order_once_and_only_in_original_session(qtbot, monkeypatch, owner, changes, cancel):
    started, release = Event(), Event()
    original = ui_helpers.generate_multi_file_diff_html
    main_thread = get_ident()

    def generate(*args, **kwargs):
        assert get_ident() != main_thread
        started.set()
        assert release.wait(5)
        return original(*args, **kwargs)

    viewer = Mock()
    monkeypatch.setattr(ui_helpers, "generate_multi_file_diff_html", generate)
    monkeypatch.setattr(ui_helpers, "show_diff_viewer", viewer)
    panel = panel_module.FileChangesPanel(owner)
    panel.set_changes(changes, owner, "test")
    try:
        row = panel.files.itemAt(0).widget()
        qtbot.keyClick(row, Qt.Key_Return)
        qtbot.waitUntil(started.is_set)
        qtbot.keyClick(row, Qt.Key_Return)
        panel.diff.click()
        viewer.assert_not_called()
        assert len(panel._reports._pending) == 2
        if cancel == "switch":
            owner._current_session_id = "other"
        elif cancel == "background":
            owner.get_current_window = lambda: None
        elif cancel == "deactivate":
            panel.deactivate()
    finally:
        release.set()
    qtbot.waitUntil(lambda: not panel._reports._pending)
    if cancel == "none":
        assert [c.kwargs["title"] for c in viewer.call_args_list] == ["part0.py", "差异审阅"]
        first, second = [c.args[1] for c in viewer.call_args_list]
        assert isinstance(first, SnapshotReport) and list(first.snapshots) == [changes[0]["path"]]
        assert len(second.snapshots) == 3
    else:
        viewer.assert_not_called()


def test_servo_undo_page_follows_selected_file(qtbot, owner, changes):
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    if servo_host_path() is None:
        pytest.skip("需要本地 Servo 宿主")
    review = file_undo_review.FileUndoReview(owner, owner, [row["operations"][0] for row in changes])
    review.open()
    try:
        for index in (0, 2, 1):
            review.files.setCurrentRow(index)
            assert review.pages.currentWidget() is review.notice
            qtbot.waitUntil(lambda: review.pages.currentWidget() is review.preview, timeout=15000)
            result = []
            review.preview.runJavaScript("document.body.textContent", result.append)
            qtbot.waitUntil(lambda: bool(result))
            assert f"working_{index}" in result[0]
            assert f"working_{(index + 1) % 3}" not in result[0]
    finally:
        review.close_review()


def test_session_report_uses_disk_instead_of_after_snapshot(qtbot, monkeypatch, owner, changes):
    viewer = Mock()
    monkeypatch.setattr(ui_helpers, "show_diff_viewer", viewer)
    queue = DiffReportQueue(owner)
    queue.request(owner, "test", changes[0]["operations"], working_tree=True)
    qtbot.waitUntil(lambda: bool(viewer.call_count))
    html = viewer.call_args.args[1]
    assert "working_0" in html and "snapshot_0" not in html and not isinstance(html, SnapshotReport)

@pytest.mark.parametrize("cancel", [False, True])
def test_session_report_entry_uses_scoped_backend_off_gui_thread(qtbot, monkeypatch, owner, changes, cancel):
    from types import SimpleNamespace
    from plugins.qt_frontend.widgets.conversation.message_batches_mixin import MessageBatchMixin

    started, release = Event(), Event()
    main_thread = get_ident()
    calls = []

    def operations(sid):
        calls.append(sid)
        assert get_ident() != main_thread
        started.set()
        assert release.wait(5)
        return changes[0]["operations"]

    owner.backend = SimpleNamespace(file_recorder=SimpleNamespace(get_all_operations_for_session=operations))
    owner.session_store = Mock(side_effect=AssertionError("前端不得构造存储记录器"))
    viewer = Mock()
    monkeypatch.setattr(ui_helpers, "show_diff_viewer", viewer)
    try:
        MessageBatchMixin._open_diff_viewer(owner)
        qtbot.waitUntil(started.is_set)
        MessageBatchMixin._open_diff_viewer(owner)
        assert calls == ["test"]
        if cancel:
            owner._current_session_id = "another"
    finally:
        release.set()
    qtbot.waitUntil(lambda: not owner._session_diff_reports._pending)
    if cancel:
        viewer.assert_not_called()
    else:
        viewer.assert_called_once()
        assert "working_0" in viewer.call_args.args[1]
