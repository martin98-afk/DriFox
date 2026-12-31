"""分享历史的批量交接、增量搜索和下载一致性。"""

from importlib import import_module
from io import BytesIO
from pathlib import Path
from threading import get_ident
from unittest.mock import Mock
from urllib import request

import pytest
from PyQt5.QtCore import QThreadPool, Qt

ui = import_module("plugins.share-history.ui.cards")
db = import_module("plugins.share-history.ui.db")


def test_queued_load_hands_over_original_rows(qtbot, monkeypatch):
    records = [{"id": 1, "extra_info": {"project": "DriFox"}}]
    monkeypatch.setattr(ui, "get_records", lambda limit: records)
    worker = ui._LoadWorker()
    received = []
    worker.finished.connect(received.append, Qt.ConnectionType.QueuedConnection)
    pool = QThreadPool.globalInstance()
    assert pool is not None
    pool.start(worker.run)
    qtbot.waitUntil(lambda: bool(received))
    assert received[0] is records


def test_search_narrows_previous_hits_and_expands_after_edit(qtbot, monkeypatch):
    class Counted(dict):
        reads = 0

        def get(self, *args):
            self.reads += 1
            return super().get(*args)

    monkeypatch.setattr(ui, "records_signature", lambda: None)
    card = ui.ShareHistoryCard()
    qtbot.addWidget(card)
    other = Counted(id=2, title="其他", file_path="/documents/report.json", format="drifox_project")
    rows = [
        dict(id=1, title="Straße", file_path=r"C:\docs\Draft.md", format="md", extra_info={"project": "图表"}),
        other,
        dict(id=3, title="Straßenbahn", created_at="2026-12", upload_url="https://example.test/record"),
    ]
    card._on_records_loaded(rows)

    def matches(query):
        card._search_input.setText(query)
        return card._content._records

    assert matches("STRASSE") == [rows[0], rows[2]]
    other.reads = 0
    assert matches("strasse 图表 Markdown draft") == [rows[0]]
    assert other.reads == 0
    assert matches("strasse") == [rows[0], rows[2]]
    assert matches("STRASSEnbahn 2026 有链接 example.test") == [rows[2]]
    assert matches("项目包 report") == [other]
    assert matches("documents") == []
    assert matches("documents追加") == []
    assert matches("") == rows


@pytest.mark.parametrize("failure", [None, "short", "interrupt"])
def test_stream_download_bounds_reads_and_discards_partial_files(monkeypatch, tmp_path, failure):
    payload = b"abc" * 800_000
    reads = []
    partials = []

    class Response(BytesIO):
        length = len(payload) + int(failure == "short")

        def read(self, size: int | None = -1):
            reads.append(size)
            partials.append(target.exists())
            if failure == "interrupt" and len(reads) == 2:
                raise TimeoutError("模拟中断")
            return super().read(size)

    monkeypatch.setattr(request, "urlopen", lambda *args, **kwargs: Response(payload))
    target = tmp_path / "项目.json"
    worker = ui._DownloadWorker("https://example.test/项目.json", str(target))
    completed, errors = [], []
    worker.finished.connect(completed.append)
    worker.error.connect(errors.append)
    worker.run()
    if failure:
        assert errors and not completed and not list(tmp_path.iterdir())
    else:
        assert completed == [str(target)] and not errors
        assert target.read_bytes() == payload
    assert not any(partials)
    assert len(reads) > 1 and all(0 < size <= 1024 * 1024 for size in reads)


