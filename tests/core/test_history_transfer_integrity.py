"""临时 SQLite 数据库上的跨进程保存、归档及项目包往返回归。"""

import json
from importlib import import_module
from zipfile import ZipFile

import pytest
from PyQt5.QtGui import QImage

from plugins.storage_backend.store.session_repository import persist_image_chunks, revive_vision_image_refs
from plugins.storage_backend.utils.history_manager import HistoryManager
from tests.core.test_message_log import store as store
from tests.core.test_session_extras import _msg, _session


@pytest.fixture
def env(tmp_path, store, monkeypatch):
    from plugins.tool_backend.team.team_manager import TeamManager

    # Import can lazily initialize the team manager while the data directory is patched.
    monkeypatch.setattr(TeamManager, "_instance", None)
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(HistoryManager, "_init_storage", lambda self: None)
    engine = import_module("plugins.system-storages.storages.sqlite").SqliteStorageEngine()
    assert engine.store is store
    manager = HistoryManager()
    manager._session_store = engine
    manager._use_sqlite = True
    assert manager.writes_message_log
    manager._ensure_history_loaded()
    return manager, engine, tmp_path


def export(env, records):
    manager, engine, root = env
    for record in records:
        assert engine.save_session(record)
    path = manager.export_project_archive("默认项目", output_path=str(root / "test.drifox_project"))
    assert path
    return path


def test_import_older_backup(env):
    manager, engine, _ = env
    record = _session("same", [_msg("user", "导出前")])
    path = export(env, [record])
    record["messages"].append(_msg("user", "导出后新增"))
    assert engine.save_session(record)
    assert len(engine.get_full_messages("same")) == 2
    manager.get_history_list()
    result = manager.import_project_archive(path)
    after = engine.get_full_messages("same")
    assert any(m["content"] == "导出后新增" for m in after)
    assert result["copies"] == result["session_count"] == 1
    (copy,) = [row for row in manager.get_history_list() if row["session_id"] != "same"]
    assert copy["title"].startswith("[导入副本]")
    assert [m["content"] for m in engine.get_full_messages(copy["session_id"])] == ["导出前"]


def test_portable_image(env, monkeypatch):
    manager, engine, root = env
    img = QImage(8, 8, QImage.Format_RGB32)
    img.fill(0xFFFF0000)
    assert img.save(str(root / "test.png"))
    ref = persist_image_chunks([(root / "test.png").read_bytes()], "image/png", "photo", root)
    record = _session("photo", [_msg("user", [{"type": "text", "text": "颜色"}, ref])])
    path = export(env, [record])
    assert revive_vision_image_refs(engine.get_full_messages("photo"), root)[0]["content"][-1]["type"] == "image_url"
    assert engine.delete_session("photo")
    other = root / "other"
    other.mkdir()
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: other)
    result = manager.import_project_archive(path)
    revived = revive_vision_image_refs(engine.get_full_messages("photo"), other)
    assert result["session_count"] == 1
    with ZipFile(path) as archive:
        assert len([n for n in archive.namelist() if n.startswith("images/")]) == 1
    assert revived[0]["content"][-1]["type"] == "image_url"


def test_session_fields(env):
    manager, engine, _ = env
    data = dict(
        pinned=True,
        user_edited_title=True,
        metadata={"agent_runtime": "fox-runtime", "model_name": "test-model"},
        team_name="team",
        team_run_id="run1",
        agent_name="alice",
        team_members='["alice"]',
    )
    record = dict(_session("fields", [_msg("user", "内容")]), **data)
    path = export(env, [record])
    with ZipFile(path) as archive:
        saved = json.loads(archive.read(next(n for n in archive.namelist() if n.startswith("sessions/"))))
        assert all(saved.get(k) == v for k, v in data.items())
    assert engine.delete_session("fields")
    result = manager.import_project_archive(path)
    restored = engine.get_full_session("fields")
    lost = {k: restored.get(k) for k, v in data.items() if restored.get(k) != v}
    assert result["session_count"] == 1 and not lost


def test_warm_history(env):
    manager, engine, _ = env
    path = export(env, [_session("new", [_msg("user", "会话")])])
    assert engine.delete_session("new")
    assert not manager.get_history_list()
    result = manager.import_project_archive(path)
    assert engine.get_full_messages("new")
    cached = [s["session_id"] for s in manager.get_history_list()]
    uncached = [s["session_id"] for s in manager.get_history_list(with_messages=True)]
    assert result["session_count"] == 1
    assert cached == uncached == ["new"]


