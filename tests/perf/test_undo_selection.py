"""大量文件的逐项勾选只更新数量。提交前仍以真实选中项和快照为准。"""

from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets.file_undo_review import FileUndoReview


@pytest.mark.perf
def test_undo_selection_does_not_scan_unrelated_files(qtbot, monkeypatch, tmp_path):
    owner = QWidget()
    qtbot.addWidget(owner)
    owner._get_current_workdir = lambda: tmp_path
    owner._current_session_id = "session"
    monkeypatch.setattr(FileUndoReview, "_preview_file", lambda *_: None)

    def state(self, path):
        if path.endswith("lost"):
            raise FileNotFoundError
        return None, (1, 1, 1)

    monkeypatch.setattr(FileUndoReview, "_state", state)
    files = [{"file_path": str(tmp_path / str(i))} for i in range(5000)]
    review = FileUndoReview(owner, owner, [*files, files[0], {"file_path": str(tmp_path / "lost")}])
    scans = []
    read = review._selected_paths

    def scan():
        scans.append(True)
        return read()

    monkeypatch.setattr(review, "_selected_paths", scan)
    samples = []
    for i in range(40):
        item = review.files.item(i)
        start = perf_counter()
        item.setCheckState(Qt.Unchecked)
        samples.append((perf_counter() - start) * 1000)
    print(f"五千文件单项勾选 中位 {median(samples):.3f} ms  最慢 {max(samples):.3f} ms")
    assert review.select_all.checkState() == Qt.PartiallyChecked
    assert "4960 / 5000" in review.select_all.text()
    assert not scans
    review.select_all.click()
    assert len(read()) == 5000 and review.select_all.checkState() == Qt.Checked
    review.select_all.click()
    assert not read() and not review.restore.isEnabled()
    review.files.item(12).setCheckState(Qt.Checked)
    assert read() == {files[12]["file_path"]} and review.restore.isEnabled()
    review.close_review()
