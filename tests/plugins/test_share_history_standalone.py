"""分享历史插件单独分发时，仍能和宿主读写同一份记录。"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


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
    event = {"type_": "session", "title": "one", "format_": "md"}
    bus = UIEventBus.get_instance()
    path = root / "share" / "records.json"
    bus.publish("share.exported", **event)
    assert not path.exists()
    assert fresh_registry.load_plugin("share-history", plugin)
    bus.publish("share.exported", **event)
    assert len(json.loads(path.read_bytes())) == 1
    assert any(p.remote_path == "drifox/share_records.json" for p in list_sync_content_providers())
    fresh_registry.unload_plugin("share-history")
    bus.publish("share.exported", **event)
    assert len(json.loads(path.read_bytes())) == 1
    assert all(p.remote_path != "drifox/share_records.json" for p in list_sync_content_providers())
    assert fresh_registry.load_plugin("share-history", plugin)
    try:
        bus.publish("share.exported", **event)
        assert len(json.loads(path.read_bytes())) == 2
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
        row, = json.loads(history.read_bytes())
        assert (row["type"], row["ref_id"], row["file_path"]) == ("session", "a", str(destination))
    finally:
        fresh_registry.unload_plugin("share-history")


def test_project_export_reports_path_and_link(tmp_path, monkeypatch, share_file_provider):
    from unittest.mock import Mock

    from app.main_widget import OpenAIChatToolWindow

    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    window = Mock()
    window.history_manager.get_history_list.return_value = [{"session_id": "one"}]
    archive = tmp_path / "Example.drifox_project"
    link = "https://example.org/Example.drifox_project"
    OpenAIChatToolWindow._notify_project_exported(window, "Example", str(archive), link)
    row, = share_file_provider.file_adapter.db.get_records()
    assert (row["type"], row["file_path"], row["upload_url"]) == ("project", str(archive), link)
    assert row["extra_info"]["session_count"] == 1
