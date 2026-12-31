"""编辑版本库、并发与还原安全性。只使用 tmp_path 下的文件和独立索引。"""

import os
import random
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from plugins.foundation.utils import file_operation_recorder as recorder
from plugins.foundation.utils import file_versions as versions
from plugins.storage_backend.store.file_operation_repository import FileOperationRepository


@pytest.fixture
def history(tmp_path):
    db = sqlite3.connect(tmp_path / "operations.db", check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.execute(
        "CREATE TABLE file_operations(id INTEGER PRIMARY KEY, session_id, call_id, tool_name, "
        "file_path, backup_path, created_at)"
    )

    def execute(sql, params):
        with db:
            cur = db.execute(sql, params)
            return True, cur.fetchall() if cur.description else cur.rowcount

    repo = FileOperationRepository(
        SimpleNamespace(is_connected=True, execute_sql=execute, execute_sql_immediate=execute)
    )
    store = SimpleNamespace(
        record_file_operation=repo.record,
        get_file_operations_for_calls=repo.get_for_calls,
        get_all_file_operations=repo.get_all,
        remove_file_backups=repo.remove_backups,
        clear_session_file_operations=repo.clear_session,
    )
    rec = recorder.FileOperationRecorder(store)
    rec._backup_base_dir = tmp_path / "backups" / "edits"
    yield rec
    db.close()


def edit(history, target, after, call="one", session="s"):
    before = target.read_bytes() if target.exists() else None
    with history.edit_transaction(session, call, "edit", target, before, after):
        target.write_bytes(after)
    return history.get_all_operations_for_session(session)[-1]


def test_batch_and_merge_across_intervening_edits(history, tmp_path):
    target = tmp_path / "main.txt"
    target.write_bytes(b"\xef\xbb\xbfone\r\nmiddle\nend\r\nnote\n")
    target.chmod(0o755)
    edit(history, target, b"\xef\xbb\xbfONE\r\nmiddle\nend\r\nnote\n", "a_%:0")
    target.write_bytes(b"\xef\xbb\xbfONE\r\nMANUAL\nend\r\nnote\n")
    edit(history, target, b"\xef\xbb\xbfONE\r\nMANUAL\nEND\r\nnote\n", "a_%:1:0")
    edit(history, tmp_path / "sibling", b"unrelated", "a_2:0")
    target.write_bytes(b"\xef\xbb\xbfONE\r\nMANUAL\nEND\r\nLATEST\n")
    ops = history.get_operations_for_calls("s", ["a_%:1", "a_%", "a_%:0"])
    assert [op["id"] for op in ops] == [1, 2]
    result = history.rollback_operations(ops, keep_backups=True, capture_redo=True)
    assert result.success_count == 1
    assert target.read_bytes() == b"\xef\xbb\xbfone\r\nMANUAL\nend\r\nLATEST\n"
    assert os.name == "nt" or target.stat().st_mode & 0o111
    target.write_bytes(target.read_bytes() + b"extra\n")
    assert history.rollback_operations(result.redo).success_count == 1
    assert target.read_bytes() == b"\xef\xbb\xbfONE\r\nMANUAL\nEND\r\nLATEST\nextra\n"
    assert not Path(result.redo[0]["backup_path"]).exists()


@pytest.mark.parametrize("initial", [None, b"", b"old\n", b"\x00\x01"])
def test_conflicting_redo_never_overwrites_or_deletes(history, tmp_path, initial):
    target = tmp_path / "main.txt"
    if initial is not None:
        target.write_bytes(initial)
    op = edit(history, target, b"new\n")
    undo = history.rollback_operations([op], keep_backups=True, capture_redo=True)
    assert (target.read_bytes() if target.exists() else None) == initial
    target.write_bytes(b"manual\n")
    redo = history.rollback_operations(undo.redo)
    assert redo.failed_count == 1
    assert target.read_bytes() == b"manual\n"
    assert Path(undo.redo[0]["backup_path"]).exists()
    versions.release_version(Path(undo.redo[0]["backup_path"]))


def test_review_and_atomic_recheck(history, tmp_path, monkeypatch):
    target = tmp_path / "main.txt"
    target.write_bytes(b"old\n")
    op = edit(history, target, b"new\n")
    op["_reviewed"], op["_desired"] = versions.review_change(target, [op["backup_path"]])
    target.write_bytes(b"NEW\n")
    assert history.rollback_operations([op]).failed_count == 1
    target.write_bytes(b"new\n")
    restore = versions.atomic_restore

    def race(*args):
        target.write_bytes(b"external\n")
        restore(*args)

    monkeypatch.setattr(versions, "atomic_restore", race)
    assert history.rollback_operations([op]).failed_count == 1
    assert target.read_bytes() == b"external\n"
    assert not list(tmp_path.glob(".drifox-restore-*"))


def test_reject_replaced_target(history, tmp_path):
    target = tmp_path / "file"
    op = edit(history, target, b"new")
    other = tmp_path / "other"
    target.rename(other)
    os.link(other, target)
    assert history.rollback_operations([op]).failed_count == 1
    assert target.exists() and other.read_bytes() == b"new"


@pytest.mark.parametrize("corrupt", ["record", "object", "missing", "target"])
def test_corrupt_history_fails_closed(history, tmp_path, corrupt):
    target = tmp_path / "file"
    target.write_bytes(b"x" * 10000)
    op = edit(history, target, b"new")
    path = Path(op["backup_path"])
    block = versions.object_path(path.parent.parent, versions.manifest(path)["before"]["blocks"][0])
    if corrupt == "record":
        path.write_bytes(b"{}")
    elif corrupt == "object":
        block.write_bytes(b"rx")
    elif corrupt == "missing":
        block.unlink()
    else:
        target = tmp_path / "other"
        target.write_bytes(b"new")
        op["file_path"] = str(target)
    result = history.rollback_operations([op])
    assert result.failed_count == 1 and result.reasons[str(target)]
    assert target.read_bytes() == b"new" and path.exists()


def test_large_redo_and_shared_object_quota(history, tmp_path):
    target = tmp_path / "large"
    before = b"a" * (6 * 1024**2)
    target.write_bytes(before)
    after = before[:-1] + b"b"
    first = edit(history, target, after)
    second = edit(history, target, after + b"c", "two")
    root = history._backup_base_dir
    size = sum(p.stat().st_size for p in root.rglob("*") if p.is_file())
    assert size < 100_000
    removed = recorder.enforce_backup_limit(root, (size - 1) / 1024**2, session_store=history._session_store)
    assert Path(first["backup_path"]) in removed
    assert history.get_all_operations_for_session("s") == [second]
    undo = history.rollback_operations([second], keep_backups=True, capture_redo=True)
    assert target.read_bytes() == after
    recorder.enforce_backup_limit(root, 1 / 1024**2, session_store=history._session_store)
    assert not Path(second["backup_path"]).exists()
    assert history.rollback_operations(undo.redo).success_count == 1
    assert target.read_bytes() == after + b"c"
    recorder.enforce_backup_limit(root, 1)
    assert not [p for p in root.rglob("*") if p.is_file()]


def test_legacy_pair_and_truncated_scan(history, tmp_path, monkeypatch):
    root = tmp_path / "backups"
    root.mkdir()
    prior = root / "f_20250204_121011_123456_1.bak"
    latest = root / "f_20250204_121012_123456_2.bak"
    for path in (prior, latest):
        path.write_bytes(b"o" * 128)
        path.with_suffix(".after.bak").write_bytes(b"n" * 128)
    os.utime(latest, (1, 1))
    with monkeypatch.context() as m:
        m.setattr(recorder, "_QUOTA_SCAN_ENTRY_LIMIT", 1)
        assert not recorder.enforce_backup_limit(root, 1 / 1024**2)
    removed = recorder.enforce_backup_limit(root, 400 / 1024**2)
    assert set(removed) == {prior, prior.with_suffix(".after.bak")}
    assert latest.exists() and latest.with_suffix(".after.bak").exists()


def test_long_history_small_edits_and_recovery_without_db(history, tmp_path, capsys):
    target = tmp_path / "main"
    data = random.Random(42).randbytes(1024 * 1024)
    target.write_bytes(data)
    root = history._backup_base_dir
    for i in range(20):
        data = bytes([data[0] ^ (i + 1)]) + data[1:]
        op = edit(history, target, data, str(i))
    size = sum(p.stat().st_size for p in root.rglob("*") if p.is_file())
    assert size < 4 * len(data)
    history._session_store.clear_session_file_operations("s")
    prefix = ["--root", str(root)]
    assert versions._main([*prefix, "verify"]) == 0
    assert "通过 20" in capsys.readouterr().out
    output = tmp_path / "copy"
    args = [*prefix, "export", Path(op["backup_path"]).stem[:16], "after", str(output)]
    assert versions._main(args) == 0
    assert output.read_bytes() == data
    with pytest.raises(SystemExit):
        versions._main(args)


def test_same_file_race_does_not_mix_versions(history, tmp_path):
    target = tmp_path / "file"
    target.write_bytes(b"old")
    started, release = threading.Event(), threading.Event()

    def first():
        with history.edit_transaction("s", "a", "edit", target, b"old", b"A"):
            target.write_bytes(b"A")
            started.set()
            assert release.wait(5)

    def second():
        with history.edit_transaction("s", "b", "edit", target, b"A", b"B"):
            target.write_bytes(b"B")

    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(first)
        assert started.wait(5)
        b = pool.submit(second)
        release.set()
        a.result()
        b.result()
    ops = history.get_all_operations_for_session("s")
    assert [versions.read_snapshot(row["backup_path"], True) for row in ops] == [b"A", b"B"]
    assert history.rollback_operations(ops).success_count == 1
    assert target.read_bytes() == b"old"


def test_sqlite_commit_visible_before_file_change(tmp_path, monkeypatch):
    from plugins.storage_backend.utils.db_manager import DatabaseManager

    monkeypatch.setattr(DatabaseManager, "_instance", None)
    db = DatabaseManager()
    location = tmp_path / "session.db"
    db.connect(str(location))
    target = tmp_path / "script"
    other = sqlite3.connect(location)
    try:
        db.execute_sql(
            "CREATE TABLE file_operations(id INTEGER PRIMARY KEY, session_id, call_id, tool_name, "
            "file_path, backup_path, created_at)"
        )
        repo = FileOperationRepository(db)
        rec = recorder.FileOperationRecorder(SimpleNamespace(record_file_operation=repo.record))
        rec._backup_base_dir = tmp_path / "backups" / "edits"
        synchronous = db.execute_sql("PRAGMA synchronous")
        with rec.edit_transaction("s", "call", "write", target, None, b"content"):
            (backup,) = other.execute("SELECT backup_path FROM file_operations").fetchone()
            assert not target.exists()
            assert versions.read_snapshot(backup, True) == b"content"
            target.write_bytes(b"content")
        assert db.execute_sql("PRAGMA synchronous") == synchronous
        assert repo.get_for_calls("s", [str(i) for i in range(520)] + ["call"])[0]["backup_path"] == backup
    finally:
        other.close()
        db.close()


def test_versioned_partial_revert_and_redo(history, tmp_path):
    from plugins.qt_frontend.widgets.diff_snapshot import toggle_snapshot_change
    from plugins.qt_frontend.widgets.ui_helpers import generate_multi_file_diff_html

    target = tmp_path / "note"
    target.write_bytes(b"one\r\ntwo\r\nthree\r\n")
    op = edit(history, target, b"ONE\r\ntwo\r\nTHREE\r\n")
    report = generate_multi_file_diff_html([op])
    pair = report.snapshots[str(target)]
    reverted = set()
    for undo, first in [(True, b"one"), (False, b"ONE")]:
        assert toggle_snapshot_change(target, tmp_path, pair, reverted, 0, undo, lambda *args: True) == ""
        assert target.read_bytes() == first + b"\r\ntwo\r\nTHREE\r\n"


def test_insertions_reuse_tail_across_sessions(history, tmp_path):
    target = tmp_path / "test.bin"
    data = random.Random(44).randbytes(1024**2)
    target.write_bytes(data)
    for i in range(10):
        data = data[:100] + b"!" + data[100:]
        op = edit(history, target, data, str(i), session=str(i % 2))
    root = history._backup_base_dir
    assert sum(p.stat().st_size for p in root.rglob("*") if p.is_file()) < 2 * len(data)
    assert history.clear_session("0")[0] == 5
    versions._LAYOUTS.clear()
    assert versions.read_snapshot(op["backup_path"], True) == data


def test_active_transaction_survives_prune_and_uncommitted_failure(history, tmp_path):
    root, target = history._backup_base_dir, tmp_path / "script"
    target.write_bytes(b"old")
    with pytest.raises(OSError):
        with history.edit_transaction("s", "a", "edit", target, b"old", b"new"):
            assert recorder.enforce_backup_limit(root, 1 / 1024**2) == []
            raise OSError("file write failed")
    assert target.read_bytes() == b"old"
    assert not list(root.rglob("*.dfx"))
    assert not history.get_all_operations_for_session("s")
    with pytest.raises(RuntimeError):
        with history.edit_transaction("s", "b", "edit", target, b"old", b"new"):
            target.write_bytes(b"new")
            raise RuntimeError("error after replace")
    assert history.rollback_operations(history.get_all_operations_for_session("s")).success_count == 1
    assert target.read_bytes() == b"old"


def test_file_calls_cross_batch_order_and_literal_prefix(history):
    store = history._session_store
    parent = "task_%:测试"
    child = parent + ":1"
    for sid, call in [
        ("other", parent),
        ("s", child + ":0"),
        ("s", "task_xy:测试"),
        ("s", parent + ";"),
        ("s", parent),
        ("s", child),
        ("other", child),
        ("s", "next"),
    ]:
        assert store.record_file_operation(sid, call, "write", "example", "backup")
    calls = [child, "", "next", *[f"unused-{i}" for i in range(200)], parent, child]
    result = store.get_file_operations_for_calls("s", calls)
    assert [row["id"] for row in result] == [2, 5, 6, 8]
    assert store.get_file_operations_for_calls("s", []) == []
