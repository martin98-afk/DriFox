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
sys.modules["drifox_zero"] = None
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
            [sys.executable, "-I", "-c", child],
            cwd=tmp_path,
            env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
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
    from plugins.foundation.infra.ui_event_bus import UIEventBus
    from plugins.integrations.sync.config_sync import list_sync_content_providers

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


def test_session_export_with_and_without_history(tmp_path, monkeypatch, fresh_registry, qtbot):
    from unittest.mock import Mock

    from plugins.qt_frontend.widgets.cards.floating import share_card

    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    destination = tmp_path / "session.md"
    monkeypatch.setattr(share_card.QFileDialog, "getSaveFileName", lambda *_: (str(destination), ""))
    monkeypatch.setattr(share_card.subprocess, "Popen", Mock())
    card = share_card.ShareCardContent()
    qtbot.addWidget(card)
    card.set_messages({"messages": [{"role": "user", "content": "before"}], "title": "Example", "session_id": "a"})
    card._show_info = Mock()
    card._on_save_file()
    assert "before" in destination.read_text()
    history = tmp_path / "share" / "records.json"
    assert not history.exists()

    plugin = Path(__file__).resolve().parents[2] / "plugins" / "share-history"
    assert fresh_registry.load_plugin("share-history", plugin)
    try:
        card.set_messages({"messages": [{"role": "user", "content": "after"}], "title": "Example", "session_id": "a"})
        card._on_save_file()
        assert "after" in destination.read_text()
        (row,) = json.loads(history.read_bytes())
        assert (row["type"], row["ref_id"], row["file_path"]) == ("session", "a", str(destination))
    finally:
        fresh_registry.unload_plugin("share-history")


def test_project_export_reports_local_path(tmp_path, monkeypatch, share_file_provider):
    from unittest.mock import Mock

    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
    from tests.main_window_source import method_module

    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    window = Mock()
    archive = tmp_path / "Example.drifox_project"
    with ZipFile(archive, "w") as bundle:
        bundle.writestr("project.json", json.dumps({"session_count": 1}))
    export = method_module("_on_export_local")
    window._on_export_local = MethodType(OpenAIChatToolWindow._on_export_local, window)
    monkeypatch.setattr(export.subprocess, "Popen", Mock())
    monkeypatch.setattr(export.InfoBar, "warning", Mock())
    monkeypatch.setattr(export.InfoBar, "success", Mock())
    monkeypatch.setattr(export.TabManagerWindow, "get_instance", Mock(return_value=window))
    OpenAIChatToolWindow._on_project_export_done(window, str(archive), "", "Example")
    export.InfoBar.success.assert_called_once()
    export.subprocess.Popen.assert_called_once()
    window.history_manager.get_history_list.assert_not_called()
    (row,) = share_file_provider.file_adapter.db.get_records()
    assert (row["type"], row["file_path"], row["upload_url"]) == ("project", str(archive), "")
    assert row["extra_info"]["session_count"] == 1


@pytest.mark.parametrize("outcome", ["success", "remote_error", "start_error"])
def test_async_export_keeps_original_session(tmp_path, monkeypatch, share_file_provider, qtbot, outcome):
    from unittest.mock import Mock

    from plugins.qt_frontend.widgets.cards.floating import share_card

    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    worker = Mock()
    constructor = Mock(return_value=worker)
    monkeypatch.setattr(share_card, "_EdgeOneDeployThread", constructor)
    clipboard = Mock()
    monkeypatch.setattr(share_card.QApplication, "clipboard", lambda: clipboard)
    if outcome == "start_error":
        worker.start.side_effect = RuntimeError("start failed")
    card = share_card.ShareCardContent()
    qtbot.addWidget(card)
    card._show_info = Mock()
    card.set_messages(
        {"title": "First", "session_id": "one", "project": "A", "messages": [{"role": "user", "content": "First"}]}
    )
    card.show()
    card._on_upload()
    if outcome == "start_error":
        assert "start failed" in card._show_info.call_args.args[0]
        assert "已保存" not in card._show_info.call_args.args[0]
        assert not share_file_provider.file_adapter.db.get_records()
        assert card._upload_btn.isEnabled()
        return
    record, path = constructor.call_args.args
    path.write_text(record["title"], encoding="utf-8")
    callback = worker.finished_signal.connect.call_args.args[0]
    card.set_messages(
        {"title": "Second", "session_id": "two", "project": "B", "messages": [{"role": "user", "content": "Second"}]}
    )
    link = "https://example.org/first" if outcome == "success" else ""
    callback((link, "" if link else "remote error"))
    clipboard.setText.assert_not_called()
    assert not card._url.isVisible()
    if not link:
        assert "文件已保存到本地" in card._show_info.call_args.args[0]
    (row,) = share_file_provider.file_adapter.db.get_records()
    assert (row["title"], row["ref_id"], row["format"]) == ("First", "one", "html")
    assert row["extra_info"] == {"project": "A", "msg_count": 1}
    assert row["upload_url"] == link
    assert Path(row["file_path"]).read_text() == "First"


def test_local_export_delivers_event_on_gui_thread(tmp_path, monkeypatch, share_file_provider, qtbot):
    import subprocess
    from unittest.mock import Mock

    from PyQt5.QtCore import QThread

    from plugins.foundation.infra.ui_event_bus import UIEventBus
    from plugins.qt_frontend.widgets.cards.floating.share_card import ShareCardContent

    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    card = ShareCardContent()
    qtbot.addWidget(card)
    monkeypatch.setattr(card, "_show_info", Mock())
    card.set_messages({"title": "Test", "messages": [{"role": "user", "content": "hello"}]})
    target = tmp_path / "archive.json"
    monkeypatch.setattr("PyQt5.QtWidgets.QFileDialog.getSaveFileName", lambda *_: (str(target), ""))
    monkeypatch.setattr(subprocess, "Popen", Mock())
    threads = []
    bus = UIEventBus.get_instance()

    def received(event):
        threads.append(QThread.currentThread())

    bus.subscribe("session.exported", received)
    try:
        card._on_save_file("json")
        qtbot.waitUntil(lambda: bool(threads))
        assert threads == [card.thread()]
        (row,) = share_file_provider.file_adapter.db.get_records()
        assert (row["format"], row["upload_url"]) == ("json", "")
    finally:
        bus.unsubscribe("session.exported", received)