def test_partial_import(env, monkeypatch):
    manager, engine, _ = env
    path = export(env, [_session(s, [_msg("user", s)]) for s in ("a", "b")])
    for s in ("a", "b"):
        assert engine.delete_session(s)
    original = engine.save_session
    monkeypatch.setattr(manager, "_retry_later", lambda: None)
    monkeypatch.setattr(engine, "save_session", lambda row: row["session_id"] != "b" and original(row))
    result = manager.import_project_archive(path)
    before = len(engine.project_records("默认项目"))
    monkeypatch.setattr(engine, "save_session", original)
    manager._retry_failed_writes()
    after = len(engine.project_records("默认项目"))
    assert before == result["session_count"] == 1
    assert len(result["pending"]) == 1 and not result["failed"]
    assert after == result["total"] == 2
    assert manager.update_session_by_id("b", [_msg("user", "重试后继续")])


def restore(manager, path):
    from types import SimpleNamespace
    from plugins.qt_frontend.widgets.conversation.history_sessions_mixin import HistorySessionMixin

    view = SimpleNamespace(
        history_manager=manager, _refresh_history_page_if_active=lambda: None, _notify_history_data_changed=lambda: None
    )
    return HistorySessionMixin._on_archived_session_restored(view, str(path), notify=False)


def test_archive_edited_midway(env, monkeypatch):
    manager, engine, root = env
    record = _session("parallel", [_msg("user", "问题")])
    assert engine.save_session(record)
    save = manager._write_archive_file

    def add_after_snapshot(*args, **kwargs):
        ok = save(*args, **kwargs)
        record["messages"].append(_msg("assistant", "归档期间刚完成的回答"))
        assert engine.save_session(record)
        return ok

    monkeypatch.setattr(manager, "_write_archive_file", add_after_snapshot)
    assert not manager._archive_session_record({"session_id": "parallel"})
    assert len(engine.get_full_messages("parallel")) == 2
    assert manager.archive_dir.is_relative_to(root)
    assert not manager.get_archived_sessions()
    assert list(manager.archive_dir.glob("*.incomplete"))


@pytest.mark.parametrize("damage", ["none", "body", "missing_row", "missing_header"])
def test_archive_restore(env, damage):
    from compression import zstd
    from plugins.storage_backend.store.archive_codec import read_archive_header

    manager, engine, root = env
    record = dict(
        _session("archive", [_msg("user", "问题"), _msg("assistant", "完整答案"), _msg("user", "追问")]),
        metadata={"agent_runtime": "fox-runtime"},
        pinned=True,
        team_run_id="t1",
    )
    assert engine.save_session(record)
    assert manager._archive_session_record({"session_id": "archive"})
    assert manager.archive_dir.is_relative_to(root)
    (path,) = manager.archive_dir.glob("*.jsonl.zst")
    assert read_archive_header(path)["team_run_id"] == "t1"
    if damage != "none":
        lines = zstd.decompress(path.read_bytes()).splitlines(keepends=True)
        assert len(lines) == 4
        if damage == "body":
            lines[2] = lines[2][:-2] + b"\n"
        elif damage == "missing_row":
            del lines[2]
        else:
            del lines[0]
        path.write_bytes(zstd.compress(b"".join(lines)))
    result = restore(manager, path)
    after = engine.get_full_session("archive") or {}
    if damage != "none":
        assert path.exists() and not result and not after
    else:
        assert result and not path.exists() and len(after["messages"]) == 3
        assert after["team_run_id"] == "t1" and after["pinned"] and after["metadata"] == record["metadata"]


