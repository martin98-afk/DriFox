"""可重复的 SQLite 会话存储基准。显式运行 pytest tests/perf/test_session_storage.py -s。"""

import platform
import runpy
import sqlite3
import statistics
import time
from pathlib import Path
from typing import Any, cast

import pytest

from app.core.store.session_store import SessionStore
from app.plugins.registries.storage_registry import StorageRegistry
from app.utils.db_manager import DatabaseManager
from app.utils.history_manager import HistoryManager


@pytest.mark.perf
def test_session_storage_search_and_window(tmp_path, monkeypatch):
    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_SESSION_SQLITE", "1")
    monkeypatch.setattr(SessionStore, "_instance", None)
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    monkeypatch.setattr(SessionStore, "_start_background_maintenance", lambda *args: None)
    monkeypatch.setattr(HistoryManager, "_prewarm_history", lambda *args: None)
    registry = StorageRegistry()
    monkeypatch.setattr(StorageRegistry, "get_instance", staticmethod(lambda: registry))
    plugin = Path(__file__).resolve().parents[2] / "plugins/system-storages/storages/sqlite.py"
    runpy.run_path(str(plugin))["register"](registry)
    manager = HistoryManager()
    engine: Any = cast(Any, registry.get_active())

    try:
        session_count = 100
        messages_per_session = 100
        session_ids = [f"bench-{index:03}" for index in range(session_count)]
        for session_index, session_id in enumerate(session_ids):
            messages = [
                {
                    "role": "user" if message_index % 2 == 0 else "assistant",
                    "content": f"shared benchmark phrase {session_index}-{message_index} payload"
                    + (
                        " raremarkerxyz"
                        if session_index == session_count - 1 and message_index == messages_per_session - 1
                        else ""
                    ),
                }
                for message_index in range(messages_per_session)
            ]
            assert engine.save_session({"session_id": session_id, "messages": messages, "message_count": len(messages)})

        def measure(callback, rounds=9):
            callback()
            samples = []
            result = callback()
            for _ in range(rounds):
                started = time.perf_counter()
                result = callback()
                samples.append((time.perf_counter() - started) * 1000)
            return result, statistics.median(samples)

        all_hits, broad_ms = measure(
            lambda: manager.search_session_content("shared benchmark phrase", session_ids=session_ids, limit=100)
        )
        last_hits, selective_ms = measure(
            lambda: manager.search_session_content("raremark", session_ids=session_ids, limit=100)
        )
        window, window_ms = measure(lambda: manager.get_session_message_window(session_ids[-1], limit=60))
        assert len(all_hits) == session_count
        assert all(hit["message_index"] == messages_per_session - 1 for hit in all_hits)
        assert [hit["session_id"] for hit in last_hits] == [session_ids[-1]]
        assert last_hits[0]["message_index"] == messages_per_session - 1
        assert len(window["messages"]) == 60
        assert window["start_index"] == messages_per_session - 60

        conn = engine.store._db._conn
        indexed = conn.execute("SELECT COUNT(*) FROM session_search_keys").fetchone()[0]
        db_size = Path(engine._db_path).stat().st_size
        print(
            f"\nSQLite session storage benchmark ({platform.platform()}, "
            f"SQLite {sqlite3.sqlite_version})\n"
            f"sessions={session_count}, messages={session_count * messages_per_session}, "
            f"indexed_objects={indexed}, database_bytes={db_size}\n"
            f"broad_search_p50={broad_ms:.3f} ms, selective_search_p50={selective_ms:.3f} ms, "
            f"60-message_window_p50={window_ms:.3f} ms"
        )
    finally:
        engine.store.close()
