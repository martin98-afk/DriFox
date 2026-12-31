"""通过 Zero 实际帧协议验证桌面进程边界，不访问用户数据目录。"""

import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize("kind", ["sdk", "legacy", "dict"])
@pytest.mark.parametrize("success", [True, False])
def test_result_notice(kind, success):
    from drifox_zero.loaders._service_worker import encode
    from drifox_zero.sdk import ToolResult
    from plugins.session_backend.services.view import _event

    fields = dict(
        success=success,
        content={"body": "正文"},
        error="" if success else "失败",
        diff="+新增",
        data={"rows": [1]},
        artifacts=[{"name": "附件"}],
        todos=[],
        image_data={"mime": "image/png", "data": "YWJj"},
    )
    value = dict(fields)
    if kind == "legacy":
        value = SimpleNamespace(**fields, controller=object())
    elif kind == "sdk":
        value = ToolResult(**fields)
    else:
        value["controller"] = object()
    for name in ("tool_result_received", "background_tool_result"):
        received = []
        _event(lambda values, *_: received.append(values), name, "id", "tool", {}, value)
        result = received[0][3]
        assert all(result[key] == expected for key, expected in fields.items())
        assert "controller" not in result
        assert encode(result)


def test_desktop_two_windows_one_process(tmp_path):
    root = Path(__file__).resolve().parents[2]
    script = """
import os
from pathlib import Path
from drifox_zero import configure
configure(Path.cwd(), mode="desktop")
from plugins.qt_frontend.dependencies import backend_connect

from drifox_zero.process_pool import start_process
from plugins.qt_frontend.dependencies import dispatch
hub = start_process(entry="main.py",flag="--backend-worker",post=dispatch.post)
desktop = backend_connect()
assert desktop is backend_connect()
assert hub.process.pid != os.getpid()
try:
    keys = [desktop.command("", "attach", scope_id=scope) for scope in ("A", "B")]
    for key in keys:
        desktop.command(key, "initialize", workdir=str(Path.home()))
        session = desktop.command(key, "create_session", trigger_hook=False)
        desktop.command(key, "select", session.session_id, session)
        session.name = "编辑的标题"
        desktop.command(key, "set_project", "测试")
        before = hub.channel.metrics()["calls"]
        for _ in range(200):
            assert desktop.state(key, "get_current_session") is session
        assert hub.channel.metrics()["calls"] == before
        assert session.name == "编辑的标题"
        assert list(desktop.state(key, "session_ids")) == [item.session_id for item in desktop.state(key, "sessions")]
    from importlib import import_module
    from types import SimpleNamespace
    snapshots = import_module("plugins.system-file-changes.ui.snapshots")
    Changes = snapshots.Changes
    desktop.command(keys[1], "prepare_tools")
    desktop.command(keys[1], "set_session_context", session.session_id)
    changes = Changes(SimpleNamespace(_window_id="B"))
    assert desktop.state(keys[1], "recorder_ready")
    assert changes.available()
    assert changes.directory(session.session_id) == str(Path.home())
    import sqlite3
    target, backup = Path.home() / "note", Path.home() / "before.bak"
    backup.write_bytes(b"old\\n")
    backup.with_suffix(".after.bak").write_bytes(b"new\\nline\\n")
    with sqlite3.connect(Path(os.environ["DRIFOX_DATA_DIR"]) / "sessions.db") as db:
        db.execute(
            "INSERT INTO file_operations(session_id,call_id,tool_name,file_path,backup_path) VALUES (?,?,?,?,?)",
            (session.session_id, "edited", "edit", str(target), str(backup)),
        )
    assert changes.for_calls(session.session_id, ["missing"]) == []
    operations = changes.for_calls(session.session_id, ["edited"])
    assert [op["call_id"] for op in operations] == ["edited"]
    rows = snapshots.compute_file_changes(operations)
    assert [(r["path"], r["additions"], r["deletions"]) for r in rows] == [(str(target), 2, 1)]
    assert changes.rollback([]).success_count == 0
    assert not Changes(SimpleNamespace(_window_id="unknown")).available()
    first, second = keys
    assert desktop.state(first, "selected") != desktop.state(second, "selected")
    desktop.command(first, "detach")
    assert desktop.state(second, "selected") == session.session_id
    desktop.command(second, "detach")
finally:
    hub.close()
assert hub.process.returncode == 0
"""
    run = subprocess.run(
        [sys.executable, "-c", script],
        cwd=root,
        env={
            **os.environ,
            "HOME": str(tmp_path),
            "DRIFOX_DATA_DIR": str(tmp_path / "data"),
            "QT_QPA_PLATFORM": "offscreen",
            "DRIFOX_NO_CODEBUDDY_REFRESH": "1",
        },
        capture_output=True,
        timeout=60,
        text=True,
    )
    assert run.returncode == 0, run.stderr[-2500:]


