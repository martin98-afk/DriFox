"""真实桌面进程和后端执行进程，在独立目录运行两次以验证重启。"""

import json
import os
from pathlib import Path
import subprocess
import sys
import threading

import pytest


def _watch_files(worker):
    home = Path.home()
    events = []

    def record(event, args):
        if event not in {"sqlite3.connect", "open", "os.remove", "os.rename"}:
            return
        if not args or not isinstance(args[0], (str, Path)):
            return
        if event == "sqlite3.connect" or any(
            key in str(args[0]) for key in ("sessions.db", "clean_shutdown.flag", "browser.db")
        ):
            events.append(event)
            if worker and event == "sqlite3.connect" and "sessions.db" in str(args[0]):
                (home / "writer").write_bytes(str(os.getpid()).encode())

    sys.addaudithook(record)
    return events


def _worker():
    _watch_files(True)
    import main
    from drifox_zero import configure

    configure(Path.cwd(), mode="cli")
    from plugins.foundation.infra import dispatch

    def publish():
        if not (Path.home() / "publish").exists():
            dispatch.call_later(20, publish)
            return
        from plugins.storage_backend.utils.history_manager import shared_history

        from plugins.session_backend.capabilities.ui_core import _session_persist

        assert _session_persist(None)({
            "messages": [dict(role="user", content="后台创建")],
            "name": "后台", "session_id": "remote", "originating_project": "异步",
        })
        assert shared_history().get_session_header("remote")["project"] == "异步"

    dispatch.call_later(20, publish)
    main.main()


