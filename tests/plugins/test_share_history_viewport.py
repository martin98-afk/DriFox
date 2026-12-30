"""工作台分享历史的可见行、快速筛选、主题切换和异步交接。"""

from importlib import import_module
from threading import Event
from unittest.mock import Mock

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent, Qt
from PyQt5.QtWidgets import QApplication

from tools.eol_guard import write_text_keep_eol

ui = import_module("plugins.share-history.ui.cards")


def _records(count=500):
    return [
        {
            "id": index,
            "type": "session",
            "title": f"会话 {index:03d} " + ("长标题 文件改动 " * (index % 5)),
            "format": "json",
            "file_path": "",
            "upload_url": f"https://example.test/{index}.json",
            "created_at": "2026-12-26 10:00:00",
            "extra_info": {"project": "DriFox", "msg_count": 8},
        }
        for index in range(count)
    ]


@pytest.fixture
def history(monkeypatch, qtbot):
    monkeypatch.setattr(ui, "records_signature", lambda: None)
    card = ui.ShareHistoryCard()
    qtbot.addWidget(card)
    card.set_context({"font_family": card.font().family(), "font_size": 14})
    card.resize(360, 584)
    card._on_records_loaded(_records())
    card.show()
    qtbot.waitUntil(lambda: card._scroll.verticalScrollBar().maximum() > 0)
    return card


def _visible(card):
    return sorted(
        [row for row in card._content.findChildren(ui._RecordItem) if not row.visibleRegion().isEmpty()],
        key=lambda row: row.y(),
    )


def test_row_offsets_match_full_layout_after_out_of_order_measurements():
    from bisect import bisect_right
    from itertools import accumulate

    offsets = import_module("plugins.share-history.ui.record_viewport")._RowOffsets(1025, 100)
    sizes = [100] * 1025
    for row, delta in [(1024, 17), (0, -20), (512, 81), (32, -40), (511, 20), (0, 3)]:
        sizes[row] += delta
        offsets.add(row, delta)
        expected = list(accumulate(sizes, initial=6))
        assert list(offsets) == expected
        assert offsets[-1] == expected[-1]
        for pixel in (0, expected[row] - 1, expected[row], expected[-1]):
            assert bisect_right(offsets, pixel) == bisect_right(expected, pixel)
    for invalid in (-1, 1025):
        with pytest.raises(IndexError):
            offsets.add(invalid, 10)


def test_jump_resize_and_search(history, qtbot, qapp):
    card = history
    bar = card._scroll.verticalScrollBar()
    viewport = card._scroll.viewport()
    for width in (360, 800, 320, 500):
        card.resize(width, 628)
        qapp.processEvents()
        for fraction in (0, 0.6, 0.1, 0.98, 1):
            bar.setValue(round(fraction * bar.maximum()))
            qapp.processEvents()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
            visible = _visible(card)
            assert visible and len(card._content.findChildren(ui._RecordItem)) < 32
            assert visible[0].y() - bar.value() <= 6
            assert visible[-1].geometry().bottom() + 10 >= bar.value() + viewport.height()
            for row in visible:
                assert row._delete_btn.geometry().right() < row.width()
                assert row._title_lb.geometry().bottom() < row._time_lb.y()
                assert row._time_lb.geometry().bottom() < row._delete_btn.y()
                assert row._download_btn.text() == "下载" and row._import_btn.isVisible()
            if fraction == 1:
                assert visible[-1]._record["id"] == 499
    last = _visible(card)[-1]
    card._search_input.setText(" 499 ")
    qapp.processEvents()
    assert _visible(card) == [last] and card._status_lb.text() == "1 / 500"
    card._search_input.setText("没有结果")
    assert card._content._empty.isVisible() and not _visible(card)
    card._search_input.clear()
    qtbot.waitUntil(lambda: bar.value() == bar.maximum() > 0)
    assert _visible(card)[-1] is last


