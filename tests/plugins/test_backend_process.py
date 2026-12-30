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