def test_git_file_limit(env, monkeypatch):
    import subprocess

    manager, engine, root = env
    assert engine.save_session(_session("files", [_msg("user", "文件")]))
    work = root / "repo"
    work.mkdir()
    (work / ".git").mkdir()
    names = [f"file{i:04}.txt" for i in range(501)]
    for name in names:
        (work / name).touch()

    with (work / names[0]).open("r+b") as large:
        large.truncate(50 * 1024 * 1024)

    def git_stub(args, **kw):
        assert args[0] == "git"
        out = "\0".join(names) + "\0" if "ls-files" in args else "test"
        return subprocess.CompletedProcess(args, 0, stdout=out, stderr="")

    monkeypatch.setattr(subprocess, "run", git_stub)
    result = manager.export_project_archive(
        "默认项目", str(work), str(root / "files.drifox_project"), with_summary=True
    )
    path = result["path"]
    with ZipFile(path) as archive:
        actual = [n for n in archive.namelist() if n.startswith("git_files/")]
        meta = json.loads(archive.read("project.json"))
    assert len(actual) == meta["git_file_count"] == 499
    assert meta["skipped_files"] == result["skipped_files"] == {"超过 500 个文件上限": 1, "达到 50 MiB 上限": 1}


@pytest.mark.parametrize("kind", ["project", "session", "control"])
def test_delayed_snapshot(env, kind):
    manager, engine, root = env
    previous = [_msg("user", "导入之前的旧快照")]
    incoming = [_msg("user", "导入的新版"), _msg("assistant", "答案")]
    path = export(env, [_session("delayed", incoming)])
    assert engine.delete_session("delayed")
    if kind == "control":
        assert manager.save_session(previous, session_id="delayed")
    ticket = manager.reserve_snapshot("delayed")
    if kind == "project":
        assert manager.import_project_archive(path)["session_count"] == 1
    elif kind == "session":
        with ZipFile(path) as archive:
            data = archive.read(next(n for n in archive.namelist() if n.startswith("sessions/")))
        session = root / "incoming.json"
        session.write_bytes(data)
        assert manager.import_from_json(str(session))
    else:
        assert manager.save_session(incoming, session_id="delayed")
    assert len(engine.get_full_messages("delayed")) == 2
    accepted = manager.commit_snapshot("delayed", ticket, lambda: manager.update_session_by_id("delayed", previous))
    after = engine.get_full_messages("delayed")
    assert not accepted and len(after) == 2


@pytest.mark.parametrize("action", ["pin_another", "continue_same", "control"])
def test_external_changes(env, action):
    import sqlite3
    from contextlib import closing

    manager, engine, root = env
    for sid in ("a", "b"):
        assert manager.save_session([_msg("user", "最初")], session_id=sid, title="原标题")
    assert len(manager.get_history_list()) == 2
    db = engine.store._db._conn.execute("PRAGMA database_list").fetchone()[2]
    from pathlib import Path

    assert Path(db).resolve().is_relative_to(root.resolve())
    with closing(sqlite3.connect(db)) as other, other:
        other.execute("UPDATE sessions SET title=?,user_edited_title=1 WHERE session_id='a'", ("外部手工标题",))
    assert manager._db_signature() != manager._db_signature_stored
    if action == "pin_another":
        assert manager.set_session_pinned("b", True)
    if action == "continue_same":
        assert manager.update_session_by_id("a", [_msg("user", "最初"), _msg("assistant", "后续")])
    titles = {r["session_id"]: r["title"] for r in manager.get_history_list(sync_db=True)}
    actual = engine.get_full_session("a")
    assert titles["a"] == actual["title"] == "外部手工标题"


@pytest.mark.parametrize("operation", ["move", "rename", "pin_control"])
def test_failed_save_project_change(env, monkeypatch, operation):
    manager, engine, _ = env
    before = [_msg("user", "内容")]
    latest = [*before, _msg("assistant", "待重试的回复")]
    assert manager.save_session(before, session_id="m", project="项目一")
    monkeypatch.setattr(manager, "_retry_later", lambda: None)
    save = engine.save_session
    monkeypatch.setattr(engine, "save_session", lambda record: False)
    with pytest.raises(OSError):
        manager.update_session_by_id("m", latest)
    monkeypatch.setattr(engine, "save_session", save)
    assert "m" in manager._failed_records
    if operation == "move":
        ok = manager.move_to_project_by_id("m", "项目二")
    elif operation == "rename":
        ok = manager.rename_project("项目一", "项目二")
    else:
        ok = manager.set_session_pinned("m", True)
    immediate = engine.get_full_session("m")
    manager._retry_failed_writes()
    final = engine.get_full_session("m")
    assert len(final["messages"]) == 2
    assert ok
    if operation == "pin_control":
        assert immediate["pinned"] and final["pinned"]
    else:
        assert immediate["project"] == final["project"] == "项目二"