def test_view_merges_incremental_messages_and_recovers_version_gap(monkeypatch):
    from plugins.session_service import connection
    from plugins.session_backend.core.conversation.chat_session import ChatSession

    monkeypatch.setattr(connection, "chat_session", SimpleNamespace(ChatSession=ChatSession))
    views = connection.SessionViews()
    record = ChatSession(name="原始标题").to_dict(consolidated=False)
    sid = record["session_id"]
    recovered = dict(record, messages=[dict(role="assistant", content="完整结果")])
    snapshots = []

    def snapshot():
        snapshots.append(True)
        return dict(version=5, sid=sid, record=recovered)

    views.views["a"] = {}
    views.clients["a"] = dict(snapshot=snapshot)
    views._refresh("a", dict(version=1, sid=sid, record=record))
    session = views.state("a", "get_current_session")
    session.name = "本地编辑"
    views._refresh(
        "a", dict(version=2, sid=sid, changes={"name": "后台更新"}, tail=(0, [dict(role="user", content="问题")]))
    )
    views._refresh("a", dict(version=1, sid=sid, record=record))
    assert session.name == "本地编辑" and len(session.messages) == 1
    assert views._accept("a", "sessions", [], {}, ([record], {}, None)) == [session]
    assert session.messages[0]["content"] == "问题" and not snapshots
    views._refresh("a", dict(version=4, sid=sid, changes={}))
    assert snapshots == [True]
    assert session is views.state("a", "get_current_session")
    assert session.name == "本地编辑" and session.messages[0]["content"] == "完整结果"


def test_foreground_runner_updates_authority_before_callbacks():
    from plugins.session_backend.core.conversation.backend import ChatBackend
    from plugins.session_backend.core.conversation.chat_session import ChatSession

    session = ChatSession(name="前台来信")
    session.messages = [{"role": "user", "content": "来信"}]
    runner = SimpleNamespace(session=session)
    backend = SimpleNamespace(
        _ui_session_id="a",
        _ui_callbacks_wrapped={"messages_updated": None},
        _session_runners={"a": runner},
        _stamp_runner_elapsed=lambda _, values: values,
    )
    reply = {"role": "assistant", "content": "收到"}
    ChatBackend._handle_runner_event(backend, "a", "messages_updated", ([*session.messages, reply],))
    assert [m["content"] for m in session.messages] == ["来信", "收到"]

def test_session_ids_does_not_restore_released_history():
    from plugins.session_backend.core.conversation.chat_session import ChatSession
    from plugins.session_backend.services.clients import Client

    stored = ChatSession(name="离开会话", messages=[{"role": "user", "content": "历史"}])
    active = ChatSession(name="当前会话")
    loads = []
    stored._messages_loader = lambda sid: loads.append(sid) or [{"role": "user", "content": "历史"}]
    assert stored.release_messages() == 1
    mgr = SimpleNamespace(get_all_sessions=lambda: [stored, active])
    client = SimpleNamespace(backend=SimpleNamespace(session_manager=mgr))
    assert Client.state(client, "session_ids") == (stored.session_id, active.session_id)
    assert stored.messages_released and loads == []


