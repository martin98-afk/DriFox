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
    from plugins.session_storage.connection import engine
    target, backup = Path.home() / "note", Path.home() / "before.bak"
    backup.write_bytes(b"old\\n")
    backup.with_suffix(".after.bak").write_bytes(b"new\\nline\\n")
    assert engine.record_file_operation(session.session_id, "edited", "edit", str(target), str(backup))
    assert changes.for_calls(session.session_id, ["missing"]) == []
    operations = changes.for_calls(session.session_id, ["edited"])
    assert [op["call_id"] for op in operations] == ["edited"]
    rows = snapshots.compute_file_changes(operations)
    assert [(r["path"], r["additions"], r["deletions"]) for r in rows] == [(str(target), 2, 1)]
    assert changes.rollback([]).success_count == 0
    assert not Changes(SimpleNamespace(_window_id="unknown")).available()
    first, second = keys
    assert desktop.state(first, "selected") != desktop.state(second, "selected")
    # 真正跨进程往返。空草稿只改模型不新建历史，首次保存保留手改标题及后端正文。
    draft = desktop.state(first, "get_current_session")
    sid = draft.session_id
    assert desktop.command(first, "edit_session", sid, "rename", title="手动草稿", manual=True)
    assert desktop.command(first, "set_session_model", sid, "demo", "model-a", "test")
    assert tuple(desktop.command(first, "persist_session", sid, mode="metadata")) == (sid, False)
    desktop.command(first, "edit_session", sid, "replace_messages", messages=[dict(role="user", content="提问")])
    assert draft.messages[0]["content"] == "提问"
    draft.messages[0]["content"] = "界面临时内容"
    assert tuple(desktop.command(first, "persist_session", sid)) == (sid, True)
    # None 请求同步回执，与 Qt 异步回调共用 Worker 命令。
    assert not desktop.command(first, "commit_generated_title", None, sid, "自动覆盖")
    owned = session.session_id
    desktop.command(second, "edit_session", owned, "replace_messages", messages=[dict(role="user", content="第二窗")])
    assert tuple(desktop.command(second, "persist_session", owned)) == (owned, True)
    assert not desktop.command(first, "commit_generated_title", None, owned, "跨窗")
    assert desktop.command(second, "commit_generated_title", None, owned, "第二窗标题")
    assert session.topic_summary == "第二窗标题"
    assert not desktop.command(first, "edit_session", sid, "rename", title="迟到自动标题")
    desktop.command(first, "create_session", trigger_hook=False)
    restored = desktop.command(first, "restore_history", sid)
    assert restored is draft and restored.topic_summary == "手动草稿" and restored.user_edited_title
    assert restored.messages[0]["content"] == "提问" and restored.metadata["model"]["model_name"] == "model-a"
    assert desktop.state(second, "get_current_session") is session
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
    assert session.message_count == views.views["a"][sid][1]["message_count"] == 1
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


@pytest.mark.parametrize("legacy", [False, True])
def test_switch_session_checks_the_requested_id_and_preserves_legacy_commands(monkeypatch, legacy):
    from unittest.mock import Mock

    from plugins.session_service.connection import SessionViews

    views = SessionViews()
    views.clients["client"] = {} if legacy else {"checked_session_switch": True}
    requests = Mock(return_value=True)
    monkeypatch.setattr(views, "_request", requests)
    selection = Mock(return_value=[SimpleNamespace(session_id="target")])
    monkeypatch.setattr(views, "state", selection)
    assert views.command("client", "switch_session", 0, expected_session_id="target")
    expected = {} if legacy else {"expected_session_id": "target"}
    requests.assert_called_once_with("command", "client", "switch_session", (0,), expected)
    if legacy:
        selection.assert_called_once_with("client", "sessions")
        assert views.command("client", "switch_session", 0, expected_session_id="stale") is False
        assert views.command("client", "switch_session", index=1, expected_session_id="target") is False
        selection.return_value = None
        assert views.command("client", "switch_session", 0, expected_session_id="target") is False
        requests.assert_called_once()
    else:
        selection.assert_not_called()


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
    assert session.message_count == views.views["a"][sid][1]["message_count"] == 3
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
    assert session.message_count == views.views["a"][sid][1]["message_count"] == 2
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
    authority.record_prompt_usage(1234, True)
    monkeypatch.setitem(clients._READS, "get_context_usage_snapshot", lambda *args, **kwargs: kwargs)
    assert clients.Client.state(client, "context_usage_by_id", sid, {}, api_prompt_tokens=23, from_api=False) == (
        True, dict(api_prompt_tokens=1234, api_message_count=1, from_api=True)
    )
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