@pytest.mark.parametrize("action", ["delete", "append"])
def test_second_history_writer(env, action):
    import os
    import subprocess
    import sys

    first, engine, root = env
    before = [_msg("user", "问题")]
    assert first.save_session(before, session_id="shared")
    code = """
import sys
from plugins.storage_backend.store.session_store import SessionStore
SessionStore._start_background_maintenance = lambda *a: None
store=SessionStore(sys.argv[1])
assert store.is_initialized
assert len(store.get_full_messages("shared")) == 1
if sys.argv[2] == "delete":
    assert store.delete_session("shared")
else:
    record = store.session_repo.get_full_session("shared")
    record["messages"].append({"role":"assistant","content":"其他写入端的回复"})
    assert store.save_session(record)
store.close()
"""
    subprocess.run(
        [sys.executable, "-c", code, str(root), action],
        check=True,
        timeout=20,
        env=dict(os.environ, DRIFOX_DATA_DIR=str(root), QT_QPA_PLATFORM="offscreen"),
    )
    if action == "delete":
        assert engine.get_full_session("shared") is None
    else:
        assert engine.get_full_messages("shared")[-1]["content"] == "其他写入端的回复"
    try:
        accepted = first.update_session_by_id("shared", [*before, _msg("assistant", "旧窗口的回复")])
    except OSError:
        accepted = False
    after = engine.get_full_session("shared")
    visible = [m["content"] for m in (after or {}).get("messages", [])]
    assert not accepted and "shared" not in first._failed_records
    assert first.save_session([_msg("user", "本地新增")], session_id="other")
    assert ("shared" in [s["session_id"] for s in first.get_history_list(sync_db=True)]) == (action == "append")
    if action == "delete":
        assert after is None
    else:
        assert "其他写入端的回复" in visible


def test_import_open_ticket(env, monkeypatch):
    from plugins.storage_backend.utils import history_manager

    manager, engine, _ = env
    path = export(env, [_session("open", [_msg("user", "新版")])])
    assert manager.save_session([_msg("user", "旧版")], session_id="open")
    from types import SimpleNamespace

    monkeypatch.setattr(history_manager, "dispatch", SimpleNamespace(call_later=lambda *a: None))
    current = manager.prepare_session_open("open")
    assert current["messages"][0]["content"] == "旧版"
    result = manager.import_project_archive(path)
    assert result["copies"] == 1
    (copy,) = [s for s in manager.get_history_list() if s["session_id"] != "open"]
    assert engine.get_full_messages(copy["session_id"])[0]["content"] == "新版"
    from unittest.mock import Mock

    read = Mock(wraps=manager.get_session_by_session_id)
    monkeypatch.setattr(manager, "get_session_by_session_id", read)
    persisted = engine.get_full_messages("open")[0]["content"]
    opened = manager.consume_session_open("open", current["_open_ticket"])["messages"][0]["content"]
    read.assert_called_once_with("open", cache_messages=False)
    assert opened == persisted == "旧版"


def test_prepare_open_uses_basic_storage_fallback_and_validates_body(env, monkeypatch):
    from unittest.mock import Mock
    from types import SimpleNamespace
    from plugins.storage_backend.utils import history_manager

    manager, _, _ = env
    full = {"session_id": "old", "messages": [_msg("user", "兼容正文")], "message_count": 1}
    engine = SimpleNamespace(is_initialized=True, get=Mock(return_value=full))
    manager._session_store = engine
    monkeypatch.setattr(manager, "get_session_by_session_id", lambda *a, **k: {
        "session_id": "old", "messages": [], "message_count": 1, "_messages_released": True,
    })
    monkeypatch.setattr(history_manager, "dispatch", SimpleNamespace(call_later=lambda *a: None))
    prepared = manager.prepare_session_open("old")
    engine.get.assert_called_once_with("old")
    prepared["messages"][0]["content"] = "界面改写"
    restored = manager.consume_session_open("old", prepared["_open_ticket"])
    assert restored["messages"][0]["content"] == "兼容正文"
    assert full["messages"][0]["content"] == "兼容正文"
    engine.get.return_value = {"session_id": "other", "messages": [], "message_count": 0}
    with pytest.raises(OSError, match="会话编号或正文不完整"):
        manager.prepare_session_open("old")
    engine.get.return_value = None
    assert manager.prepare_session_open("old") is None