@pytest.mark.parametrize("change", ["none", "replace", "delete", "duplicate"])
def test_download_persists_off_ui_thread_only_for_same_record(qtbot, monkeypatch, tmp_path, change):
    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(ui.InfoBar, "success", Mock())
    monkeypatch.setattr(ui.InfoBar, "error", Mock())
    record = dict(id=1, sync_id="before", title="会话", format="json", upload_url="https://example.test/a")
    assert db._save_records([record])
    replacement = dict(record, sync_id="after", type="project")
    rows = {"none": [record], "replace": [replacement], "delete": [], "duplicate": [record, replacement]}[change]
    threads = []

    def download(*args, **kwargs):
        if change != "none":
            assert db._save_records(rows)
        return BytesIO(b"{}")

    def persist(*args, **kwargs):
        threads.append(get_ident())
        return db.update_record_file_path(*args, **kwargs)

    monkeypatch.setattr(ui, "update_record_file_path", persist)
    monkeypatch.setattr(request, "urlopen", download)
    row = ui._RecordItem(record.copy())
    qtbot.addWidget(row)
    imported = []
    row.imported.connect(lambda rid, path: imported.append((rid, path)))
    row._download_file(record["upload_url"], mode="import")
    qtbot.waitUntil(lambda: row._download_worker is None)
    if change == "none":
        path = db.get_records()[0]["file_path"]
        assert Path(path).read_bytes() == b"{}"
        assert imported == [(1, path)]
        ui.InfoBar.success.assert_called_once()
    else:
        assert db.get_records() == rows
        assert not imported
        ui.InfoBar.success.assert_not_called()
        ui.InfoBar.error.assert_called_once()
    assert len(threads) == 1 and threads[0] != get_ident()


def test_directory_in_old_path_does_not_dispatch_import(qtbot, monkeypatch, tmp_path):
    record = dict(id=1, title="会话", format="json", file_path=str(tmp_path), upload_url="https://example.test/a")
    row = ui._RecordItem(record)
    qtbot.addWidget(row)
    monkeypatch.setattr(ui.QMessageBox, "question", Mock(return_value=ui.QMessageBox.Yes))
    download = Mock()
    monkeypatch.setattr(row, "_download_file", download)
    imported = Mock()
    row.imported.connect(imported)
    row._on_import_clicked()
    imported.assert_not_called()
    download.assert_called_once_with(record["upload_url"], mode="import")


def test_download_preserves_name_collision_without_hard_links(monkeypatch, tmp_path):
    import os

    existing = tmp_path / "项目.json"
    existing.write_bytes(b"first")
    monkeypatch.setattr(os, "link", Mock(side_effect=OSError("不支持硬链接")))
    monkeypatch.setattr(request, "urlopen", lambda *args, **kwargs: BytesIO(b"second"))
    worker = ui._DownloadWorker("https://example.test/record.json", str(existing))
    worker.run()
    assert existing.read_bytes() == b"first"
    assert (tmp_path / "项目 (1).json").read_bytes() == b"second"


@pytest.mark.parametrize("mode", ["import", "download"])
def test_filtered_download_reevaluates_filename_without_reloading(qtbot, tmp_path, monkeypatch, mode):
    monkeypatch.setattr(ui.InfoBar, "success", Mock())
    monkeypatch.setattr(ui, "records_signature", lambda: None)
    imported = Mock()
    card = ui.ShareHistoryCard(context={"capabilities": {"session.history.write": {"import": imported}}})
    qtbot.addWidget(card)
    record = dict(id=1, title="会话", format="json", file_path="old-name.json", upload_url="https://example.test/a")
    card._on_records_loaded([record])
    card._search_input.setText("old-name")
    row = card._content._rows[id(record)]
    row._download_mode = mode
    path = tmp_path / "new-name.json"
    path.write_bytes(b"{}")
    row._on_download_done(str(path), 1)
    assert card._status_lb.text() == "0 / 1"
    assert card._content._records == []
    assert card._worker is None
    card._search_input.setText("new-name")
    assert card._content._records == [record]
    assert imported.call_count == int(mode == "import")


@pytest.mark.parametrize("mode", ["import", "download"])
def test_old_download_signal_cannot_mutate_reused_row(qtbot, tmp_path, monkeypatch, mode):
    monkeypatch.setattr(ui.InfoBar, "success", Mock())
    monkeypatch.setattr(ui, "records_signature", lambda: None)
    imported = Mock()
    card = ui.ShareHistoryCard(context={"capabilities": {"project.write": {"drop_file": imported}}})
    qtbot.addWidget(card)
    original = dict(id=1, title="原记录", format="json", upload_url="https://example.test/a")
    card._on_records_loaded([original])
    row = card._content._rows[id(original)]
    row._download_mode = mode
    row._download_worker = Mock()
    replacement = dict(id=1, title="新记录", format="drifox_project", type="project")
    card._on_records_loaded([replacement])
    path = tmp_path / "original.json"
    path.write_bytes(b"{}")
    row._on_download_done(str(path), 1)
    assert "file_path" not in replacement
    imported.assert_not_called()


