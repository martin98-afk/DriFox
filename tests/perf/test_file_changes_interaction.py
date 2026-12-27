"""消息底部更改列表与文件撤销窗口的交互耗时。"""

from importlib import import_module
from time import perf_counter

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtWidgets import QScrollArea, QWidget

from tests.perf.test_bulk_ui_actions import _measure
from tools.eol_guard import write_text_keep_eol

pytestmark = pytest.mark.perf


def test_change_panel(qtbot, qapp, tmp_path):
    module = import_module("plugins.system-file-changes.ui.changes_panel")
    area = QScrollArea()
    qtbot.addWidget(area)
    area._get_current_workdir = lambda: tmp_path
    area.setWidgetResizable(True)
    area.resize(640, 450)
    panel = module.FileChangesPanel(area)
    rows = [
        dict(path=str(tmp_path / "pkg" / f"model_{i:03}.py"), additions=5, deletions=0, operations=[])
        for i in range(160)
    ]
    panel.set_changes(rows, area, "s")
    area.setWidget(panel)
    area.show()
    qapp.processEvents()
    start = perf_counter()
    panel.toggle_files()
    dispatch_ms = 1000 * (perf_counter() - start)
    qtbot.waitUntil(lambda: panel.files.count() == len(rows))
    area.grab()
    print(f"160 文件首次展开派发 {dispatch_ms:.2f} ms  末行可用 {(perf_counter() - start) * 1000:.2f} ms")

    def refresh():
        nonlocal rows
        rows = [*rows[:-1], dict(rows[-1], additions=rows[-1]["additions"] + 1)]
        panel.set_changes(rows, area, "s")
        assert panel.files.count() == len(rows)
        area.grab()

    _measure("展开时更新一条文件统计", refresh, qapp, rounds=10)
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def test_switch_undo_preview(qtbot, qapp, tmp_path, monkeypatch):
    from plugins.qt_frontend.widgets import file_undo_review

    host = QWidget()
    qtbot.addWidget(host)
    host._get_current_workdir = lambda: tmp_path
    host._current_session_id = "s"
    host.FILE_SNAPSHOT_MAX_BYTES = 5 * 1024 * 1024
    ops = []
    for i in range(2):
        target, backup = tmp_path / f"file-{i}.py", tmp_path / f"{i}.bak"
        for path, value in [(target, "changed"), (backup, "previous")]:
            write_text_keep_eol(path, "".join(f"name_{j} = '{value}_{i}'\n" for j in range(24000)))
        ops.append(dict(file_path=str(target), backup_path=str(backup)))

    reports = []
    monkeypatch.setattr(file_undo_review.DiffReviewView, "load_report", lambda self, html: reports.append(len(html)))
    review = file_undo_review.FileUndoReview(host, host, ops)
    qtbot.waitUntil(lambda: bool(reports))
    durations, landed = [], []
    for i in range(8):
        start = perf_counter()
        review.files.setCurrentRow(1 - i % 2)
        durations.append(1000 * (perf_counter() - start))
        qtbot.waitUntil(lambda: len(reports) > i + 1)
        landed.append(1000 * (perf_counter() - start))
    print("切换 2.4 万行撤销预览，派发 / 报告就绪 ms", [(round(a, 2), round(b, 2)) for a, b in zip(durations, landed)])
    assert min(reports) > 500000
    review.close_review()
