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
            if worker and event == "sqlite3.connect":
                for filename in ("sessions.db", "browser.db"):
                    if filename in str(args[0]):
                        (home / (filename.split(".")[0] + ".pid")).write_bytes(str(os.getpid()).encode())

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
        from plugins.session_backend.capabilities.ui_core import _session_persist
        from plugins.storage_backend.utils.history_manager import shared_history

        assert _session_persist(None)(
            {
                "messages": [dict(role="user", content="后台创建")],
                "name": "后台",
                "session_id": "remote",
                "originating_project": "异步",
            }
        )
        header = shared_history().get_session_header("remote")
        assert header and header["project"] == "异步"

    dispatch.call_later(20, publish)
    main.main()


def _desktop(restore):
    events = _watch_files(False)
    from drifox_zero import configure

    configure(Path.cwd(), mode="desktop")
    from drifox_zero.process_pool import start_process
    from plugins.qt_frontend.dependencies import (
        backend_connect,
        dispatch,
        desktop_lifecycle,
        shared_history,
        token_usage_stats,
    )
    from PyQt5.QtWidgets import QApplication
    from plugins.qt_frontend.dispatch import install_dispatcher
    from plugins.qt_frontend.session_client import SessionClient
    from plugins.qt_frontend.utils.preheat import _preheat_session_store
    from plugins.session_storage.connection import engine
    from plugins.integrations.local_service.session_handler import APIHistoryManager, APISessionHandler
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
    worker = hub.process
    assert worker is not None
    data = {}
    try:
        boot = []

        def preheat():
            _preheat_session_store()
            boot.append(True)

        threading.Thread(target=preheat, daemon=True).start()
        assert dispatch.wait_for(lambda: bool(boot), 12000)
        desktop = backend_connect()
        clients = [SessionClient(scope, app, transport=desktop) for scope in ("one", "two")]
        for client in clients:
            client.initialize(workdir=str(Path.home()))
        history = clients[0].history_manager
        assert not hasattr(clients[1], "session_store")
        assert history is clients[1].history_manager
        assert engine.is_initialized and desktop_lifecycle.storage_ready()
        # Default owner policy is off; the frontend supplies no archive threshold.
        assert history.configured_auto_archive(exclude_ids={"keep"}) == []
        clients[1].cleanup_subagent_history()
        with pytest.raises(PermissionError):
            DatabaseManager().connect(str(Path.home() / "sessions.db"))
        assert not any(hasattr(engine, key) for key in ("_db", "store", "session_repo", "save", "execute_sql"))
        assert not hasattr(history, "_history_sessions")
        assert history is shared_history()
        from plugins.qt_frontend.capabilities.history_core import _project_read

        project_api = _project_read(None)
        roots = [(Path.home() / name).as_posix() for name in ("alpha", "beta", "gamma")]
        if not restore:
            for path in roots:
                Path(path).mkdir()
            assert history.bind_new_project("alpha", roots[:2]) == roots[0]
            assert history.match_project("Alpha") == "alpha"
            history.replace_additional_workspace("alpha", roots[1], roots[2])
            assert history.edit_project_settings(
                "alpha", "beta", [roots[0], roots[2]], roots[1:]
            ) == roots[1]
            default = history.ensure_project_root("default-test")
            assert Path(default).parent == Path(os.environ["DRIFOX_DATA_DIR"]) / "workspaces"
        assert history.project_workspaces("beta") == roots[1:]
        assert history.recover_project_workspace("beta", roots[0]) == roots[0]
        assert history.project_workspaces("beta") == roots[1:]
        assert history.import_project_bundle(str(Path.home() / "absent.zip"))["status"] == "empty"
        assert history.export_bound_project("absent", str(Path.home() / "empty.zip")) is None
        assert not (Path.home() / "empty.zip").exists()
        assert history.openable_project_root("beta") == roots[1]
        assert tuple(history.open_window_roots([*roots, roots[0]])) == tuple(roots)
        assert project_api["root_dirs"](["alpha", "beta"]) == {"beta": roots[1]}
        assert project_api["meta"](["beta"])["beta"]["worktrees"] == 1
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
            assert history.bind_new_project("测试", [path]) == path
            assert plugin.ensure_schema(["CREATE TABLE IF NOT EXISTS plugin_phase2_notes (text TEXT)"])[0]
            assert plugin.execute_immediate("INSERT INTO plugin_phase2_notes VALUES (?)", ("记录",))[0]
            assert not plugin.execute("SELECT title FROM sessions")[0]
            assert clients[1].add_input_history("历史输入", [])
            api = APIHistoryManager(history)
            handler = APISessionHandler(lambda: None)
            created = handler.create_session(title="空接口会话")
            assert created and created["id"]
            api_empty_id = created["id"]
            (Path.home() / "api-empty-id").write_text(api_empty_id, encoding="utf-8")
            assert history.get_session_header(api_empty_id)["title"] == "空接口会话"
            assert handler.get_session(api_empty_id)["messages"] == []
            api.save_session([dict(role="user", content="接口保存")], "接口会话", "api")
            assert history.get_session_header("api")["title"] == "接口会话"
            assert api.archive_history(api.find_index_by_session_id("api"))
            assert history.get_session_header("api") is None
            history.save_session([dict(role="user", content="待删除")], session_id="doomed", project="清理")
            assert history.remove_project("清理") == ["doomed"]
            assert history.get_session_header("doomed") is None
            for sid in ("keep", "remove", "archive", "project"):
                project = "整组" if sid == "project" else "初始"
                history.save_session(
                    [dict(role="user", content="正文" + sid)], title="原名", session_id=sid, project=project
                )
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
            # 已订阅的真实 Worker 投影可直接用于悬停；不可再次读取正文或 RPC。
            assert dispatch.wait_for(lambda: history.frontend_session_hover("keep").get("title") == "用户改名", 8000)
            from plugins.session_storage import connection as storage_connection
            from unittest.mock import patch

            with patch.object(storage_connection, "_request", side_effect=AssertionError("hover triggered RPC")):
                hover = history.frontend_session_hover("keep")
                assert hover["project"] == "新项目" and hover["title"] == "用户改名"
                assert "messages" not in hover
            # 窗口只拿到展示副本。即使改写同长度正文，绑定仍取后端保留的记录。
            prepared = history.prepare_session_open("keep")
            prepared["messages"][0]["content"] = "界面改写"
            restored = clients[0].restore_history("keep", ticket=prepared["_open_ticket"])
            assert restored.messages[0]["content"] == "最新内容"
            stale = history.prepare_session_open("keep")
            assert history.update_session_by_id("keep", [dict(role="user", content="更新内容")])
            restored = clients[1].restore_history("keep", ticket=stale["_open_ticket"])
            assert restored.messages[0]["content"] == "更新内容"
            assert history.update_session_by_id("keep", [dict(role="user", content="最新内容")])
            assert history.delete_history_by_id("remove")
            for project, sid in ((False, "archive"), (True, "project")):
                done = []
                if project:
                    assert (
                        history.archive_project_async(
                            "整组", on_done=lambda ids, ok: done.append(ids if ok else None), report_status=True
                        )
                        == 1
                    )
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
                    if history.peek_session_record("remote") is not None:
                        revisions.append(history.revision)

            listener = Listener()
            revisions = []
            history.subscribe(listener.notify)
            (Path.home() / "publish").touch()
            assert dispatch.wait_for(lambda: bool(revisions), 8000)
            data["revision"] = revisions[-1]
            history.flush()
        data["origin"] = all(
            int((Path.home() / (filename.split(".")[0] + ".pid")).read_bytes()) == worker.pid != os.getpid()
            for filename in ("sessions.db", "browser.db")
        )
        api_empty_id = (Path.home() / "api-empty-id").read_text(encoding="utf-8")
        assert history.get_session_header(api_empty_id)["title"] == "空接口会话"
        reopened_api = APISessionHandler(lambda: None)
        assert reopened_api.get_session(api_empty_id)["messages"] == []
        data["api_empty_id"] = api_empty_id
        data["rows"] = sorted(row["session_id"] for row in history.get_history_list())
        data["project"] = history.project_workspaces("测试")
        data["header"] = history.get_session_header("keep")
        composer = []
        clients[1].get_input_history_async(lambda rows, error: composer.append((rows, error)))
        assert dispatch.wait_for(lambda: bool(composer), 8000)
        assert composer[0][1] is None
        data["input"] = composer[0][0][0]["text"]
        with pytest.raises(PermissionError):
            clients[1].load_message_extras("unowned", [0])
        data["notes"] = plugin.query("SELECT text FROM plugin_phase2_notes")
        data["messages"] = history.get_session_messages("keep")
        export = history.frontend_export_record({
            "session_id": "keep", "title": "用户改名", "project": "新项目", "messages": [],
        })
        assert export["session_id"] == "keep" and export["messages"][0]["content"] == "最新内容"
        newer = history.frontend_export_record({
            "session_id": "keep", "title": "用户改名", "project": "新项目",
            "messages": [dict(role="user", content="最新内容"), dict(role="assistant", content="尚未落盘")],
        })
        assert newer["messages"][-1]["content"] == "尚未落盘"
        assert history.get_session_messages("keep") == data["messages"]
        # Template catalog is delivered asynchronously over the real Worker connection.
        template_receipts = []
        clients[0].team_template_action("list", lambda result, error: template_receipts.append((result, error)))
        assert dispatch.wait_for(lambda: bool(template_receipts), 8000)
        catalog, error = template_receipts[0]
        assert error is None and isinstance(catalog.get("rows"), list)
        if catalog["rows"]:
            # Preview must use the backend catalog and agent validation.
            template_receipts.clear()
            clients[0].team_template_action("preview", lambda result, error: template_receipts.append((result, error)),
                                            name=catalog["rows"][0]["name"])
            assert dispatch.wait_for(lambda: bool(template_receipts), 8000)
            preview, error = template_receipts[0]
            assert error is None and isinstance(preview.get("roles"), list)
        # A stale view must not write a template into another session.
        template_receipts.clear()
        clients[0].team_template_action("save", lambda result, error: template_receipts.append((result, error)),
                                        sid="stale-session", name="should-not-be-saved")
        assert dispatch.wait_for(lambda: bool(template_receipts), 8000)
        assert template_receipts[0][0] is None and template_receipts[0][1] is not None
        # Save and delete a real user template through the same asynchronous path.
        selected = clients[0].get_current_session()
        if selected is None:
            selected = clients[0].create_session(trigger_hook=False)
        clients[0].set_current_session(selected)
        clients[0].set_current_agent("build")
        template_receipts.clear()
        clients[0].team_template_action("save", lambda result, error: template_receipts.append((result, error)),
                                        sid=selected.session_id, name="qa-worker-template")
        assert dispatch.wait_for(lambda: bool(template_receipts), 8000)
        saved, error = template_receipts[0]
        assert error is None and saved.get("roles") and Path(saved["path"]).is_file(), (saved, error)
        template_receipts.clear()
        clients[0].team_template_action("delete", lambda result, error: template_receipts.append((result, error)),
                                        name="qa-worker-template")
        assert dispatch.wait_for(lambda: bool(template_receipts), 8000)
        assert template_receipts[0] == ({"deleted": True}, None) and not Path(saved["path"]).exists()
        data["archived"] = history.get_archived_session_count()
        assert "models" in token_usage_stats.load_daily_usage()
        assert SessionStore._instance is None and HistoryManager._instance is None
        for client in clients:
            client.cleanup()
        if not restore:
            assert desktop_lifecycle.flush()
    finally:
        hub.close()
    assert worker.returncode == 0
    with pytest.raises((ConnectionError, PermissionError, RuntimeError, KeyError, OSError)):
        shared_history().delete_history_by_id("keep")
    with pytest.raises((ConnectionError, PermissionError, RuntimeError, KeyError, OSError)):
        engine.get_input_history()
    with pytest.raises((ConnectionError, PermissionError, RuntimeError, KeyError, OSError)):
        browser.query_history()
    data["frontend_access"] = events
    return data


