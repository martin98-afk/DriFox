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
    for plugin, module in [("system-core", "file_tools"), ("system-core", "terminal_tools"), ("system-web", "web_tools")]:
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
            rows = dispatch(port, *(("webfetch", dict(url=url + path, format="html")) for path in ("/first", "/second")))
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