def test_frontend_member_query_only_requests_ids():
    from plugins.qt_frontend.session_client import SessionList, session_ids

    class TestClient:
        def _read(self, name):
            assert name == "session_ids"
            return ["a", "b"]

    client = TestClient()
    assert session_ids(SessionList(client)) == ("a", "b")
    legacy = SimpleNamespace(get_all_sessions=lambda: [SimpleNamespace(session_id="old")])
    assert session_ids(legacy) == ("old",)

    class OldWorker:
        def _read(self, name):
            if name == "session_ids":
                raise ValueError("未知会话状态")
            assert name == "sessions"
            return [SimpleNamespace(session_id="old-worker")]

    old_worker = OldWorker()
    assert session_ids(SessionList(old_worker)) == ("old-worker",)

    class BrokenWorker:
        def _read(self, name):
            assert name == "session_ids"
            raise ValueError("实际服务错误")

    broken_worker = BrokenWorker()
    with pytest.raises(ValueError, match="实际服务错误"):
        session_ids(SessionList(broken_worker))


def test_delta_reuses_unchanged_prefix_and_preserves_authoritative_conflicts(monkeypatch):
    from plugins.session_service import connection
    from plugins.session_backend.core.conversation.chat_session import ChatSession

    monkeypatch.setattr(connection, "chat_session", SimpleNamespace(ChatSession=ChatSession))
    views = connection.SessionViews()
    original = ChatSession(name="长历史", messages=[
        {"role": "user", "content": "原始正文", "params": {"nested": ["原始"]}},
        {"role": "assistant", "content": "原始回复"},
    ]).to_dict(consolidated=False)
    sid = original["session_id"]
    views.views["a"] = {}
    views.clients["a"] = {}
    views._refresh("a", dict(version=1, sid=sid, record=original))
    session = views.state("a", "get_current_session")
    before, version = session.messages, session._messages_version
    prefix = before[0]
    tail = [{"role": "assistant", "content": "新回复", "data": {"items": [1, 2]}}]
    views._refresh("a", dict(version=2, sid=sid, changes={}, tail=(2, tail)))
    assert session.messages is not before and len(before) == 2
    assert session.messages[0] is prefix and session._messages_version == version + 1
    base = views.views["a"][sid][1]["messages"]
    assert session.messages == base and session.messages[-1] is not base[-1]
    tail[0]["data"]["items"].append(3)
    assert session.messages[-1]["data"]["items"] == [1, 2]
    # 本地原地修改也必须被后端的权威尾部投影纠正，不能污染基线。
    prefix["params"]["nested"].append("本地修改")
    assert base[0]["params"]["nested"] == ["原始"]
    views._refresh("a", dict(version=3, sid=sid, changes={}, tail=(2, [])))
    assert session.messages == base and len(session.messages) == 2
    assert session.messages[0]["params"]["nested"] == ["原始"]
    # 空变更不重建列表；重复的版本不再应用。
    before, version = session.messages, session._messages_version
    views._refresh("a", dict(version=4, sid=sid, changes={}, tail=(2, [])))
    views._refresh("a", dict(version=3, sid=sid, changes={}, tail=(0, [])))
    assert session.messages is before and session._messages_version == version
    assert len(session.messages) == 2