@pytest.mark.parametrize("return_to_first", [False, True])
def test_delayed_turn_cannot_reach_another_selection(monkeypatch, return_to_first):
    from plugins.session_backend.core.conversation.chat_session import ChatSession
    from plugins.session_backend.services import view
    from plugins.session_service import connection

    first, second = ChatSession("甲"), ChatSession("乙")
    current = first
    handlers, pending, received = {}, [], []

    def state(name, *args, **kwargs):
        if name == "get_current_session":
            return current
        if name == "selected":
            return current.session_id

    client = SimpleNamespace(state=state, subscribe=lambda name, callbacks: handlers.update(callbacks))
    monkeypatch.setattr(view.clients, "by_scope", lambda scope: client)
    monkeypatch.setattr(view.clients, "command", lambda *args, **kwargs: "token")
    monkeypatch.setattr(connection, "chat_session", SimpleNamespace(ChatSession=ChatSession))
    monkeypatch.setattr(connection, "notification", lambda f: lambda *args: pending.append((f, args)))
    monkeypatch.setattr(
        view, "dispatch", SimpleNamespace(call_later=lambda *args: SimpleNamespace(cancel=lambda: None))
    )
    views = connection.SessionViews()
    views.views["t"] = {}
    wire = view.open_client("window", None, lambda delta: views._refresh("t", delta))
    views.clients["t"] = wire
    views._refresh("t", wire["snapshot"]())
    views.subscribe("t", "turn", {k: received.append for k in ("content_received", "stream_finished", "error")})
    views.subscribe(
        "t", "notices", {"stream_chunk": received.append, "session_event": lambda sid, *_: received.append(sid)}
    )
    handlers["content_received"]("旧正文")
    handlers["stream_chunk"]("旧跟踪")
    handlers["stream_finished"]("旧终态")
    handlers["error"]("旧错误")
    handlers["session_event"](first.session_id, "stream_finished", {})
    # 模拟同步切换回执越过了已排队的通知，切回甲时会从快照重建，无需再播放旧片段。
    current = second
    views._refresh("t", wire["snapshot"]())
    if return_to_first:
        current = first
        views._refresh("t", wire["snapshot"]())
    handlers["content_received"]("新正文")
    handlers["stream_finished"]("新终态")
    for callback, args in pending:
        callback(*args)
    assert received == [first.session_id, "新正文", "新终态"]
    wire["close"]()


def test_switched_views_release_history_without_losing_live_identity(monkeypatch):
    import gc
    from weakref import ref

    from plugins.session_backend.core.conversation.chat_session import ChatSession
    from plugins.session_service import connection

    monkeypatch.setattr(connection, "chat_session", SimpleNamespace(ChatSession=ChatSession))
    views = connection.SessionViews()
    views.clients["a"] = {}
    views.views["a"] = {}

    def select(index, session):
        record = session.to_dict(consolidated=False)
        views._refresh("a", dict(version=index, sid=session.session_id, record=record))
        return views.state("a", "get_current_session")

    original = ChatSession("仍由界面持有")
    held = select(1, original)
    old = []
    for index in range(2, 42):
        current = select(index, ChatSession(f"历史 {index}", messages=[dict(role="user", content=str(index))]))
        old.append(ref(current))
    gc.collect()
    assert sum(item() is not None for item in old) == 1
    assert views.state("a", "get_current_session") is current
    original.add_user_message("切走后的更新")
    assert select(42, original) is held
    assert held.messages[-1]["content"] == "切走后的更新"
    assert held.message_count == len(held.messages) == 1
    assert views.views["a"][held.session_id][1]["messages"] == held.messages
    held.metadata["_pending_skill"] = {"name": "未发送的技能"}
    select(43, ChatSession("另一个窗口内的会话"))
    del held
    gc.collect()
    assert select(44, original).metadata["_pending_skill"]["name"] == "未发送的技能"

    # 分组草稿与置顶互斥。切走后仅窗口里保存分组，清空后才允许回收。
    draft = ChatSession("分组草稿")
    select(45, draft).sidebar_section_draft = "项目"
    select(46, original)
    gc.collect()
    restored = select(47, draft)
    assert restored.sidebar_section_draft == "项目"
    restored.sidebar_section_draft = ""
    released = ref(restored)
    del restored
    select(48, original)
    gc.collect()
    assert released() is None


