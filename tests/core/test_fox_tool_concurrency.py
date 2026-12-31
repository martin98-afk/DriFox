"""只替换模型回复，验证 Fox 会话、授权、真实工具和历史配对。"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Barrier, Event, Thread

import pytest

from fox_runtime.coding import files
from plugins.tool_backend.loaders.plugin_tool_loader import _run_register
from tests.core.test_tool_resources_plugin_dispatch import _new_resources
from tests.runtime_probe import dispatch_calls, runtime_port


@pytest.fixture
def port(isolated_tools, tmp_path):
    root = Path(__file__).resolve().parents[2] / "plugins"
    for plugin, module in [
        ("system-core", "file_tools"),
        ("system-core", "terminal_tools"),
        ("system-web", "web_tools"),
    ]:
        assert _run_register(isolated_tools, plugin, root / plugin / "tools" / f"{module}.py", root, {})
    return runtime_port(
        [], [], {}, tool_resources=_new_resources(workdir=str(tmp_path)), permission_check_callback=lambda *_: "allow"
    )


def dispatch(port, *calls):
    port._current_tool_calls = {
        str(i): {"id": str(i), "type": "function", "function": {"name": name, "arguments": args}}
        for i, (name, args) in enumerate(calls)
    }
    rows = dispatch_calls(port)
    assert [r["tool_call_id"] for r in rows] == list(port._current_tool_calls)
    return rows


def test_parallel_webfetch_with_real_http_and_reordered_results(port):
    gate = Barrier(2, timeout=4)
    second = Event()

    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            gate.wait()
            if self.path == "/first":
                assert second.wait(3)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(self.path.encode())
            if self.path == "/second":
                second.set()

    with ThreadingHTTPServer(("127.0.0.1", 0), Page) as server:
        thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}"
            rows = dispatch(
                port, *(("webfetch", dict(url=url + path, format="html")) for path in ("/first", "/second"))
            )
        finally:
            server.shutdown()
            thread.join(3)
    assert [r["content"] for r in rows] == ["/first", "/second"]


def test_native_read_write_and_external_overlap_with_denied_sibling(port, tmp_path, monkeypatch):
    (tmp_path / "source").write_bytes(b"source")
    gate = Barrier(3, timeout=4)
    seen = []

    def gated(fn):
        def run(*args, **kwargs):
            gate.wait()
            return fn(*args, **kwargs)

        return run

    monkeypatch.setattr(files, "_read_impl", gated(files._read_impl))
    monkeypatch.setattr(files, "_write_impl", gated(files._write_impl))

    def permission(name, args):
        seen.append(name)
        return "deny" if name == "bash" else "allow"

    port.permission_check_callback = permission

    def external(cid, name, args):
        assert name == "websearch"
        gate.wait()
        return dict(ok=True, content="external")

    port.test_invoke = external
    rows = dispatch(
        port,
        ("read", dict(path="source")),
        ("bash", dict(command="echo denied")),
        ("write", dict(path="target", content="written")),
        ("websearch", dict(query="probe")),
    )
    assert [r["success"] for r in rows] == [True, False, True, True], rows
    assert sorted(seen) == ["bash", "read", "write"]
    assert "source" in rows[0]["content"] and rows[3]["content"] == "external"
    assert (tmp_path / "target").read_bytes() == b"written"


def test_native_writes_record_card_history(port, tmp_path):
    from plugins.foundation.utils.file_operation_recorder import FileOperationRecorder
    from plugins.tool_backend.execution.file_changes import collect_operations_for_round, compute_file_changes
    from tests.core.test_tool_resources_plugin_dispatch import _FakeSessionStore

    store = _FakeSessionStore()
    recorder = FileOperationRecorder(session_store=store)
    recorder._backup_base_dir = tmp_path / "backups" / "edits"
    port.tool_resources._file_recorder = recorder
    port.session_id = "card-session"
    (tmp_path / "note").write_bytes(b"old\n")
    rows = dispatch(
        port,
        ("edit", dict(path="note", oldString="old", newString="first")),
        ("edit", dict(path="note", oldString="absent", newString="bad")),
        ("multi_edit", dict(path="note", edits=[dict(oldString="first", newString="last")])),
        ("write", dict(path="new", content="created")),
    )
    assert [r["success"] for r in rows] == [True, False, True, True], rows
    ops = collect_operations_for_round(recorder, "card-session", ["0", "1", "2", "3"])
    assert [op["call_id"] for op in ops] == ["0", "2", "3"]
    changes = compute_file_changes(ops)
    assert [(Path(r["path"]).name, r["additions"], r["deletions"]) for r in changes] == [
        ("note", 1, 1),
        ("new", 1, 0),
    ]
    assert recorder.rollback_operations(ops, keep_backups=True).success_count == 2
    assert (tmp_path / "note").read_bytes() == b"old\n"
    assert not (tmp_path / "new").exists()


def test_same_target_and_alias_keep_model_order(port, tmp_path):
    rows = dispatch(
        port,
        ("write", dict(path="target", content="first")),
        ("read", dict(path="./target")),
        ("write", dict(path="target", content="second")),
    )
    assert all(r["success"] for r in rows), rows
    assert "first" in rows[1]["content"]
    assert (tmp_path / "target").read_bytes() == b"second"


def test_scoped_calls_overlap_and_return_in_model_order():
    from plugins.runtime_bridge.execution.scoped import run_scoped

    gate = Barrier(2, timeout=3)
    received = []

    def complete(messages, step):
        if step == 1:
            return dict(text="", calls=[dict(id=k, name="lookup", arguments={}) for k in ("a", "b")], usage={})
        received.extend((m["tool_call_id"], m["content"]) for m in messages if m["role"] == "tool")
        return dict(text="ok", calls=[], usage={})

    def invoke(cid, name, args):
        gate.wait()
        return dict(ok=True, content=cid)

    run_scoped(
        "probe",
        [dict(role="user", content="test")],
        [dict(name="lookup")],
        config={},
        complete=complete,
        invoke=invoke,
        cancelled=lambda: False,
        max_requests=2,
        agent_runtime="fox-runtime",
    )
    assert received == [("a", "a"), ("b", "b")]


def test_interrupted_batch_keeps_finished_results_in_order(port):
    port._current_tool_calls = dict.fromkeys(("a", "b", "c"))
    port._calls = {"a": ("bash", {}), "c": ("grep", {})}
    port._batch = {"b": dict(role="tool", tool_call_id="b", success=True, content="done")}
    rows = port.get_interrupted_messages()
    assert [(row["tool_call_id"], row["success"]) for row in rows] == [("a", False), ("b", True), ("c", False)]
    assert rows[1]["content"] == "done"


def test_cancel_before_second_write_never_starts_it(tmp_path):
    from plugins.runtime_service.contracts.agent_runtime import RuntimeServices
    from plugins.runtime_service.registries.agent_runtime_registry import resolve_runtime

    done, cancelled = Event(), Event()
    started = []

    def authorize(cid, name, args):
        started.append(cid)
        cancelled.set()
        return dict(ok=False, content="cancelled")

    def complete(*_):
        calls = [dict(id=k, name="write", arguments=dict(path="file", content=k)) for k in ("a", "b")]
        return dict(text="", usage={}, calls=calls)

    services = RuntimeServices(
        lambda _: None, None, authorize, cancelled.is_set, None, complete, list, lambda _: done.set(), lambda *_: {}
    )
    session = resolve_runtime(None, override="fox-runtime").create_session(
        dict(
            session_id="test",
            turn_id="test",
            temporary=True,
            state={},
            cwd=str(tmp_path),
            messages=[dict(role="user", content="test")],
            tools=[dict(name="write")],
            native=["write"],
        ),
        services,
    )
    session.start()
    try:
        assert done.wait(5)
        assert started == ["a"]
        assert not (tmp_path / "file").exists()
    finally:
        session.dispose()