def _launch():
    """直接走生产启动作用域和 main.py，覆盖首次存储请求之前连接就关闭的情况。"""
    events = _watch_files(False)
    from drifox_zero import configure

    configure(Path.cwd(), mode="desktop")
    from PyQt5.QtWidgets import QApplication

    from plugins.backend_host.services import _desktop as launch
    from plugins.qt_frontend.dependencies import shared_history
    from plugins.qt_frontend.dispatch import install_dispatcher
    from plugins.storage_backend.utils.db_manager import DatabaseManager

    app = QApplication([])
    assert app.platformName() == "offscreen"
    install_dispatcher()
    with launch():
        pass
    with pytest.raises(PermissionError):
        DatabaseManager().connect(str(Path.home() / "sessions.db"))
    with pytest.raises((ConnectionError, PermissionError, RuntimeError, KeyError, OSError)):
        shared_history().get_history_list()
    return events


def _run_desktop(home, mode):
    root = Path(__file__).resolve().parents[2]
    env = dict(
        os.environ,
        HOME=str(home),
        USERPROFILE=str(home),
        DRIFOX_DATA_DIR=str(home / "data"),
        QT_QPA_PLATFORM="offscreen",
        DRIFOX_NO_CODEBUDDY_REFRESH="1",
        DRIFOX_SERVO_SWEEP="0",
        PYTHONPATH=os.pathsep.join(map(str, (root, root / "drifox-zero"))),
    )
    proc = subprocess.run(
        [sys.executable, __file__, mode], cwd=root, env=env, capture_output=True, timeout=60, text=True
    )
    assert proc.returncode == 0, proc.stderr[-3500:]
    return json.loads(proc.stdout.splitlines()[-1])