def _desktop(restore):
    events = _watch_files(False)
    from drifox_zero import configure

    configure(Path.cwd(), mode="desktop")
    from drifox_zero.process_pool import start_process
    from plugins.qt_frontend.dependencies import (
        session_queries, backend_connect, dispatch, engine_memory, finish_history, prepare_history, shared_history, token_usage_stats,
    )
    from PyQt5.QtWidgets import QApplication
    from plugins.qt_frontend.dispatch import install_dispatcher
    from plugins.qt_frontend.session_client import SessionClient
    from plugins.qt_frontend.utils.preheat import _preheat_session_store, _preheat_session_storage
    from plugins.integrations.local_service.session_handler import APIHistoryManager
    from plugins.session_storage.capabilities.db_guard import PluginDBProxy
    from plugins.storage_backend.store.session_store import SessionStore
    from plugins.storage_backend.utils.history_manager import HistoryManager

    app = QApplication([])
    assert app.platformName() == "offscreen"
    install_dispatcher()
    from plugins.backend_host.dependencies import bind_desktop
    from plugins.storage_backend.utils.db_manager import DatabaseManager

    bind_desktop()
    with pytest.raises(PermissionError):
        DatabaseManager().connect(str(Path.home() / "sessions.db"))
    hub = start_process(entry=__file__, flag="--backend-worker", post=dispatch.post, parallel=True)
    data = {}
    try:
        boot = []
        def preheat():
            _preheat_session_store()
            boot.append(True)
        threading.Thread(target=preheat, daemon=True).start()
        assert dispatch.wait_for(lambda: bool(boot), 12000)
        _preheat_session_storage()
        desktop = backend_connect()
        clients = [SessionClient(scope, app, transport=desktop) for scope in ("one", "two")]
        for client in clients:
            client.initialize(workdir=str(Path.home()))
        history = clients[0].history_manager
        engine = clients[1].session_store
        assert history is clients[1].history_manager
        assert engine.is_initialized and prepare_history()
        with pytest.raises(PermissionError):
            DatabaseManager().connect(str(Path.home() / "sessions.db"))
        assert not any(hasattr(engine, key) for key in ("_db", "store", "session_repo", "save", "execute_sql"))
        assert not hasattr(history, "_history_sessions")
        assert history is shared_history()
        memory = engine_memory()
        plugin = PluginDBProxy("phase2")
        from importlib import import_module

        assert dispatch.wait_for(lambda: hub.ready, 8000)
        browser = import_module("plugins.system-browser.ui.data")
        if not restore:
            browser.record_history("https://example.org/", "浏览记录")
            assert browser.add_bookmark("https://example.org/", "书签")
            assert browser.save_password_index("key", "https://example.org", "用户名")
            assert browser.upsert_download("https://example.org/file", state="finished")
        assert browser.recent_web_pages()[0]["title"] == "浏览记录"
        assert browser.query_bookmarks()[0]["title"] == "书签"
        assert browser.query_downloads()[0]["state"] == "finished"
        assert browser.query_saved_passwords()[0]["username"] == "用户名"
        if not restore:
            path = str(Path.home())
            assert memory.set_project_workspaces("测试", [path])
            assert plugin.ensure_schema(["CREATE TABLE IF NOT EXISTS plugin_phase2_notes (text TEXT)"])[0]
            assert plugin.execute_immediate("INSERT INTO plugin_phase2_notes VALUES (?)", ("记录",))[0]
            assert not plugin.execute("SELECT title FROM sessions")[0]
            assert engine.add_input_history("历史输入")
            api = APIHistoryManager(history)
            api.save_session([dict(role="user", content="接口保存")], "接口会话", "api")
            assert history.get_session_header("api")["title"] == "接口会话"
            assert api.archive_history(api.find_index_by_session_id("api"))
            assert history.get_session_header("api") is None
            history.save_session([dict(role="user", content="待删除")], session_id="doomed", project="清理")
            assert history.remove_project("清理") == ["doomed"]
            assert history.get_session_header("doomed") is None
            for sid in ("keep", "remove", "archive", "project"):
                project = "整组" if sid == "project" else "初始"
                history.save_session([dict(role="user", content="正文" + sid)], title="原名", session_id=sid, project=project)
            assert history.rename_session("keep", "自动标题", manual=False)
            assert history.rename_session("keep", "用户改名")
            assert not history.rename_session("keep", "过时的自动标题", manual=False)
            assert history.move_to_project_by_id("keep", "目标")
            assert history.rename_project("目标", "新项目")
            assert history.set_session_pinned("keep", True)
            api.save_session([dict(role="user", content="接口更新")], "旧标题", "keep")
            assert history.update_session_by_id("keep", [dict(role="user", content="最新内容")])
            rows = history.get_history_list("新项目")
            assert len(rows) == 1
            rows[0]["title"] = "不应回写"
            assert history.get_session_header("keep")["title"] == "用户改名"
            assert history.delete_history_by_id("remove")
            for project, sid in ((False, "archive"), (True, "project")):
                done = []
                if project:
                    assert history.archive_project_async(
                        "整组", on_done=lambda ids, ok: done.append(ids if ok else None), report_status=True
                    ) == 1
                else:
                    assert history.archive_session_ids_async([sid], on_done=done.append) == 1
                assert dispatch.wait_for(lambda: bool(done), 8000)
                assert done == [[sid]], done
            empty = []
            assert history.archive_project_async(
                "空项目", on_done=lambda ids, ok: empty.append((ids, ok)), report_status=True
            )
            assert dispatch.wait_for(lambda: bool(empty), 8000)
            assert empty == [([], True)]
            class Listener:
                def notify(self):
                    revisions.append(history.revision)
            listener = Listener()
            revisions = []
            history.subscribe(listener.notify)
            (Path.home() / "publish").touch()
            assert dispatch.wait_for(lambda: bool(revisions) and history.peek_session_record("remote") is not None, 8000)
            data["revision"] = revisions[-1]
            history.flush()
        data["origin"] = int((Path.home() / "writer").read_bytes()) == hub.process.pid != os.getpid()
        data["rows"] = sorted(row["session_id"] for row in history.get_history_list())
        data["project"] = memory.get_project_workspaces("测试")
        data["header"] = history.get_session_header("keep")
        data["input"] = engine.get_input_history()[0]["text"]
        data["notes"] = plugin.query("SELECT text FROM plugin_phase2_notes")
        data["messages"] = history.get_session_messages("keep")
        data["archived"] = history.get_archived_session_count()
        assert "models" in token_usage_stats.load_daily_usage()
        assert SessionStore._instance is None and HistoryManager._instance is None
        for client in clients:
            client.cleanup()
        if not restore:
            assert finish_history()
    finally:
        hub.close()
    assert hub.process.returncode == 0
    with pytest.raises((ConnectionError, PermissionError, RuntimeError, KeyError, OSError)):
        shared_history().delete_history_by_id("keep")
    with pytest.raises((ConnectionError, PermissionError, RuntimeError, KeyError, OSError)):
        session_queries().get_input_history()
    data["frontend_access"] = events
    return data


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    home = tmp_path_factory.mktemp("db-owner")
    root = Path(__file__).resolve().parents[2]
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), DRIFOX_DATA_DIR=str(home / "data"),
               QT_QPA_PLATFORM="offscreen", DRIFOX_NO_CODEBUDDY_REFRESH="1", DRIFOX_SERVO_SWEEP="0",
               PYTHONPATH=os.pathsep.join(map(str, (root, root / "drifox-zero"))))
    results = []
    for mode in ("first", "restart"):
        (home / "publish").unlink(missing_ok=True)
        proc = subprocess.run([sys.executable, __file__, mode], cwd=root, env=env, capture_output=True, timeout=60, text=True)
        assert proc.returncode == 0, proc.stderr[-3500:]
        results.append(json.loads(proc.stdout.splitlines()[-1]))
        assert (home / "data/clean_shutdown.flag").is_file()
    return home, results


def test_desktop_never_opens_session_database(runs):
    for run in runs[1]:
        assert run["origin"]
        assert run["frontend_access"] == []


def test_history_commands_survive_restart(runs):
    for run in runs[1]:
        assert run["rows"] == ["keep", "remote"]
        assert run["archived"] == 2
        assert run["messages"][0]["content"] == "最新内容"
        header = run["header"]
        assert header["user_edited_title"] and header["title"] == "用户改名"
        assert header["pinned"] and header["project"] == "新项目"


def test_auxiliary_storage_survives_restart(runs):
    home, results = runs
    for run in results:
        assert run["input"] == "历史输入"
        assert run["notes"] == [{"text": "记录"}]
        assert run["project"] == [str(home)]


def test_worker_changes_reach_desktop(runs):
    assert runs[1][0]["revision"] > 0


if __name__ == "__main__":
    if "--backend-worker" in sys.argv:
        _worker()
    else:
        print(json.dumps(_desktop("restart" in sys.argv)))