def test_projection_replays_bounded_contiguous_deltas_and_preserves_old_clients(monkeypatch):
    from plugins.session_backend.services.view import Projection
    from plugins.session_backend.core.conversation.chat_session import ChatSession
    from plugins.session_service import connection

    monkeypatch.setattr(connection, "chat_session", SimpleNamespace(ChatSession=ChatSession))
    authority = ChatSession(name="旧标题", messages=[{"role": "user", "content": "历史"}])
    client = SimpleNamespace(state=lambda name, *args, **kwargs: authority if name == "get_current_session" else None)
    projection = Projection(client)
    views = connection.SessionViews()
    views.clients["a"] = {}
    views.views["a"] = {}
    views._refresh("a", projection.reply(0, replay=True))
    mirror = views.state("a", "get_current_session")
    mirror.name = "本地编辑"

    authority.name = "服务端标题"
    authority.messages.append({"role": "assistant", "content": "第一段", "data": {"v": [1]}})
    first = projection.update()
    authority.messages[-1]["data"]["v"].append(2)
    authority.messages.append({"role": "user", "content": "下一段"})
    second = projection.update()
    authority.messages.append({"role": "assistant", "content": "收尾"})
    reply = projection.reply(1, replay=True)
    assert [p["version"] for p in reply["replay"]] == [2, 3, 4]
    assert reply["replay"][0]["tail"][1][0]["data"]["v"] == [1]
    views._refresh("a", reply)
    assert mirror.name == "本地编辑"
    assert mirror.messages == authority.messages
    # 真实通知迟到，只能被丢弃，不能将新版本倒回旧值。
    views._refresh("a", first)
    views._refresh("a", second)
    assert views.versions["a"] == 4 and mirror.messages == authority.messages
    reply["replay"][0]["tail"][1][0]["data"]["v"].append(9)
    assert projection.reply(1, replay=True)["replay"][0]["tail"][1][0]["data"]["v"] == [1]

    # 旧前端仍获得全量快照；大回执、日志超界或换会话也完整回填。
    assert "record" in projection.reply(1)
    version = projection.version
    for i in range(10):
        authority.messages.append({"role": "assistant", "content": str(i)})
        projection.update()
    assert len(projection.recent) == 8
    assert "record" in projection.reply(version, replay=True)
    version = projection.version
    authority.messages.append({"role": "assistant", "content": "大" * 30000})
    projection.update()
    assert not projection.recent and "record" in projection.reply(version, replay=True)


def test_context_usage_id_read_preserves_authority_and_fallback(monkeypatch):
    from plugins.session_service import connection
    from plugins.session_backend.services import clients
    from plugins.session_backend.core.conversation.chat_session import ChatSession

    monkeypatch.setattr(connection, "chat_session", SimpleNamespace(ChatSession=ChatSession))
    authority = ChatSession(name="旧标题", messages=[{"role": "user", "content": "历史"}])
    sid = authority.session_id
    results = []
    monkeypatch.setitem(clients._READS, "get_context_usage_snapshot",
                        lambda backend, session, *args, **kwargs: results.append(session) or {"used_tokens": 23})
    backend = SimpleNamespace(_session_by_id=lambda target: authority if target == sid else None)
    client = SimpleNamespace(backend=backend)
    assert clients.Client.state(client, "context_usage_by_id", sid, {}) == (True, {"used_tokens": 23})
    assert results == [authority]
    assert clients.Client.state(client, "context_usage_by_id", "missing", {}) == (False, None)

    views = connection.SessionViews()
    calls = []
    available = True

    def request(name, args, kwargs, positions, *rest):
        calls.append((name, args, positions))
        if name == "context_usage_by_id":
            return (available, {"used_tokens": 23}), {}, None
        return {"used_tokens": 99}, {}, None

    views.clients["a"] = {"request": request, "context_usage_by_id": True}
    views.views["a"] = {}
    views._refresh("a", dict(version=1, sid=sid, record=authority.to_dict(consolidated=False)))
    mirror = views.state("a", "get_current_session")
    assert views.state("a", "get_context_usage_snapshot", mirror, {}) == {"used_tokens": 23}
    assert calls == [("context_usage_by_id", [sid, {}], [])]
    available = False
    assert views.state("a", "get_context_usage_snapshot", mirror, {}) == {"used_tokens": 99}
    assert calls[-1][0] == "get_context_usage_snapshot" and calls[-1][2] == [0]
    views.clients["a"].pop("context_usage_by_id")
    before = len(calls)
    assert views.state("a", "get_context_usage_snapshot", mirror, {}) == {"used_tokens": 99}
    assert len(calls) == before + 1 and calls[-1][2] == [0]