def test_row_index_handles_sparse_and_full_measurements():
    from bisect import bisect_right
    from itertools import accumulate
    from random import Random

    offsets = import_module("plugins.share-history.ui.record_viewport")._RowOffsets
    random = Random(20261231)
    for count in (0, 7, 512, 4097):
        index = offsets(count, 100)
        heights = [100] * count
        rows = list(range(count))
        random.shuffle(rows)
        for group in (rows[:3], rows[3:], rows[:5]):
            for row in group:
                delta = random.randint(-32, 90)
                heights[row] += delta
                index.add(row, delta)
            expected = list(accumulate(heights, initial=6))
            assert list(index) == expected
            for y in expected[:: max(1, count // 100)] + [expected[-1]]:
                for pixel in (y - 1, y, y + 1):
                    assert index.bisect_right(pixel) == bisect_right(expected, pixel)


def test_refresh_does_not_rescan_records_when_no_download_is_pending(qtbot):
    class Counted(list):
        def __iter__(self):
            raise AssertionError("没有下载时不需要遍历全部记录")

    card = ui.ShareHistoryCard()
    qtbot.addWidget(card)
    card._content.reset_records(Counted([{"id": 1}]))


def test_download_long_title_keeps_extension_and_valid_text(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(ui.InfoBar, "success", Mock())
    monkeypatch.setattr(ui.InfoBar, "error", Mock())
    monkeypatch.setattr(request, "urlopen", lambda *args, **kwargs: BytesIO(b"{}"))
    title = "较长的会话标题" * 50
    record = dict(id=1, title=title, format="json", upload_url="https://example.test/a")
    assert db._save_records([record])
    row = ui._RecordItem(record.copy())
    qtbot.addWidget(row)
    row._download_file(record["upload_url"])
    qtbot.waitUntil(lambda: row._download_worker is None)
    ui.InfoBar.error.assert_not_called()
    file = Path(db.get_records()[0]["file_path"])
    assert file.suffix == ".json" and file.read_bytes() == b"{}"
    assert file.stem and title.startswith(file.stem)


@pytest.mark.parametrize("stage", ["context", "capability"])
def test_import_handles_unloaded_provider(qtbot, monkeypatch, stage):
    expired = Mock(side_effect=RuntimeError("已卸载"))
    card = ui.ShareHistoryCard(context={"capabilities": {"session.history.write": expired}})
    qtbot.addWidget(card)
    if stage == "context":
        card.set_context_provider(expired)
    monkeypatch.setattr(ui.InfoBar, "error", Mock())
    card._all_records = [{"id": 1, "type": "session"}]
    card._on_item_imported(1, "missing.json")
    ui.InfoBar.error.assert_called_once()


def test_numeric_legacy_project_does_not_break_row_rendering():
    assert ui._RecordItem._info_text({"extra_info": '{"project":42,"msg_count":3}'}) == "3 条消息 · 42"


@pytest.mark.parametrize("from_row", [False, True])
def test_import_does_not_consult_ambient_qt_sender(qtbot, monkeypatch, tmp_path, from_row):
    """直接调用没有有效 sender，行信号应自带快照。避免 SIP 解引用已失效的发送者。"""
    imported = Mock()
    card = ui.ShareHistoryCard(context={"capabilities": {"session.history.write": {"import": imported}}})
    qtbot.addWidget(card)
    path = tmp_path / "session.json"
    path.write_bytes(b"{}")
    record = dict(id=14, type="session", title="草稿", file_path=str(path), format="json")
    card._on_records_loaded([record])
    monkeypatch.setattr(card, "sender", Mock(return_value=None))
    if from_row:
        monkeypatch.setattr(ui.QMessageBox, "question", Mock(return_value=ui.QMessageBox.Yes))
        card._content._rows[id(record)]._on_import_clicked()
    else:
        card._on_item_imported(14, str(path))
    imported.assert_called_once_with(str(path))
    card.sender.assert_not_called()