def test_failed_create_remains_insert_only(env, monkeypatch):
    manager, engine, _ = env
    save = engine.save_session
    monkeypatch.setattr(manager, "_retry_later", lambda: None)
    monkeypatch.setattr(engine, "save_session", lambda record: False)
    with pytest.raises(OSError):
        manager.save_session([_msg("user", "新建失败")], session_id="create")
    monkeypatch.setattr(engine, "save_session", save)
    assert save(_session("create", [_msg("user", "先写入的版本")]))
    with pytest.raises(OSError):
        manager.update_session_by_id("create", [_msg("user", "迟到的修改")])
    manager._retry_failed_writes()
    assert engine.get_full_messages("create")[0]["content"] == "先写入的版本"


@pytest.mark.parametrize("operation", ["retry", "clear", "save"])
def test_other_write_wins_against_old_version(env, monkeypatch, operation):
    manager, engine, _ = env
    assert manager.save_session([_msg("user", "原始消息")], session_id="race")
    if operation == "retry":
        save = engine.save_session
        monkeypatch.setattr(manager, "_retry_later", lambda: None)
        monkeypatch.setattr(engine, "save_session", lambda record: False)
        with pytest.raises(OSError):
            manager.update_session_by_id("race", [_msg("user", "等待重试")])
        monkeypatch.setattr(engine, "save_session", save)
    assert engine.save_session(_session("race", [_msg("user", "最新内容")]))
    if operation == "retry":
        manager._retry_failed_writes()
    elif operation == "clear":
        assert not manager.save_cleared_session("race")
    else:
        with pytest.raises(OSError):
            manager.save_session([_msg("user", "旧快照")], session_id="race")
    assert "race" not in manager._failed_records
    assert engine.get_full_messages("race")[0]["content"] == "最新内容"


def test_repeated_project_extraction_keeps_previous_files(env):
    from pathlib import Path

    manager, _, root = env
    path = root / "project.drifox_project"
    folders = []
    for value in ("第一份", "第二份"):
        with ZipFile(path, "w") as archive:
            archive.writestr("sessions/demo.json", json.dumps(_session("demo", [_msg("user", value)])))
            archive.writestr("git_files/note.txt", value)
        result = manager.import_project_archive(str(path))
        folders.append(Path(result["extract_dir"]))
    assert all(folder.is_relative_to(root) for folder in folders)
    assert [(folder / "note.txt").read_text() for folder in folders] == ["第一份", "第二份"]


def test_incomplete_project_reports_missing_image_and_session(env):
    manager, engine, root = env
    path = root / "incomplete.drifox_project"
    ref = persist_image_chunks([b"original"], "image/png", "photo", root)
    with ZipFile(path, "w") as archive:
        archive.writestr("project.json", json.dumps({"version": 2, "session_count": 3}))
        archive.writestr("sessions/ok.json", json.dumps(_session("ok", [_msg("user", "完整")])))
        archive.writestr("sessions/photo.json", json.dumps(_session("photo", [_msg("user", [ref])])))
    result = manager.import_project_archive(str(path))
    assert result["total"] == 3 and result["missing"] == 1
    assert result["session_count"] == 1 and result["failed"] == ["sessions/photo.json"]
    assert engine.get_full_session("ok") and not engine.get_full_session("photo")


@pytest.mark.parametrize("problem", ["released", "summary", "missing-row", "empty"])
def test_restore_only_imports_complete_legacy_files(env, problem):
    manager, engine, root = env
    record = _session("older", [])
    if problem == "released":
        record["_messages_released"] = True
    elif problem == "summary":
        record["message_count"] = 1
    elif problem == "missing-row":
        record.update(messages=[_msg("user", "仅第一条")], archive_message_rows=2)
    path = manager.archive_dir / "older.json"
    original = json.dumps(record).encode()
    path.write_bytes(original)

    if problem == "empty":
        assert restore(manager, path)
        assert not path.exists()
        assert engine.get_full_session("older")["messages"] == []
    else:
        assert not restore(manager, path)
        assert path.read_bytes() == original
        assert engine.get_full_session("older") is None
        assert manager.peek_session_record("older") is None