def test_listing_does_not_pin_inactive_messages(monkeypatch):
    import gc
    from weakref import ref

    from plugins.session_backend.core.conversation.chat_session import ChatSession
    from plugins.session_service import connection

    monkeypatch.setattr(connection, "chat_session", SimpleNamespace(ChatSession=ChatSession))
    views = connection.SessionViews()
    views.clients["a"] = {}
    views.views["a"] = {}
    first, other = ChatSession("当前"), ChatSession("历史", messages=[dict(role="user", content="历史正文")])
    views._refresh("a", dict(version=1, sid=first.session_id, record=first.to_dict(consolidated=False)))
    rows = [s.to_dict(consolidated=False) for s in (first, other)]
    items = views._accept("a", "sessions", (), None, (rows, {}, None))
    assert items[0] is views.state("a", "get_current_session")
    assert items[1].messages == other.messages
    held = ref(items[1])
    assert views._accept("a", "sessions", (), None, (rows, {}, None))[1] is held()
    del items
    gc.collect()
    assert held() is None


@pytest.mark.parametrize("lookup", ["session_by_id", "get_current_session", "sessions"])
def test_background_read_reuses_live_view_and_releases_unheld_history(monkeypatch, lookup):
    import gc
    from weakref import ref

    from plugins.session_backend.core.conversation.chat_session import ChatSession
    from plugins.session_service import connection

    monkeypatch.setattr(connection, "chat_session", SimpleNamespace(ChatSession=ChatSession))
    copies = []

    class Payload(list):
        def __deepcopy__(self, memo):
            copies.append(True)
            return Payload(self)

    current = ChatSession("当前")
    history = ChatSession("后台", messages=[{"role": "user", "content": "问题", "params": {"ids": Payload([1])}}])
    record = history.to_dict(consolidated=False)
    sid = history.session_id

    def request(**options):
        if options["name"] == "context_usage_by_id":
            assert options["args"] == [sid, {}]
            return (True, {"used_tokens": 23}), {}, None
        if options["name"] == "get_context_usage_snapshot":
            assert options["args"][0]["session_id"] == sid
            return {"used_tokens": 99}, {}, None
        assert options["name"] == lookup
        return [record] if lookup == "sessions" else record, {}, None

    views = connection.SessionViews()
    views.clients["a"] = {"exchange": request, "context_usage_by_id": True}
    views.views["a"] = {}
    views._refresh("a", dict(version=1, sid=current.session_id, record=current.to_dict(consolidated=False)))

    def read():
        return views.state("a", lookup)[0] if lookup == "sessions" else views.state("a", lookup, sid)

    # 构造后端会话也要隔离用户参数。只统计从读取开始的额外复制。
    copies.clear()
    item = read()
    assert item.messages == history.messages
    assert len(copies) == 1  # 仅给可编辑对象独立副本，后台会话不需要增量基线。
    assert read() is item and len(copies) == 1
    # 查看后台会话的用量仍应优先传 ID，旧后端走完整记录也不能重新钉住该会话。
    assert views.state("a", "get_context_usage_snapshot", item, {}) == {"used_tokens": 23}
    views.clients["a"].pop("context_usage_by_id")
    assert views.state("a", "get_context_usage_snapshot", item, {}) == {"used_tokens": 99}
    assert len(copies) == 1
    item.messages[0]["params"]["ids"].append(2)
    assert history.messages[0]["params"]["ids"] == [1]
    assert read() is item and item.messages == history.messages
    assert views.state("a", "get_context_usage_snapshot", item, {}) == {"used_tokens": 99}
    held = ref(item)
    del item
    gc.collect()
    assert held() is None

    # 真正切换到该会话后，需要独立基线来处理增量和本地编辑冲突。
    item = read()
    views._refresh("a", dict(version=2, sid=sid, record=record))
    assert views.state("a", "get_current_session") is item
    item.messages[0]["params"]["ids"].append(2)
    views._refresh("a", dict(version=3, sid=sid, changes={}, tail=(1, [{"role": "assistant", "content": "回复"}])))
    assert item.messages[0]["params"]["ids"] == [1]
    assert item.messages[1]["content"] == "回复"


