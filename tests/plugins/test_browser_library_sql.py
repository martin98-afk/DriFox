"""用独立临时库验证浏览器记录的事务结果和关闭行为。"""

import sqlite3
from contextlib import closing
from importlib import import_module
from types import SimpleNamespace

import pytest


@pytest.fixture
def db(tmp_path, monkeypatch):
    library = import_module("plugins.system-browser.services.library")
    monkeypatch.setattr(library, "data_dir", lambda: tmp_path)
    return library


def test_history_and_bookmark_merge_preserves_metadata(db):
    assert db.recent_web_pages() == [] and not db._db_path().exists()
    url = "https://example.invalid/"
    assert db.record_history(url, "首次访问") and db.record_history(url, "")
    assert db.search_history("首次")[0]["visit_count"] == 2
    assert db.add_bookmark(url, "旧", icon="a") and db.add_bookmark(url, "收藏", icon="")
    assert db.update_bookmark_icon(url, "b") is None
    assert db.query_bookmarks()[0]["icon"] == "a"
    assert db.query_suggestions() == [(url, "收藏")]
    assert db.recent_web_pages() == [{"url": url, "title": "首次访问"}]
    assert db.clear_history() == 1 and db.clear_history() == 0


def test_zero_rows_and_download_ids(db):
    assert db.remove_bookmark("absent") is True
    assert db.remove_saved_password_index("absent") is True
    assert db.get_saved_password_index("absent") is None
    assert db.upsert_download("one") == 1 and db.upsert_download("two") == 2
    assert db.update_download_state(2, "done", 42, 42) is None
    assert db.query_downloads()[0]["bytes_received"] == 42
    assert db.clear_downloads() == 2 and db.clear_downloads() == 0


@pytest.mark.parametrize(
    "op,args,expected",
    [
        ("remove_bookmark", ("absent",), False),
        ("upsert_download", ("file",), 0),
        ("clear_history", (), None),
        ("clear_downloads", (), 0),
        ("query_history", (), []),
        ("query_suggestions", (), []),
    ],
)
def test_missing_tables_close_connections(db, monkeypatch, op, args, expected):
    monkeypatch.setattr(db, "_ensure_db", lambda: None)
    with closing(db._get_conn()) as conn:
        monkeypatch.setattr(db, "_get_conn", lambda: conn)
        result = getattr(db, op)(*args)
        assert result == expected and type(result) is type(expected)
        with pytest.raises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")


def test_initialization_failure_closes_connection(db, monkeypatch):
    with closing(db._get_conn()) as conn:
        monkeypatch.setattr(db, "_SCHEMA", "invalid schema")
        monkeypatch.setattr(db, "sqlite3", SimpleNamespace(connect=lambda *a, **k: conn, Row=sqlite3.Row))
        db._ensure_db()
        with pytest.raises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")


def test_commit_failure_rolls_back_and_reports_failure(db, monkeypatch):
    db._ensure_db()
    with closing(db._get_conn()) as conn, monkeypatch.context() as patch:
        conn.executescript(
            "PRAGMA foreign_keys=ON;"
            "CREATE TABLE child(url TEXT REFERENCES bookmarks(url) DEFERRABLE INITIALLY DEFERRED);"
        )
        conn.execute("INSERT INTO child VALUES ('missing')")
        patch.setattr(db, "_ensure_db", lambda: None)
        patch.setattr(db, "_get_conn", lambda: conn)
        assert db.add_bookmark("other") is False
        with pytest.raises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")
    assert db.query_bookmarks() == []


def test_history_search_literal_symbols(db):
    assert db.record_history("https://a.invalid/", r"100%_A\B")
    assert db.record_history("https://b.invalid/", "10000ABB")
    for term in ("%", "_", "100%", r"_A\B", "a\\b"):
        assert [r["url"] for r in db.search_history(term)] == ["https://a.invalid/"]


def test_download_folder_handles_special_characters_and_open_failure(tmp_path, monkeypatch):
    from unittest.mock import Mock

    downloads = import_module("plugins.system-browser.ui.downloads")
    folder = tmp_path / "资料 #2%"
    folder.mkdir()
    opener = Mock(side_effect=[True, False])
    monkeypatch.delattr(downloads.os, "startfile", raising=False)
    monkeypatch.setattr(downloads.webbrowser, "open", opener)
    assert downloads.open_folder(str(folder / "note"))
    opener.assert_called_once_with(folder.as_uri())
    assert not downloads.open_folder(str(folder))