def test_project_import_does_not_count_an_incomplete_record_as_restored(env):
    manager, engine, root = env
    path = root / "incomplete.drifox_project"
    with ZipFile(path, "w") as archive:
        archive.writestr("project.json", json.dumps({"version": 2, "session_count": 2}))
        archive.writestr("sessions/good.json", json.dumps(_session("good", [_msg("user", "可还原")])))
        archive.writestr("sessions/bad.json", json.dumps(dict(_session("bad", []), message_count=3)))

    result = manager.import_project_archive(str(path))
    assert result["total"] == 2 and result["session_count"] == 1
    assert result["failed"] == ["sessions/bad.json"]
    assert engine.get_full_session("good") and engine.get_full_session("bad") is None


@pytest.mark.parametrize("replace", [False, True])
def test_restore_preserves_an_archive_changed_during_import(env, monkeypatch, replace):
    manager, engine, root = env
    path = manager.archive_dir / "old.json"
    path.write_bytes(json.dumps(_session("read", [_msg("user", "已读")])).encode())
    newer = json.dumps(_session("next", [_msg("user", "另一份归档")])).encode()
    original_import = manager.import_from_json

    def change_file(filename):
        result = original_import(filename)
        if replace:
            fresh = root / "fresh.json"
            fresh.write_bytes(newer)
            fresh.replace(path)
        else:
            path.write_bytes(newer)
        return result

    monkeypatch.setattr(manager, "import_from_json", change_file)
    assert restore(manager, path)
    assert engine.get_full_session("read")["messages"][0]["content"] == "已读"
    assert engine.get_full_session("next") is None
    assert path.read_bytes() == newer


def test_failed_archive_restore_keeps_file(env, monkeypatch):
    manager, engine, _ = env
    assert manager._write_archive_file(_session("retained", [_msg("user", "内容")]))
    (path,) = manager.archive_dir.glob("*.jsonl.zst")
    monkeypatch.setattr(manager, "_retry_later", lambda: None)
    monkeypatch.setattr(engine, "save_session", lambda row: False)
    assert not restore(manager, path)
    assert path.is_file() and not engine.get_full_session("retained")


