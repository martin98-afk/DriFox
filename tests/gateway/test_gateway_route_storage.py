"""IM 路由落盘、旧索引升级、跨线程和失败回滚。"""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from im_services.core.session_manager import GatewaySessionManager, RouteStorageError
from plugins.integrations.gateway.base import MessageEvent
from tools.eol_guard import write_text_keep_eol as write


def event(user="me", chat="dm1", kind="dm", name=""):
    return MessageEvent(platform="test", user_id=user, chat_id=chat, chat_type=kind, user_name=name)


def test_migrate_once_preserves_active_owner_and_numbering(tmp_path):
    legacy = tmp_path / "sessions.json"
    dm = dict(platform="test", user_id="me", chat_id="dm1")
    meta = {"chat_session_id": "first", "sessions": {"first": "A", "second": "B"}}
    records = {
        "shadowed": dict(dm, metadata={"chat_session_id": "foreign"}),
        "owner": dict(dm, message_count=6, metadata={**meta, "secret": "do-not-copy"}),
        "room": dict(dm, chat_type="group"),
    }
    write(legacy, json.dumps(records))
    with closing(GatewaySessionManager(tmp_path)) as manager:
        assert manager.session_count == 2
        route = manager.get_or_create_session(event())
        assert route.session_id == "owner"
        assert route.message_count == 7
        assert route.metadata == meta
        assert manager.get_or_create_session(event("other", "dm1", "group")).session_id == "room"
        manager.bind(route, "first", "A2")
        manager.bind(route, "third", "C")
    assert json.loads(legacy.read_text()) == records
    assert b"do-not-copy" not in (tmp_path / "routes.sqlite3").read_bytes()
    with closing(GatewaySessionManager(tmp_path)) as manager:
        meta = manager.get_session("owner").metadata
        assert list(meta["sessions"].items()) == [("first", "A2"), ("second", "B"), ("third", "C")]
        assert meta["chat_session_id"] == "third"
        assert manager.delete_session("owner")
        assert manager.delete_session("room")
    with closing(GatewaySessionManager(tmp_path)) as manager:
        assert manager.session_count == 0
    with closing(sqlite3.connect(tmp_path / "routes.sqlite3")) as db:
        assert not db.execute("SELECT * FROM bindings").fetchall()


def test_failed_import_is_retryable(tmp_path):
    legacy = tmp_path / "sessions.json"
    write(legacy, '{"invalid":')
    with pytest.raises(json.JSONDecodeError):
        GatewaySessionManager(tmp_path)
    assert legacy.read_text() == '{"invalid":'
    write(legacy, json.dumps({"existing": dict(platform="test", user_id="me", chat_id="dm1")}))
    with closing(GatewaySessionManager(tmp_path)) as manager:
        assert manager.get_or_create_session(event()).session_id == "existing"


def test_repeated_delivery_updates_survive_without_another_bind(tmp_path):
    with closing(GatewaySessionManager(tmp_path)) as manager:
        dm = manager.get_or_create_session(event("group:42"))
        group = manager.get_or_create_session(event("other", "42", "group"))
        assert group.session_id != dm.session_id
        manager.bind(dm, "host", "project")
        with ThreadPoolExecutor(max_workers=4) as executor:
            updates = list(executor.map(manager.get_or_create_session, [event("group:42", "dm2", name="新名字")] * 20))
        assert all(updated is dm for updated in updates)
    with closing(GatewaySessionManager(tmp_path)) as manager:
        restored = manager.list_sessions()[0]
        assert restored.session_id == dm.session_id
        assert restored.metadata["chat_session_id"] == "host"
        assert restored.last_active == dm.last_active
        assert (restored.message_count, restored.chat_id, restored.user_name) == (21, "dm2", "新名字")


def test_storage_failure_leaves_memory_and_disk_unchanged(tmp_path):
    with closing(GatewaySessionManager(tmp_path)) as manager:
        route = manager.get_or_create_session(event())
        manager.bind(route, "good", "A")
        # 第二句 UPDATE 失败时，第一句新增的历史绑定也必须撤销。
        with closing(sqlite3.connect(tmp_path / "routes.sqlite3")) as db:
            for operation in ("UPDATE", "DELETE", "INSERT"):
                db.execute(
                    f"""CREATE TRIGGER reject_{operation} BEFORE {operation} ON routes
                        BEGIN SELECT RAISE(ABORT, 'disk full'); END"""
                )
        with pytest.raises(RouteStorageError):
            manager.bind(route, "failed", "B")
        with pytest.raises(RouteStorageError):
            manager.get_or_create_session(event(chat="new"))
        with pytest.raises(RouteStorageError):
            manager.get_or_create_session(event("you"))
        with pytest.raises(RouteStorageError):
            manager.delete_session(route.session_id)
        assert manager.list_sessions() == [route]
        assert (route.chat_id, route.message_count) == ("dm1", 1)
        assert route.metadata == {"chat_session_id": "good", "sessions": {"good": "A"}}
    with closing(GatewaySessionManager(tmp_path)) as manager:
        assert manager.list_sessions() == [route]


def test_empty_peer_is_never_shared(tmp_path):
    with closing(GatewaySessionManager(tmp_path)) as manager:
        for missing in (event(user=""), event(chat="", kind="group")):
            with pytest.raises(ValueError):
                manager.get_or_create_session(missing)
        assert manager.session_count == 0
