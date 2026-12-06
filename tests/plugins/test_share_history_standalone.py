"""分享历史插件单独分发时，仍能和宿主读写同一份记录。"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import MethodType
from zipfile import ZipFile

import pytest


def test_standalone_plugin_shares_records_and_lock(tmp_path, monkeypatch, share_file_provider):
    share_records = share_file_provider.file_adapter.db
    plugin = Path(__file__).resolve().parents[2] / "plugins" / "share-history"
    shutil.copytree(plugin, tmp_path / "plugin")
    root = tmp_path / "data"
    monkeypatch.setenv("DRIFOX_DATA_DIR", str(root))
    assert share_records.insert_record("session", "main", "md")
    child = """
import sys
sys.modules["app"] = None
sys.path.insert(0, "plugin")
from ui import cards, db, sync
assert sync.digest(b"[]")
print("ready", flush=True)
assert db.insert_record("session", "plugin", "md")
assert db.update_record_file_path(1, "new-path")
assert db.get_records()[1]["file_path"] == "new-path"
assert db.delete_record(1)
"""
    with share_records.records_lock(share_records.get_records_path()):
        proc = subprocess.Popen(
            [sys.executable, "-I", "-c", child], cwd=tmp_path,
            env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            assert proc.stdout is not None
            assert any(line.strip() == "ready" for line in proc.stdout)
            # 插件已加载，但写入必须等待另一个进程释放记录锁。
            try:
                proc.wait(timeout=0.2)
            except subprocess.TimeoutExpired:
                pass
            else:
                raise AssertionError("插件写入没有等待记录锁")
        except BaseException:
            proc.kill()
            proc.wait()
            raise
    _, err = proc.communicate(timeout=10)
    assert proc.returncode == 0, err
    rows = share_records.parse_records(share_records.get_records_path().read_bytes())
    assert [row["title"] for row in rows] == ["plugin"]
    assert share_records.deleted_keys(root / "share" / "records.deleted.json")


def test_share_event_and_sync_follow_plugin_lifecycle(tmp_path, monkeypatch, fresh_registry):
    from app.core.infra.ui_event_bus import UIEventBus
    from app.core.sync.config_sync import list_sync_content_providers

    root = tmp_path / "data"
    monkeypatch.setenv("DRIFOX_DATA_DIR", str(root))
    plugin = Path(__file__).resolve().parents[2] / "plugins" / "share-history"
    event = {
        "session_id": "a",
        "title": "one",
        "project": "p",
        "message_count": 1,
        "format": "markdown",
        "path": "/tmp/example.md",
        "url": "",
    }
    bus = UIEventBus.get_instance()
    path = root / "share" / "records.json"
    bus.publish("session.exported", **event)
    assert not path.exists()
    assert fresh_registry.load_plugin("share-history", plugin)
    bus.publish("session.exported", **event)
    assert len(json.loads(path.read_bytes())) == 1
    bus.publish("share.exported", type_="session", title="旧宿主", format_="json")
    assert json.loads(path.read_bytes())[0]["title"] == "旧宿主"
    assert any(p.remote_path == "drifox/share_records.json" for p in list_sync_content_providers())
    fresh_registry.unload_plugin("share-history")
    bus.publish("session.exported", **event)
    assert len(json.loads(path.read_bytes())) == 2
    assert all(p.remote_path != "drifox/share_records.json" for p in list_sync_content_providers())
    assert fresh_registry.load_plugin("share-history", plugin)
    try:
        bus.publish("session.exported", **event)
        assert len(json.loads(path.read_bytes())) == 3
    finally:
        fresh_registry.unload_plugin("share-history")


def test_session_export_with_and_without_history(tmp_path, monkeypatch, fresh_registry):
    from unittest.mock import Mock

    from app.widgets.cards.floating import share_card

    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    destination = tmp_path / "session.md"
    monkeypatch.setattr(share_card.QFileDialog, "getSaveFileName", lambda *_: (str(destination), ""))
    monkeypatch.setattr(share_card.subprocess, "Popen", Mock())
    card = Mock(_messages=["message"], _record={"title": "Example", "session_id": "a"}, _selected_format="markdown")
    card._get_export_text.return_value = "before"
    share_card.ShareCardContent._on_save_file(card)
    assert destination.read_text() == "before"
    history = tmp_path / "share" / "records.json"
    assert not history.exists()

    plugin = Path(__file__).resolve().parents[2] / "plugins" / "share-history"
    assert fresh_registry.load_plugin("share-history", plugin)
    try:
        card._get_export_text.return_value = "after"
        share_card.ShareCardContent._on_save_file(card)
        assert destination.read_text() == "after"
        (row,) = json.loads(history.read_bytes())
        assert (row["type"], row["ref_id"], row["file_path"]) == ("session", "a", str(destination))
    finally:
        fresh_registry.unload_plugin("share-history")


@pytest.mark.parametrize("upload_error", ["", "offline"])
def test_project_export_reports_path_and_link(tmp_path, monkeypatch, share_file_provider, upload_error):
    from unittest.mock import Mock

    from app import main_widget
    from app.main_widget import OpenAIChatToolWindow

    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    window = Mock()
    archive = tmp_path / "Example.drifox_project"
    with ZipFile(archive, "w") as bundle:
        bundle.writestr("project.json", json.dumps({"session_count": 1}))
    link = "https://example.org/Example.drifox_project"
    window._on_export_local = MethodType(OpenAIChatToolWindow._on_export_local, window)
    monkeypatch.setattr(main_widget.subprocess, "Popen", Mock())
    monkeypatch.setattr(main_widget.InfoBar, "warning", Mock())
    monkeypatch.setattr(main_widget.InfoBar, "success", Mock())
    monkeypatch.setattr(main_widget.TabManagerWindow, "get_instance", Mock(return_value=window))
    link = "" if upload_error else link
    OpenAIChatToolWindow._on_upload_finished(window, link, upload_error, str(archive), "Example")
    window.history_manager.get_history_list.assert_not_called()
    (row,) = share_file_provider.file_adapter.db.get_records()
    assert (row["type"], row["file_path"], row["upload_url"]) == ("project", str(archive), link)
    assert row["extra_info"]["session_count"] == 1


@pytest.mark.parametrize("fmt,stored_format", [("markdown", "md"), ("html", "html")])
@pytest.mark.parametrize("outcome", ["success", "remote_error", "start_error"])
def test_async_export_keeps_original_session(
    tmp_path, monkeypatch, share_file_provider, qapp, fmt, stored_format, outcome
):
    from unittest.mock import Mock

    from app.widgets.cards.floating import share_card
    from app.core.net.gitee_uploader import GiteeUploader

    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    uploader = Mock()
    monkeypatch.setattr(GiteeUploader, "get_instance", lambda: uploader)
    worker = Mock()
    worker_class = "_EdgeOneDeployThread" if fmt == "html" else "_ShareUploadThread"
    monkeypatch.setattr(share_card, worker_class, lambda *_: worker)
    if outcome == "start_error":
        worker.start.side_effect = RuntimeError("start failed")
    card = Mock(_messages=[{}], _record={"title": "First", "session_id": "one", "project": "A"}, _selected_format=fmt)
    card._on_upload_finished = MethodType(share_card.ShareCardContent._on_upload_finished, card)
    card._get_export_text.return_value = "First"
    share_card.ShareCardContent._on_upload(card)
    callback = worker.finished_signal.connect.call_args.args[0]
    card._record = {"title": "Second", "session_id": "two", "project": "B"}
    card._messages = [{}, {}]
    link = "https://example.org/first" if outcome == "success" else ""
    if outcome != "start_error":
        callback((link, "" if link else "remote error"))
    if not link:
        assert "文件已保存到本地" in card._show_info.call_args.args[0]
    (row,) = share_file_provider.file_adapter.db.get_records()
    assert (row["title"], row["ref_id"], row["format"]) == ("First", "one", stored_format)
    assert row["extra_info"] == {"project": "A", "msg_count": 1}
    assert row["upload_url"] == link
    assert Path(row["file_path"]).read_text() == "First"


def test_background_upload_delivers_event_on_gui_thread(tmp_path, monkeypatch, share_file_provider, qtbot):
    from unittest.mock import Mock

    from PySide6.QtCore import QThread

    from app.core.infra.ui_event_bus import UIEventBus
    from app.core.net.gitee_uploader import GiteeUploader
    from app.widgets.cards.floating.share_card import ShareCardContent

    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    uploader = Mock()
    uploader.upload_file.return_value = ("https://example.org/a", "")
    monkeypatch.setattr(GiteeUploader, "get_instance", lambda: uploader)
    card = ShareCardContent()
    qtbot.addWidget(card)
    monkeypatch.setattr(card, "_show_info", Mock())
    card.set_messages({"title": "Test", "messages": [{"role": "user", "content": "hello"}]})
    card._select_format("json")
    threads = []
    bus = UIEventBus.get_instance()

    def received(event):
        threads.append(QThread.currentThread())

    bus.subscribe("session.exported", received)
    try:
        card._on_upload()
        qtbot.waitUntil(lambda: bool(threads))
        assert threads == [card.thread()]
        (row,) = share_file_provider.file_adapter.db.get_records()
        assert (row["format"], row["upload_url"]) == ("json", "https://example.org/a")
    finally:
        bus.unsubscribe("session.exported", received)