def test_summary_warns_on_partial_import(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from plugins.qt_frontend.widgets.conversation import project_mixin as ui

    result = dict(
        project_name="示例",
        session_count=2,
        total=4,
        copies=1,
        pending=["a.json"],
        failed=["b.json"],
        skipped_files={"达到 50 MiB 上限": 2},
    )
    manager = HistoryManager.__new__(HistoryManager)
    manager.import_project_archive = lambda _: result
    view = SimpleNamespace(history_manager=manager)
    warning = Mock()
    monkeypatch.setattr(ui.InfoBar, "warning", warning)
    monkeypatch.setattr(ui.TabManagerWindow, "get_instance", lambda: view)
    assert ui.ProjectMixin._do_import_project_archive(view, "demo.drifox_project")
    message = warning.call_args.kwargs["content"]
    assert all(part in message for part in ("2 / 4", "副本", "等待重试", "a.json", "导入失败", "b.json", "50 MiB"))
    summaries = []
    assert ui.ProjectMixin._do_import_project_archive(view, "demo.drifox_project", summaries=summaries)
    assert summaries[0].startswith("⚠ ") and "demo.drifox_project" in summaries[0]
    assert warning.call_count == 1


def test_export_thread_delivers_skipped_file_counts(env, monkeypatch):
    from plugins.qt_frontend.widgets.conversation import project_mixin as ui

    manager, engine, root = env
    assert engine.save_session(_session("files", [_msg("user", "项目")]))
    monkeypatch.setattr(manager, "_collect_git_info", lambda _: {"root": str(root)})
    monkeypatch.setattr(manager, "_add_git_files_to_zip", lambda *_: (0, {"读取失败": 2}))
    path = str(root / "demo.drifox_project")
    monkeypatch.setattr(manager, "project_root_dirs", lambda names: {"默认项目": str(root)})
    worker = ui._ProjectExportThread(manager, "默认项目", path)
    results = []
    worker.exportDone.connect(lambda *args: results.append(args))
    worker.run()
    assert results == [(path, "", {"读取失败": 2})]
    assert "读取失败" in ui._file_export_notice(results[0][-1])


def test_reload_during_retry_keeps_latest_local_snapshot(env, monkeypatch):
    manager, engine, _ = env
    assert manager.save_session([_msg("user", "问题")], session_id="pending")
    save = engine.save_session
    monkeypatch.setattr(manager, "_retry_later", lambda: None)
    monkeypatch.setattr(engine, "save_session", lambda record: False)
    with pytest.raises(OSError):
        manager.update_session_by_id("pending", [_msg("user", "问题"), _msg("assistant", "待重试")])
    monkeypatch.setattr(engine, "save_session", save)
    assert save(_session("other", [_msg("user", "触发重新加载")]))
    rows = {r["session_id"]: r for r in manager.get_history_list(sync_db=True, with_messages=True)}
    assert "other" in rows
    assert manager.get_session_by_session_id("pending")["messages"][-1]["content"] == "待重试"
    manager._retry_failed_writes()
    assert engine.get_full_messages("pending")[-1]["content"] == "待重试"


@pytest.mark.parametrize("project", [None, "默认项目"])
def test_background_archive_skips_uncommitted_snapshot(env, monkeypatch, project):
    from unittest.mock import Mock

    manager, engine, _ = env
    assert engine.save_session(_session("async", [_msg("user", "问题")]))
    monkeypatch.setattr(manager, "_archive_write_signals", Mock())
    if project:
        monkeypatch.setattr(engine, "cleanup_archived_project", lambda *args: False)
    else:
        monkeypatch.setattr(engine, "delete_archived_session", lambda *args: False)
    manager._run_archive_task(1, [{"session_id": "async"}], project, None)
    assert not manager.get_archived_sessions()
    assert list(manager.archive_dir.glob("*.incomplete"))
    assert engine.get_full_messages("async")[0]["content"] == "问题"


def test_recover_archive_with_live_id_as_copy(env):
    manager, engine, _ = env
    assert manager._write_archive_file(_session("same", [_msg("user", "归档版本")]))
    (path,) = manager.archive_dir.glob("*.jsonl.zst")
    assert manager.save_session([_msg("user", "本地版本")], session_id="same")
    assert restore(manager, path)
    assert not path.exists()
    assert engine.get_full_messages("same")[0]["content"] == "本地版本"
    (copy,) = [row for row in manager.get_history_list() if row["session_id"] != "same"]
    assert engine.get_full_messages(copy["session_id"])[0]["content"] == "归档版本"


def test_project_restore_existing_file_at_directory_name(tmp_path):
    from pathlib import Path

    from plugins.storage_backend.utils.project_transfer import restore_files

    source = tmp_path / "source"
    source.mkdir()
    (source / "readme").write_bytes(b"new")
    occupied = tmp_path / "demo"
    occupied.write_bytes(b"old")
    result = restore_files(dict(extract_dir=source, project_name="demo"), tmp_path)
    assert result["conflict"] and occupied.read_bytes() == b"old"
    assert (Path(result["path"]) / "readme").read_bytes() == b"new"


def test_project_restore_copy_failure_allows_retry(tmp_path, monkeypatch):
    from plugins.storage_backend.utils import project_transfer

    source, target = tmp_path / "source", tmp_path / "demo"
    source.mkdir()
    target.mkdir()
    (target / "mine").write_bytes(b"old")
    (source / "readme").write_bytes(b"new")
    payload = dict(extract_dir=source, project_name="demo")
    with monkeypatch.context() as patch:
        def fail_copy(src, dest):
            dest.write(b"partial")
            raise OSError("disk full")

        patch.setattr(project_transfer.shutil, "copyfileobj", fail_copy)
        with pytest.raises(OSError, match="disk full"):
            project_transfer.restore_files(payload, tmp_path)
    assert list(target.iterdir()) == [target / "mine"]
    assert not project_transfer.restore_files(payload, tmp_path)["conflict"]
    assert (target / "readme").read_bytes() == b"new"


def test_project_export_partial_zip_member_preserves_previous_archive(env, monkeypatch):
    import subprocess

    manager, engine, root = env
    assert engine.save_session(_session("partial", [_msg("user", "导出")]))
    previous = root / "saved.drifox_project"
    previous.write_bytes(b"previous")
    (root / "note").write_bytes(b"contents")
    monkeypatch.setattr(manager, "_collect_git_info", lambda _: {"root": str(root)})
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess([], 0, stdout="note\0"))

    def broken_write(archive, path, arcname):
        with archive.open(arcname, "w") as entry:
            entry.write(b"par")
            raise OSError("read interrupted")

    monkeypatch.setattr(ZipFile, "write", broken_write)
    assert manager.export_project_archive("默认项目", output_path=str(previous)) is None
    assert previous.read_bytes() == b"previous"
    assert not list(root.glob(".saved.*.tmp"))


