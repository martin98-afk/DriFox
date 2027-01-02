"""可替换前端的边界与离线协议约束。"""

import ast
import json
import shutil
import subprocess
import sys
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.eol_guard import write_text_keep_eol as write

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("mode, expected", [("phone", "mobile"), ("desktop", "shell"), ("server", None), ("both", "conflict")])
def test_frontend_is_selected_only_by_roles_and_mode(tmp_path, mode, expected):
    """全新的分发目录，无第三方包，也不提供 DriFox 内置插件。"""
    def plugin(name, spec, source):
        base = tmp_path / "plugins" / name
        (base / ".drifox-plugin").mkdir(parents=True)
        (base / "services").mkdir()
        write(base / ".drifox-plugin/plugin.json", json.dumps({
            "name": name, "capabilities": [], "system_services": spec,
        }))
        write(base / "services/__init__.py", source)
        return base

    reader = plugin("reader", {"uses": ["view.title"], "entries": {"start": "main"}}, """
def register_system(services):
    def main():
        from ..bindings import title
        return title() if title else None
    services.provide("main", main)
""")
    write(reader / "bindings.py", 'from drifox_zero.application import optional\ntitle = optional("view.title")\n')
    for provider, target in [("mobile", "phone"), ("shell", "desktop")]:
        plugin(provider, {"implements": {"view.title": "title"}, "modes": [target, "both"]},
               f'def register_system(services):\n    services.provide("title", lambda: "{provider}")\n')
    code = """
import sys
sys.path[:0] = sys.argv[1:3]
from drifox_zero import configure
configure(sys.argv[1], mode=sys.argv[3])
from drifox_zero.application import launch
try:
    result = launch("start")
except RuntimeError as exc:
    if "view.title" not in str(exc):
        raise
    result = "conflict"
print(result)
"""
    check = subprocess.run([sys.executable, "-I", "-S", "-c", code, tmp_path, ROOT / "drifox-zero", mode],
                           cwd=tmp_path, check=True, stdout=subprocess.PIPE, text=True, timeout=15)
    assert check.stdout.strip() == str(expected)


