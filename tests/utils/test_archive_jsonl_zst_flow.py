# -*- coding: utf-8 -*-
"""HistoryManager 归档 jsonl+zstd 流程与自动归档派发测试。"""

from datetime import datetime

import pytest

import plugins.storage_backend.utils.history_manager as history_module
from plugins.storage_backend.utils.history_manager import HistoryManager

NOW = datetime(2026, 6, 1, 12, 0, 0).timestamp()


def _make_manager(monkeypatch, tmp_path):
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(HistoryManager, "_init_storage", lambda self: None)
    manager = HistoryManager()
    manager._history_loaded = True
    manager._session_store = None
    manager._use_sqlite = False
    return manager


def _sample_session(session_id="s1"):
    return {
        "session_id": session_id,
        "title": "会话一",
        "project": "默认项目",
        "last_time": "2026-01-02 03:04:05",
        "message_count": 2,
        "preview": "",
        "messages": [
            {"role": "user", "content": "你好", "timestamp": "2026-01-02 03:04:00"},
            {"role": "assistant", "content": "在", "timestamp": "2026-01-02 03:04:05"},
        ],
    }


def test_write_archive_file_creates_jsonl_zst(monkeypatch, tmp_path):
    mgr = _make_manager(monkeypatch, tmp_path)
    assert mgr._write_archive_file(_sample_session(), archived_by="auto") is True

    files = list(mgr.archive_dir.iterdir())
    assert len(files) == 1 and files[0].name.endswith(".jsonl.zst")

    assert mgr.get_archived_session_count() == 1
    got = mgr.get_archived_sessions()
    assert [x["session_id"] for x in got] == ["s1"]
    assert set(got[0]) == {"path", "name", "session_id", "title"}
    assert got[0]["title"] == "会话一"


def test_archive_metadata_reuses_headers_without_expanding_default_fields(monkeypatch, tmp_path):
    mgr = _make_manager(monkeypatch, tmp_path)
    sample = dict(_sample_session(), preview="新归档预览")
    assert mgr._write_archive_file(sample, archived_by="manual")
    (mgr.archive_dir / "legacy.json").write_bytes(
        b'{"session_id":"old","title":"legacy","project":"old-project","preview":"old-preview"}'
    )
    assert all(set(row) == {"path", "name", "session_id", "title"} for row in mgr.get_archived_sessions())
    monkeypatch.setattr(history_module, "read_archive_header", lambda path: pytest.fail(f"重复读取归档 {path}"))
    rows = {r["session_id"]: r for r in mgr.get_archived_sessions(include_metadata=True)}
    assert (rows["s1"]["project"], rows["s1"]["preview"], rows["s1"]["last_time"]) == (
        "默认项目",
        "新归档预览",
        sample["last_time"],
    )
    assert (rows["old"]["project"], rows["old"]["preview"]) == ("old-project", "old-preview")
    assert all("messages" not in row for row in rows.values())


def test_import_from_json_reads_jsonl_zst_archive(monkeypatch, tmp_path):
    mgr = _make_manager(monkeypatch, tmp_path)
    assert mgr._write_archive_file(_sample_session(), archived_by="auto") is True
    path = next(mgr.archive_dir.glob("*.jsonl.zst"))

    imported = mgr.import_from_json(str(path))
    assert imported is not None
    assert imported["session_id"] == "s1"
    assert [m["content"] for m in imported["messages"]] == ["你好", "在"]
    assert imported["message_count"] == 1


def test_auto_archive_scan_dispatches_auto(monkeypatch, tmp_path):
    mgr = _make_manager(monkeypatch, tmp_path)
    old_ts = "2020-01-01 00:00:00"
    mgr._history_sessions = [
        {"session_id": "old", "title": "旧", "last_time": old_ts, "message_count": 2, "pinned": False},
        {"session_id": "new", "title": "新", "last_time": "2026-05-31 00:00:00", "message_count": 2, "pinned": False},
        {"session_id": "cur", "title": "当前", "last_time": old_ts, "message_count": 2, "pinned": False},
    ]
    calls = {}

    def fake_dispatch(snapshots, *, on_done=None, project_name=None, cleanup_project=None, archived_by="manual"):
        calls["ids"] = [s["session_id"] for s in snapshots]
        calls["archived_by"] = archived_by
        return len(snapshots)

    mgr._dispatch_archive_task = fake_dispatch
    ids = mgr.auto_archive_scan(30, exclude_ids={"cur"}, now=NOW)

    assert ids == ["old"]
    assert calls == {"ids": ["old"], "archived_by": "auto"}


def test_auto_archive_scan_disabled_or_no_candidates(monkeypatch, tmp_path):
    mgr = _make_manager(monkeypatch, tmp_path)
    mgr._history_sessions = [
        {"session_id": "new", "title": "新", "last_time": "2026-05-31 00:00:00", "message_count": 2, "pinned": False},
    ]
    assert mgr.auto_archive_scan(0, now=NOW) == []
    assert mgr.auto_archive_scan(30, now=NOW) == []


def test_archive_session_ids_async_passes_archived_by(monkeypatch, tmp_path):
    mgr = _make_manager(monkeypatch, tmp_path)
    mgr._history_sessions = [
        {"session_id": "old", "title": "旧", "last_time": "2020-01-01 00:00:00", "message_count": 1, "pinned": False},
    ]
    calls = {}

    def fake_dispatch(snapshots, *, on_done=None, project_name=None, cleanup_project=None, archived_by="manual"):
        calls["archived_by"] = archived_by
        calls["count"] = len(snapshots)
        return len(snapshots)

    mgr._dispatch_archive_task = fake_dispatch
    assert mgr.archive_session_ids_async(["old"], archived_by="auto") == 1
    assert calls == {"archived_by": "auto", "count": 1}


def test_configured_archive_reads_authoritative_owner_policy(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from plugins.storage_backend import dependencies

    manager = _make_manager(monkeypatch, tmp_path)
    setting = SimpleNamespace(value="off")
    monkeypatch.setattr(dependencies, "base_settings", lambda: SimpleNamespace(session_auto_archive_days=setting))
    scan = Mock(return_value=["old"])
    monkeypatch.setattr(manager, "auto_archive_scan", scan)
    callback = Mock()
    assert manager.configured_auto_archive(exclude_ids={"cur"}, on_done=callback) == []
    scan.assert_not_called()
    setting.value = "14"
    assert manager.configured_auto_archive(exclude_ids={"cur"}, on_done=callback) == ["old"]
    scan.assert_called_once_with(14, exclude_ids={"cur"}, on_done=callback)