def test_incomplete_project_reports_missing_tracked_files(env):
    from types import SimpleNamespace

    from plugins.qt_frontend.widgets.conversation import project_mixin as ui

    manager, _, root = env
    path = root / "missing-files.drifox_project"
    with ZipFile(path, "w") as archive:
        archive.writestr("project.json", json.dumps({"git_file_count": 2}))
        archive.writestr("sessions/demo.json", json.dumps(_session("demo", [_msg("user", "会话")])))
        archive.writestr("git_files/", b"")
    view = SimpleNamespace(
        history_manager=manager,
        _build_project_root_dir_map=lambda _: {},
        _default_workspaces_dir=lambda: root / "workspace",
    )
    summaries = []
    assert ui.ProjectMixin._do_import_project_archive(view, str(path), summaries=summaries)
    assert summaries[0].startswith("⚠ ") and "缺少 2 个项目文件" in summaries[0]


def test_history_archive_scope_and_confirmation_version(env):
    from plugins.qt_frontend.dependencies import history_edits

    manager, engine, root = env
    record = _session("older", [_msg("user", "原始消息")])
    source = root / "outside.json"
    source.write_bytes(json.dumps(record).encode())
    assert not restore(manager, source)
    assert source.exists() and engine.get_full_session("older") is None
    path = manager.archive_dir / "inside.json"
    path.write_bytes(source.read_bytes())
    version = history_edits("history_archive_version", str(path))
    assert version
    assert history_edits("history_rename_legacy_archive", str(path), "已改名")
    assert not history_edits("history_delete_archive", str(path), version)
    assert json.loads(path.read_bytes())["title"] == "已改名"
    current = history_edits("history_archive_version", str(path))
    assert history_edits("history_delete_archive", str(path), current)
    assert not path.exists()
    assert not history_edits("history_delete_archive", str(path), current)


def test_project_bundle_restores_only_exact_binding(env, monkeypatch):
    from plugins.storage_backend.utils import project_transfer

    manager, _, root = env
    project = "甲" * 40 + "乙"
    stage = root / "stage"
    stage.mkdir()
    (stage / "note").write_bytes(b"new")
    target = root / "bound"
    target.mkdir()
    payload = dict(project_name=project, session_count=1, extract_dir=str(stage), original_root=str(target))
    monkeypatch.setattr(manager, "import_project_archive", lambda _: payload)
    monkeypatch.setattr(manager, "project_root_dirs", lambda names: {names[0]: str(target)})
    result = manager.import_project_bundle("selected")
    assert result["project"] == project and result["restored"]["original"]
    assert (target / "note").read_bytes() == b"new"
    assert "extract_dir" not in result

    def fail(*args):
        raise OSError("busy")

    monkeypatch.setattr(project_transfer, "restore_files", fail)
    result = manager.import_project_bundle("selected")
    assert result["status"] == "partial" and result["imported"] == 1
    assert result["issues"]["staged"] == str(stage)


@pytest.mark.parametrize("fail", [False, True])
def test_project_url_thread_owns_only_download(tmp_path, monkeypatch, fail):
    from plugins.qt_frontend.widgets.conversation import project_mixin as ui
    from plugins.storage_backend.utils import project_transfer

    owned = tmp_path / "download"
    owned.write_bytes(b"local")
    selected = tmp_path / "selected"
    selected.write_bytes(b"user")
    monkeypatch.setattr(project_transfer, "download", lambda url: owned)
    events = []

    def consume(path):
        assert path == str(owned) and owned.is_file()
        if fail:
            raise RuntimeError("busy")
        return {"status": "complete", "project": "demo"}

    from types import SimpleNamespace
    from plugins.session_storage import connection

    monkeypatch.setattr(connection, "history", lambda: SimpleNamespace(import_project_bundle=consume))
    worker = ui._ProjectUrlImportThread("https://example.invalid")
    worker.completed.connect(lambda result, error: events.append((result, error)))
    worker.run()
    assert not owned.exists() and selected.read_bytes() == b"user"
    assert events == ([(None, "busy")] if fail else [({"status": "complete", "project": "demo"}, "")])