def test_recycled_row_stops_motion_and_retheme(history, monkeypatch, qapp):
    card = history
    row = _visible(card)[0]
    monkeypatch.setattr(ui.Animations, "motion_enabled", lambda: True)
    QApplication.sendEvent(row, QEvent(QEvent.Enter))
    motion = row._motion
    motion.setCurrentTime(motion.duration() // 2)
    progress = row._hover
    assert 0 < progress < 1
    QApplication.sendEvent(row, QEvent(QEvent.Leave))
    assert row._hover == progress
    card._search_input.setText("480")
    assert row.isHidden() and row._hover == 0 and not motion.state()
    card.set_context({"font_family": card.font().family(), "font_size": 18, "colors": {"text_primary": "#abccee"}})
    card.refresh_style()
    card._search_input.clear()
    qapp.processEvents()
    assert row.isVisible() and "#abccee" in row._title_lb.styleSheet()
    monkeypatch.setattr(ui.Animations, "motion_enabled", lambda: False)
    QApplication.sendEvent(row, QEvent(QEvent.Enter))
    assert row._hover == 1 and not motion.state()


def test_find_and_copy_local_file_after_reuse(history, monkeypatch, qtbot, qapp, tmp_path):
    clipboard = Mock()
    monkeypatch.setattr(ui.QApplication, "clipboard", lambda: clipboard)
    monkeypatch.setattr(ui.InfoBar, "success", Mock())
    monkeypatch.setattr(ui.InfoBar, "warning", Mock())
    paths = [tmp_path / (("同名访谈笔记" * 7) + suffix + ".json") for suffix in ("初稿", "终稿")]
    records = _records(2)
    for record, path in zip(records, paths, strict=True):
        write_text_keep_eol(path, "{}")
        record.update(title="同一场访谈", file_path=str(path))
    history.resize(320, 584)
    history._on_records_loaded(records)
    qapp.processEvents()
    first, last = _visible(history)
    for row, path in zip((first, last), paths, strict=True):
        assert row._filename.text().endswith(".json") and row._filename.text() != path.name
        assert row._filename.toolTip() == str(path)
        assert row._filename.geometry().right() < row._path_btn.x()
        assert row._delete_btn.geometry().right() < row.width()
        assert row._open_btn.text() == "定位"
    history._search_input.setText("终稿 " + records[1]["upload_url"])
    qapp.processEvents()
    assert _visible(history) == [last] and history._status_lb.text() == "1 / 2"
    qtbot.mouseClick(last._path_btn, Qt.LeftButton)
    clipboard.setText.assert_called_once_with(str(paths[1]))

    # 复用后复制新记录的路径。文件在页面显示期间移走时不可把旧路径写入剪贴板。
    item = ui._RecordItem(records[0])
    qtbot.addWidget(item)
    assert item.try_reuse(records[1])
    item.show()
    assert item._filename.accessibleName() == paths[1].name
    assert paths[1].name in item._open_btn.accessibleName()
    clipboard.reset_mock()
    qtbot.mouseClick(item._path_btn, Qt.LeftButton)
    clipboard.setText.assert_called_once_with(str(paths[1]))
    paths[1].rename(tmp_path / "已移动.json")
    qtbot.mouseClick(item._path_btn, Qt.LeftButton)
    clipboard.setText.assert_called_once()
    qtbot.waitUntil(lambda: item._path_btn.isHidden() and item._download_btn.isVisible())
    ui.InfoBar.warning.assert_called_once()


def test_download_survives_filter_and_refresh(history, monkeypatch, qtbot, tmp_path):
    card = history
    original = _visible(card)[0]
    entered, finish = Event(), Event()

    def download(worker):
        entered.set()
        finish.wait(5)
        write_text_keep_eol(worker._file_path, "{}")
        worker.finished.emit(worker._file_path)

    monkeypatch.setattr(ui._DownloadWorker, "run", download)
    monkeypatch.setattr(ui, "get_share_dir", lambda: tmp_path)
    monkeypatch.setattr(ui, "update_record_file_path", Mock())
    monkeypatch.setattr(ui.InfoBar, "success", Mock())
    original._download_btn.click()
    try:
        qtbot.waitUntil(entered.is_set)
        for keyword in ["002", "190", "210", "352", "404"]:
            card._search_input.setText(keyword)
        card._on_records_loaded(_records())
        assert original.isHidden()
        card._search_input.clear()
        assert _visible(card)[0] is original
        assert not original._import_btn.isEnabled()
    finally:
        finish.set()
    qtbot.waitUntil(lambda: original._open_btn is not None)
    assert card._all_records[0]["file_path"].endswith(".json")
    assert original._copy_btn and original._import_btn.isEnabled()


def test_loading_keeps_query_and_does_not_block_close(qtbot, monkeypatch):
    finish = Event()
    started = Event()

    def read(limit):
        started.set()
        finish.wait(5)
        assert limit is None
        return _records()

    monkeypatch.setattr(ui, "get_records", read)
    monkeypatch.setattr(ui, "records_signature", lambda: (1, 2))
    card = ui.ShareHistoryCard()
    qtbot.addWidget(card)
    card.show()
    try:
        qtbot.waitUntil(started.is_set)
        card._search_input.setText("012")
        card.hide()
        card.show()
    finally:
        finish.set()
    qtbot.waitUntil(card._refresh_btn.isEnabled)
    assert card._search_input.text() == "012"
    assert [row._record["id"] for row in _visible(card)] == [12]


def test_direct_scroll_reuses_buttons_with_new_action_target(history, monkeypatch, qapp):
    seen = []
    monkeypatch.setattr(ui._RecordItem, "_copy_link", lambda self, url: seen.append(url))
    monkeypatch.setattr(ui._RecordItem, "_download_file", lambda self, url: seen.append(url))
    first = set(_visible(history))
    bar = history._scroll.verticalScrollBar()
    bar.setValue(bar.maximum())
    qapp.processEvents()
    targets = first.intersection(_visible(history))
    assert targets
    for row in targets:
        row._copy_btn.click()
        row._download_btn.click()
        index = row._record["id"]
        assert seen[-2:] == [f"https://example.test/{index}.json"] * 2
        assert f"{index:03}" in row._title_lb.text() and row._title_lb.text() in row._delete_btn.accessibleName()


def test_search_returns_to_same_record_and_offset(history, qapp):
    bar = history._scroll.verticalScrollBar()
    bar.setValue(bar.maximum() // 3)
    qapp.processEvents()
    before = history._content.reading_position()
    history._search_input.setText("310")
    qapp.processEvents()
    history._search_input.clear()
    qapp.processEvents()
    assert history._content.reading_position() == before


def test_delete_filtered_record_keeps_scroll_position(history, monkeypatch, qapp):
    monkeypatch.setattr(ui, "delete_record", lambda record_id, *, expected: record_id == expected["id"])
    monkeypatch.setattr(ui.InfoBar, "success", Mock())
    history._search_input.setText("会话")
    bar = history._scroll.verticalScrollBar()
    bar.setValue(bar.maximum())
    qapp.processEvents()
    monkeypatch.setattr(ui.QMessageBox, "question", Mock(return_value=ui.QMessageBox.Yes))
    _visible(history)[-1]._delete_btn.click()
    qapp.processEvents()
    assert history._status_lb.text() == "499 / 499"
    assert bar.value() == bar.maximum() > 0
    assert _visible(history)[-1]._record["id"] == 498


def test_delete_rechecks_record_after_confirmation(qtbot, tmp_path, monkeypatch):
    db = import_module("plugins.share-history.ui.db")
    monkeypatch.setattr(db, "get_share_dir", lambda: tmp_path)
    rows = _records(2)
    assert db._save_records(rows)
    card = ui.ShareHistoryCard()
    qtbot.addWidget(card)
    card.resize(410, 580)
    card.show()
    qtbot.waitUntil(lambda: card._loaded)
    row = _visible(card)[0]
    rid = row._record["id"]

    def replace_before_confirm(*args):
        rows[rid]["title"] = "确认期间同步的新记录"
        assert db._save_records(rows)
        return ui.QMessageBox.Yes

    monkeypatch.setattr(ui.QMessageBox, "question", replace_before_confirm)
    monkeypatch.setattr(ui.InfoBar, "error", Mock())
    row._delete_btn.click()
    ui.InfoBar.error.assert_called_once()
    assert db.get_records() == rows
    qtbot.waitUntil(lambda: card._all_records == rows)
    assert not (tmp_path / "records.deleted.json").exists()


def test_search_entire_share_history_and_clear_scope(qtbot, tmp_path, monkeypatch):
    db = import_module("plugins.share-history.ui.db")
    monkeypatch.setattr(db, "get_share_dir", lambda: tmp_path)
    rows = _records(502)
    rows[-1]["extra_info"] = '{"project":"PaperWorks"}'
    assert db._save_records(rows)
    card = ui.ShareHistoryCard()
    qtbot.addWidget(card)
    card.resize(410, 580)
    card.show()
    qtbot.waitUntil(lambda: card._loaded)
    assert card._status_lb.text() == "共 502 条"
    confirm = Mock(return_value=ui.QMessageBox.Yes)
    monkeypatch.setattr(ui.QMessageBox, "question", confirm)
    monkeypatch.setattr(ui.InfoBar, "success", Mock())
    monkeypatch.setattr(ui.InfoBar, "error", Mock())
    card._search_input.setText("paperworks 2026-12 501")
    assert card._status_lb.text() == "1 / 502"
    assert card._clear_btn.isHidden() and not card._clear_btn.isEnabled()
    card._clear_btn.click()
    confirm.assert_not_called()
    qtbot.keyClick(card._search_input, Qt.Key_Escape)
    assert card._clear_btn.isEnabled() and not card._search_input.text()

    # 即使总数和编号都没变，确认窗口期间被同步替换的记录也不能删除。
    rows[0]["title"] = "同步的新记录"
    assert db._save_records(rows)
    card._clear_btn.click()
    assert "502" in confirm.call_args.args[2]
    assert db.get_records()[0]["title"] == "同步的新记录"
    ui.InfoBar.error.assert_called_once()
    qtbot.waitUntil(lambda: card._clear_btn.isEnabled())
    assert card._all_records[0]["title"] == "同步的新记录"
    card._clear_btn.click()
    assert db.get_records() == [] and not card._clear_btn.isEnabled()
    ui.InfoBar.success.assert_called_once()


def test_duplicate_downloads_leave_original_and_each_other_intact(qtbot, tmp_path, monkeypatch):
    from io import BytesIO
    from pathlib import Path
    from urllib import request

    root = tmp_path / "sessions"
    root.mkdir()
    existing = root / "项目复盘.json"
    write_text_keep_eol(existing, "本地原件")
    monkeypatch.setattr(ui, "get_share_dir", lambda: tmp_path)
    monkeypatch.setattr(ui, "update_record_file_path", Mock())
    monkeypatch.setattr(ui.InfoBar, "success", Mock())
    monkeypatch.setattr(request, "urlopen", lambda req, timeout: BytesIO(req.full_url.encode()))
    items = [ui._RecordItem(dict(record, title="项目复盘")) for record in _records(2)]
    for item in items:
        qtbot.addWidget(item)
        item.show()
        qtbot.mouseClick(item._download_btn, Qt.LeftButton)
    qtbot.waitUntil(lambda: all(item._open_btn is not None for item in items))
    assert existing.read_text() == "本地原件"
    assert len(set(root.glob("*.json"))) == 3
    for item in items:
        assert Path(item._record["file_path"]).read_text() == item._record["upload_url"]


@pytest.mark.parametrize("linked", [True, False])
def test_open_after_file_moved_offers_recovery(qtbot, tmp_path, monkeypatch, linked):
    path = tmp_path / "项目复盘.json"
    write_text_keep_eol(path, "临时")
    record = dict(_records(1)[0], file_path=str(path))
    if not linked:
        record["upload_url"] = ""
    item = ui._RecordItem(record)
    qtbot.addWidget(item)
    monkeypatch.setattr(ui.InfoBar, "warning", Mock())
    item.show()
    path.unlink()
    qtbot.mouseClick(item._open_btn, Qt.LeftButton)
    assert item._open_btn is None
    ui.InfoBar.warning.assert_called_once()
    if linked:
        assert item._download_btn.isEnabled() and item._import_btn.isEnabled()
    else:
        assert item._missing_btn.isEnabled() is False and item._import_btn is None


def test_unavailable_download_folder_keeps_retry_and_import(qtbot, tmp_path, monkeypatch):
    item = ui._RecordItem(_records(1)[0])
    qtbot.addWidget(item)
    write_text_keep_eol(tmp_path / "sessions", "已有文件")
    monkeypatch.setattr(ui, "get_share_dir", lambda: tmp_path)
    monkeypatch.setattr(ui.InfoBar, "error", Mock())
    item.show()
    qtbot.mouseClick(item._download_btn, Qt.LeftButton)
    ui.InfoBar.error.assert_called_once()
    assert item._download_btn.isEnabled() and item._download_btn.text() == "重试"
    assert item._import_btn.isEnabled() and item._download_worker is None
    assert (tmp_path / "sessions").read_text() == "已有文件"