def test_storage_port_tracks_reloadable_operation_sets(monkeypatch):
    import ast

    from drifox_zero.loaders.live_source import _declaration
    from plugins.session_storage import connection

    # 热加载只接受静态白名单。已有端口也必须能看到新声明和撤销。
    tree = ast.parse(Path(connection.__file__).read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name in {"_ENGINE", "_HISTORY_READS", "_HISTORY_COMMANDS", "_WORKDIRS", "_PLUGIN"}:
                assert _declaration(connection, node.value, name) == getattr(connection, name)
    port = connection.engine
    assert callable(port.schedule_subagent_cleanup)
    monkeypatch.setattr(connection, "_ENGINE", frozenset({"probe"}))
    assert callable(port.probe)
    with pytest.raises(AttributeError):
        port.schedule_subagent_cleanup


def test_early_shutdown_never_transfers_database_ownership(tmp_path):
    assert _run_desktop(tmp_path, "launch") == []


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    home = tmp_path_factory.mktemp("db-owner")
    results = []
    for mode in ("first", "restart"):
        (home / "publish").unlink(missing_ok=True)
        results.append(_run_desktop(home, mode))
        assert (home / "data/clean_shutdown.flag").is_file()
    return home, results


def test_desktop_never_opens_session_database(runs):
    for run in runs[1]:
        assert run["origin"]
        assert run["frontend_access"] == []


def test_history_commands_survive_restart(runs):
    for run in runs[1]:
        assert run["rows"] == sorted(["keep", "remote", run["api_empty_id"]])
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
    elif "launch" in sys.argv:
        print(json.dumps(_launch()))
    else:
        print(json.dumps(_desktop("restart" in sys.argv)))