def test_backend_has_no_qt_imports_or_named_frontend_services():
    forbidden = ("PyQt", "PySide", "qtpy", "qframelesswindow", "qfluentwidgets", "plugins.qt_frontend")
    assert not (ROOT / "app").is_dir()
    violations = []
    directories = (
        "cli", "foundation", "extension_host", "integrations", "system-im/services", "frontend-gateway/services",
        "session_service", "session_backend", "session_storage", "storage_backend", "session_events", "event_service",
        "interaction_service", "permission_service", "approval_backend", "tool_service", "tool_backend",
        "runtime_service", "runtime_bridge", "fox-runtime", "model_service", "model_backend",
        "context_service", "context_pipeline", "hook_service", "hook_dispatch",
    )
    roots = [ROOT / "drifox-zero/drifox_zero", ROOT / "fox-runtime/src/fox_runtime"]
    for folder in directories:
        plugin = ROOT / "plugins" / folder
        manifest = (plugin.parent if plugin.name == "services" else plugin) / ".drifox-plugin/plugin.json"
        assert "service.qt_frontend:" not in manifest.read_text(encoding="utf-8")
        roots.append(plugin)
    for plugin in roots:
        assert plugin.is_dir()
        for path in plugin.rglob("*.py"):
            if "deps" in path.parts:
                continue
            tree = ast.parse(path.read_bytes(), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [name.name for name in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [f"{node.module}.{item.name}" for item in node.names]
                else:
                    continue
                if any(name.startswith(forbidden) for name in names):
                    violations.append((str(path.relative_to(ROOT)), node.lineno))
    assert violations == []


def test_qt_frontend_runtime_links_cannot_grow_implicitly():
    """Legacy link ledger is a ratchet, not a declaration of final clean architecture.

    New public frontend-domain contracts require an explicit, reviewed ledger change.
    Remove retired entries with their callers so the boundary only narrows over time.
    """
    path = ROOT / "plugins/qt_frontend/dependencies.py"
    tree = ast.parse(path.read_bytes(), filename=str(path))
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
             and isinstance(node.func, ast.Name) and node.func.id == "link"]
    assert all(len(node.args) == 1 and isinstance(node.args[0], ast.Constant)
               and isinstance(node.args[0].value, str) for node in calls)
    actual = {node.args[0].value for node in calls}
    expected = set((ROOT / "tests/fixtures/qt_frontend_runtime_links.txt").read_text().splitlines())
    assert actual == expected, {"new": sorted(actual - expected), "retired": sorted(expected - actual)}
    assert "service.model_service:selector_data" not in expected


def test_excerpt_uses_the_open_session_and_never_exposes_internal_messages():
    from plugins.session_backend.capabilities.session import Frontend

    session = SimpleNamespace(name="标题", messages=[
        {"role": "system", "content": "系统规则"},
        {"role": "user", "content": "原文", "_session_snapshots": {"private": "隐藏的会话"}},
        {"role": "assistant", "content": "回复", "reasoning_content": "推理"},
        {"role": "tool", "content": "工具返回值"},
        {"role": "user", "content": "内部事件", "_hook_event": "PreUserMessage"},
    ])
    frontend = Frontend(SimpleNamespace(bind_service=lambda: None), "preview-test")
    frontend.sessions["open"] = SimpleNamespace(session=session)
    with pytest.raises(PermissionError):
        frontend.state("closed", query="excerpt")
    assert frontend.state("open", query="excerpt") == {
        "session_id": "open", "title": "标题", "content_type": "text/plain", "content": "用户: 原文\n\n助手: 回复",
    }


def test_local_session_adapter_cannot_retrieve_execution_objects(local_session_client):
    client, backend = local_session_client
    for name in ("backend", "engine", "runner", "worker", "window", "session_store"):
        assert not hasattr(client, name)
    for name in ("backend", "tool_resources", "window"):
        with pytest.raises(ValueError):
            client._read(name)
    # 引擎、运行器、worker 可读取数据快照，不能从状态接口取得对象或其方法。
    for name, args in [("engine", ()), ("runner", ("unknown",)), ("worker", ())]:
        snapshot = client._read(name, *args)
        assert snapshot is None or isinstance(snapshot, dict)
        json.dumps(snapshot)
    assert client.tool_resources is None or client.tool_resources is not backend.tool_resources


def test_message_extras_only_reads_indices_owned_by_selected_session(local_session_client, monkeypatch):
    from unittest.mock import Mock
    from types import SimpleNamespace

    client, backend = local_session_client
    read = Mock(return_value={2: {"arguments": "visible"}})
    store = SimpleNamespace(load_msg_extras=read)
    monkeypatch.setattr(type(backend), "session_store", property(lambda _self: store))
    monkeypatch.setattr(backend, "_ui_session_id", "selected")
    monkeypatch.setattr(backend, "owns_session", lambda sid: sid == "selected")
    with pytest.raises(PermissionError):
        client.load_message_extras("another", [2])
    with pytest.raises(ValueError):
        client.load_message_extras("selected", None)
    read.assert_not_called()
    assert client.load_message_extras("selected", [2, 2]) == {2: {"arguments": "visible"}}
    read.assert_called_once_with("selected", [2])
    monkeypatch.setattr(backend, "owns_session", lambda _sid: False)
    with pytest.raises(PermissionError):
        client.load_message_extras("selected", [2])
    read.assert_called_once()


def test_local_frontend_reads_subagent_data_via_message_service():
    from plugins.qt_frontend.dependencies import engine_messages

    delivery = {
        "_hook_event": "SubAgentMessage",
        "_subagent_mail": {"kind": "report", "body": "检查完成", "event_id": "id-1"},
    }
    meta = engine_messages.extract_subagent_quote_meta(delivery)
    assert meta["body"] == "检查完成" and meta["event_id"] == "id-1"
    assert engine_messages.extract_subagent_quote_meta({"role": "user", "content": "hi"}) is None


def test_save_pending_blocks_mutation_after_run_finished(monkeypatch):
    from plugins.session_backend.capabilities.session import Frontend

    protocol = import_module("plugins.frontend-gateway.services.protocol")
    monkeypatch.setattr(protocol, "post_to_main", lambda fn: (fn(), True)[1])
    service = SimpleNamespace(snapshot=lambda sid: {"running": False, "queued": 0, "seq": 7, "request_id": ""})
    backend = SimpleNamespace(bind_service=lambda: service, session_removal_busy=lambda sid: True)
    frontend = Frontend(backend, "test-frontend")
    changes = []
    frontend.sessions["s"] = SimpleNamespace(configure=lambda **kwargs: changes.append(kwargs))
    bridge = protocol.Bridge({
        "session.command": frontend.command,
        "session.state": frontend.state,
        "session.events": None,
    })

    def exchange(method, **params):
        request = {"id": 2, "method": method, "params": {"session_id": "s", **params}}
        return json.loads(bridge.exchange(json.dumps(request)))

    status = exchange("session.state", query="status")["result"]
    assert status["busy"] and not status["running"] and "messages" not in status
    for action in ("clear", "configure", "close"):
        assert exchange("session.command", action=action)["error"]["code"] == "session_busy"
    assert not changes and "s" in frontend.sessions
    backend.session_removal_busy = lambda sid: False
    assert not exchange("session.state", query="status")["result"]["busy"]
    assert exchange("session.command", action="clear")["result"]["accepted"]
    assert changes == [{"clear": True}]


def test_event_replay_covers_reconnect_and_both_limits():
    events = import_module("plugins.frontend-gateway.services.protocol").Events(9)
    assert events.read(8)["resync"] and events.read(10)["resync"]
    assert events.read(9) == {"events": [], "resync": False}
    for seq in range(10, 1040):
        events.append({"seq": seq})
    assert events.read(9)["resync"]
    assert len(events.read(15)["events"]) == 1024
    events.append({"seq": 1039})
    assert events.read(1038)["events"] == [{"seq": 1039}]
    events.append({"seq": 1041})
    assert events.read(1039)["resync"]
    assert events.read(1040)["events"] == [{"seq": 1041}]
    events.append({"seq": 1042, "text": "中" * 700000})
    assert events.read(1041)["resync"] and not events.items
    for after, wait in [(-1, 0), (False, 0), (1.0, 0), (0, -1), (0, 25001), (0, True)]:
        with pytest.raises(ValueError):
            events.read(after, wait)
    events.close()
    with pytest.raises(PermissionError):
        events.read(1042, 25000)


def test_session_ownership_requires_explicit_personal_access():
    from plugins.session_backend.capabilities.session import Frontend, public_data
    frontend = Frontend(SimpleNamespace(bind_service=lambda: None), "alpha")
    def record(owner=None, **extra):
        metadata = {} if owner is None else {"background_owner": owner}
        return dict(metadata=metadata, **extra)

    assert frontend._accessible(record(["alpha", "frontend"]))
    assert not frontend._accessible(record())
    assert not frontend._accessible(record(["beta", "frontend"]))
    frontend.personal = True
    assert frontend._accessible(record())
    for item in (record(["beta", "frontend"]), record(["alpha", "im"]), record(team_run_id="t"),
                 record(is_temp=True), record(archived=True)):
        assert not frontend._accessible(item)
    payload = {"text": "ok", "_internal": 1, "other": [{"API_KEY": "secret", "Authorization": "x", "fn": lambda: 1}]}
    safe = public_data(payload)
    assert safe == {"text": "ok", "other": [{"fn": None}]}
    safe["other"].clear()
    assert payload["other"]


@pytest.mark.skipif(not shutil.which("node"), reason="跨进程会话验收需要 Node.js")
def test_headless_cli_im_and_independent_clients():
    from tools.verify_headless import verify
    result = verify()
    assert result["qt_imports"] == 0
    assert result["context"]
    assert result["detached"] and result["replaced_frontend"]
    assert all(result[key] for key in ("http", "auth", "stdio", "reconnected", "resumed", "cancelled", "cli", "im", "subagent", "mailbox"))
    assert result["question"] and result["permissions"] == 2 and result["text_only"]


def test_http_gateway_client_disconnect_releases_slot_without_error(monkeypatch):
    import socket
    import struct
    import threading
    from http.client import HTTPConnection

    transport = import_module("plugins.frontend-gateway.services.transport")
    entered, release, completed = (threading.Event() for _ in range(3))
    token = b"local-test-token-" + b"x" * 32

    def exchange(line):
        request = json.loads(line)
        if request["id"] == 1:
            entered.set()
            assert release.wait(5)
            # A large response ensures the closed TCP connection is observed.
            return b"x" * (1024 * 1024)
        return json.dumps({"id": request["id"], "result": {"ok": True}}).encode()

    errors = []
    with transport._LocalServer(0, SimpleNamespace(exchange=exchange), token) as server:
        monkeypatch.setattr(server, "handle_error", lambda *args: errors.append(sys.exception()))
        original = server.process_request_thread

        def process_request_thread(*args):
            try:
                original(*args)
            finally:
                completed.set()

        monkeypatch.setattr(server, "process_request_thread", process_request_thread)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        port = server.server_port
        try:
            body = b'{"id":1}'
            with socket.create_connection(("127.0.0.1", port), timeout=5) as client:
                client.sendall(
                    b"POST /v1 HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\n"
                    + b"Authorization: Bearer " + token + b"\r\nContent-Length: "
                    + str(len(body)).encode() + b"\r\n\r\n" + body
                )
                assert entered.wait(5)
                # Abortive close, matching an interrupted browser transport on TCP.
                linger = struct.pack("hh" if sys.platform == "win32" else "ii", 1, 0)
                client.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
            release.set()
            assert completed.wait(5)
            assert not errors, errors
            # All 32 slots are again available; the next HTTP client can proceed normally.
            acquired = []
            try:
                acquired = [server.slots.acquire(False) for _ in range(32)]
                assert all(acquired)
            finally:
                for item in acquired:
                    if item:
                        server.slots.release()
            next_client = HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                next_client.request(
                    "POST", "/v1", body=b'{"id":2}',
                    headers={"Content-Type": "application/json", "Authorization": "Bearer " + token.decode()},
                )
                with next_client.getresponse() as response:
                    assert response.status == 200
                    assert json.load(response) == {"id": 2, "result": {"ok": True}}
            finally:
                next_client.close()
        finally:
            release.set()
            server.shutdown()
            worker.join(5)