@pytest.mark.parametrize("background", [True, False])
def test_new_session_view_owns_nested_fields_and_does_not_migrate_source_in_place(monkeypatch, background):
    from copy import deepcopy

    from plugins.session_backend.core.conversation.chat_session import ChatSession
    from plugins.session_service import connection

    monkeypatch.setattr(connection, "chat_session", SimpleNamespace(ChatSession=ChatSession))
    record = {
        "session_id": "s",
        "metadata": {"nested": ["原始"]},
        "messages": [
            {"role": "user", "content": "📨 来自 team 的任务邮件"},
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "图"}}]},
            {
                "role": "assistant",
                "content": "调用",
                "token_usage": {"cache": {"hit": 5}},
                "tool_calls": [{"id": "a", "function": {"name": "read"}, "thought_signature": {"parts": [1]}}],
            },
            {"role": "tool", "tool_call_id": "a", "content": "完成", "arguments": {"paths": ["文件"]}},
        ],
    }
    original = deepcopy(record)
    views = connection.SessionViews()
    views.views["c"] = {}
    views.clients["c"] = {}
    session = views._mirror("c", record, history=background)
    assert session is not None
    assert session.messages[0]["_hook_event"] == "TeamMail"
    session.metadata["nested"].clear()
    session.messages[1]["content"][0]["image_url"]["url"] = "编辑"
    session.messages[2]["token_usage"]["cache"]["hit"] = 0
    session.messages[2]["tool_calls"][0]["thought_signature"]["parts"].clear()
    session.messages[3]["arguments"]["paths"].append("新增")
    assert record == original
    base = views.views["c"]["s"][1]
    assert base["metadata"] == original["metadata"]
    if background:
        assert base["messages"] == []
    else:
        assert base["messages"][3]["arguments"]["paths"] == ["文件"]


def test_display_projection_tracks_version_selection_and_scoped_settlement(monkeypatch):
    from plugins.session_backend.core.conversation.chat_session import ChatSession
    from plugins.session_backend.services.view import Projection
    from plugins.session_service import connection

    monkeypatch.setattr(connection, "chat_session", SimpleNamespace(ChatSession=ChatSession))
    selected = ChatSession(name="一")
    sid = selected.session_id
    seq = 1

    def state(name, *args, **kwargs):
        return selected if name == "get_current_session" else None

    def display(active):
        return dict(selected=active, run=dict(seq=seq, running=seq == 1), owns=True)

    def unexpected(*args, **kwargs):
        pytest.fail("前台展示状态不应等待执行进程")

    projection = Projection(SimpleNamespace(state=state, display_state=display))
    callbacks = {}

    def subscribe(name, handlers, **options):
        assert name == "turn" and options == {"scoped": True, "settlement": True}
        callbacks.update(handlers)
        return callbacks.clear

    views = connection.SessionViews()
    views.clients["a"] = dict(subscribe=subscribe, scoped_settlement=True, scoped_events=True)
    views.views["a"] = {}
    monkeypatch.setattr(views, "_request", unexpected)
    first = projection.reply(0, replay=True)
    views._refresh("a", first)
    assert views.state("a", "selected") == sid
    assert views.state("a", "display", "other") == {}
    seq = 2
    delta = projection.update()
    assert delta["changes"] == {} and "tail" not in delta
    views._refresh("a", delta)
    views._refresh("a", first)
    views.state("a", "display", sid)["run"]["seq"] = 100
    assert views.state("a", "display", sid)["run"] == {"seq": 2, "running": False}
    seen = []
    close = views.subscribe("a", "turn", {"stream_finished": lambda: seen.append(views.state("a", "display", sid))})
    event = sid, delta["version"], {"team_mail": False, "recovered": True}
    callbacks["stream_finished"]([], {}, [], event)
    assert seen[0]["team_mail"] is False and seen[0]["recovered"] is True
    assert "team_mail" not in views.state("a", "display", sid)
    selected = ChatSession(name="二")
    views._refresh("a", projection.update())
    assert views.state("a", "display", sid) == {}
    assert views.state("a", "selected") == selected.session_id
    callbacks["stream_finished"]([], {}, [], event)
    assert len(seen) == 1
    close()


def test_generated_title_commit_protects_manual_edits_and_storage_refusal():
    from unittest.mock import Mock

    from plugins.session_backend.core.conversation.chat_session import ChatSession
    from plugins.session_backend.services.clients import Client

    session = ChatSession(name="对话")
    history = Mock()
    backend = SimpleNamespace(_session_by_id=lambda sid: session, owns_session=lambda sid: True, history_manager=history)
    client = SimpleNamespace(backend=backend)

    def apply():
        return Client.command(client, "commit_generated_title", session.session_id, "复核")

    history.rename_session.return_value = False
    assert not apply() and session.topic_summary != "复核"
    history.rename_session.return_value = True
    assert apply() and session.topic_summary == "复核"
    session.set_user_edited_title(True)
    session.set_topic_summary("手工")
    assert not apply() and session.topic_summary == "手工"
    assert history.rename_session.call_count == 2
