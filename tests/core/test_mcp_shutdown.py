"""真实 MCP 事件循环的退出与子进程回收。"""

import asyncio
import os
import sys
import threading
import time
from unittest.mock import AsyncMock

import psutil
import pytest

from plugins.tool_backend.toolkit.mcp_tools import MCPClientManager
from tools.eol_guard import write_text_keep_eol as wr_code


@pytest.fixture
def manager(monkeypatch, tmp_path):
    monkeypatch.setattr(MCPClientManager, "_instance", None)
    monkeypatch.setattr(MCPClientManager, "_ref_count", 0)
    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    mgr = MCPClientManager.get_instance()
    monkeypatch.setattr(mgr, "_confirm_launch", AsyncMock())
    yield mgr
    mgr.shutdown()


def test_shutdown_overlaps_remote_cleanup_and_does_not_wait_in_release(manager, monkeypatch):
    closing = []
    cancelled = []

    async def remote(conn):
        conn._ready_event.set()
        try:
            await conn._disconnect_event.wait()
        finally:
            closing.append(time.monotonic())
            try:
                await asyncio.sleep(4)
            finally:
                cancelled.append(conn.name)

    monkeypatch.setattr(manager, "_lifespan_http", remote)
    manager.acquire()
    for name in ("one", "two", "three"):
        assert manager._run_async(manager._connect_single(name, {"type": "http"}))[0]
    start = time.monotonic()
    manager.begin_shutdown()
    manager.release()
    assert time.monotonic() - start < 0.1
    manager.shutdown()
    assert time.monotonic() - start < 0.7
    assert len(closing) == 3 and max(closing) - min(closing) < 0.1
    assert sorted(cancelled) == ["one", "three", "two"]
    assert not manager._thread.is_alive() and not manager._connections
    assert manager._loop.is_closed()
    with pytest.raises(RuntimeError, match="已关闭"):
        manager._run_async(asyncio.sleep(0))


@pytest.mark.parametrize("kind", ["http", "stdio"])
def test_shutdown_reaps_process_during_handshake(manager, tmp_path, kind):
    marker = tmp_path / "pid"
    script = tmp_path / "server.py"
    wr_code(
        script,
        "import os,sys,pathlib,time\n"
        "pathlib.Path(sys.argv[1]).write_text(str(os.getpid()))\n"
        + ("sys.stdin.read()" if kind == "stdio" else "time.sleep(20)"),
    )
    cfg = {"type": kind, "command": sys.executable, "args": [str(script), str(marker)]}
    done = threading.Event()
    manager.connect_server_background("child", cfg, on_done=lambda *_: done.set())
    deadline = time.monotonic() + 8
    while not marker.exists() and not done.is_set() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert marker.exists()
    pid = int(marker.read_text())
    try:
        assert not manager.is_connected and psutil.pid_exists(pid)
        manager.begin_shutdown()
        manager.shutdown()
        assert done.wait(1)
        assert not psutil.pid_exists(pid)
        assert not manager._thread.is_alive()
    finally:
        if psutil.pid_exists(pid):
            psutil.Process(pid).kill()


@pytest.mark.skipif(os.name != "posix", reason="POSIX 进程组")
@pytest.mark.parametrize("parent", ["sys.stdin.read()", "time.sleep(10)"])
def test_stdio_reaps_descendant_that_holds_pipe_after_eof(manager, tmp_path, parent):
    marker = tmp_path / "pids"
    script = (
        "import os,pathlib,subprocess,sys,signal,time;"
        "signal.signal(signal.SIGTERM,signal.SIG_IGN);"
        "child=subprocess.Popen([sys.executable,'-c','import time;time.sleep(10)']);"
        "pathlib.Path(sys.argv[1]).write_text(f'{os.getpid()} {child.pid}');" + parent
    )
    server = tmp_path / "server.py"
    wr_code(server, script)
    cfg = {"type": "stdio", "command": sys.executable, "args": [str(server), str(marker)]}
    manager.connect_server_background("stalled", cfg)
    deadline = time.monotonic() + 8
    while not (marker.exists() and marker.stat().st_size) and time.monotonic() < deadline:
        time.sleep(0.01)
    processes = [psutil.Process(int(pid)) for pid in marker.read_text().split()]
    try:
        start = time.monotonic()
        manager.shutdown()
        gone, alive = psutil.wait_procs(processes, timeout=0.3)
        assert not alive
        assert len(gone) == 2
        assert not manager._thread.is_alive()
        assert time.monotonic() - start < 1.2
    finally:
        for proc in processes:
            if proc.is_running():
                proc.kill()


@pytest.mark.parametrize("stream", ["stderr_first", "stdout_live", "stderr_live", "banner"])
async def test_http_launcher_keeps_reading_logs_until_disconnect(manager, tmp_path, monkeypatch, stream):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from mcp.client import session, streamable_http

    from plugins.tool_backend.toolkit.mcp_tools import MCPServerConnection

    marker = tmp_path / "output-finished"
    script = tmp_path / "noisy.py"
    wr_code(
        script,
        """import os, pathlib, sys, time
mode = sys.argv[1]
def write_log(pipe):
    for _ in range(32):
        pipe.write(b'x' * 65536)
    pipe.flush()
if mode == 'stderr_first':
    write_log(sys.stderr.buffer)
if mode == 'banner':
    print('x' * 100000, flush=True)
print('Listening at http://127.0.0.1:12345/mcp', flush=True)
if mode == 'stdout_live':
    write_log(sys.stdout.buffer)
if mode == 'stderr_live':
    write_log(sys.stderr.buffer)
pathlib.Path(sys.argv[2]).touch()
time.sleep(20)
""",
    )
    urls = []

    @asynccontextmanager
    async def transport(url, *, terminate_on_close=True, **kwargs):
        urls.append((url, terminate_on_close))
        yield None, None, None

    @asynccontextmanager
    async def client(*args):
        yield SimpleNamespace(initialize=AsyncMock(), list_tools=AsyncMock(return_value=SimpleNamespace(tools=[])))

    monkeypatch.setattr(streamable_http, "streamablehttp_client", transport, raising=False)
    monkeypatch.setattr(streamable_http, "streamable_http_client", transport, raising=False)
    monkeypatch.setattr(session, "ClientSession", client)
    children = []
    create = asyncio.create_subprocess_exec

    async def launch(*args, **kwargs):
        process = await create(*args, **kwargs)
        children.append(process)
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    cfg = {"type": "http", "command": sys.executable, "args": [str(script), stream, str(marker)]}
    connection = MCPServerConnection("local-log-test", cfg)
    connection._ready_event = ready = asyncio.Event()
    connection._disconnect_event = stop = asyncio.Event()
    task = asyncio.create_task(manager._lifespan_http_from_stdio(connection))
    try:
        async with asyncio.timeout(3):
            while not ready.is_set() or not marker.exists():
                if task.done():
                    await task
                    pytest.fail("进程提前退出")
                await asyncio.sleep(0.01)
        assert urls == [("http://127.0.0.1:12345/mcp", False)]
    finally:
        stop.set()
        if not ready.is_set():
            task.cancel()
        try:
            await asyncio.wait_for(task, 3)
        except asyncio.CancelledError:
            if ready.is_set():
                raise
        finally:
            for process in children:
                for pipe in (process.stdout, process.stderr):
                    if pipe is not None and process.returncode is not None:
                        await asyncio.wait_for(pipe.read(), 1)
    assert len(children) == 1 and children[0].returncode is not None


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("fail", [False, True])
async def test_http_transport_owns_client_and_preserves_close_option(monkeypatch, legacy, fail):
    from contextlib import asynccontextmanager

    from mcp.client import streamable_http

    from plugins.tool_backend.toolkit.mcp_tools import _streamable_http

    clients = []

    @asynccontextmanager
    async def modern(*, url, http_client, terminate_on_close):
        assert not legacy and not terminate_on_close
        clients.append(http_client)
        assert not http_client.trust_env and http_client.follow_redirects
        assert http_client.headers["X-Test"] == "local"
        assert http_client.timeout.connect == 30 and http_client.timeout.read == 300
        yield url

    @asynccontextmanager
    async def old(*, url, headers, httpx_client_factory, auth, terminate_on_close):
        assert legacy and not terminate_on_close
        async with httpx_client_factory(headers=headers, auth=auth) as client:
            clients.append(client)
            assert not client.trust_env and client.headers["X-Test"] == "local"
            yield url

    monkeypatch.setattr(streamable_http, "streamablehttp_client", old, raising=False)
    monkeypatch.setattr(streamable_http, "streamable_http_client", None if legacy else modern, raising=False)
    url = "http://127.0.0.1:12345/mcp"
    try:
        async with _streamable_http(url, headers={"X-Test": "local"}, terminate_on_close=False) as address:
            assert address == url and not clients[0].is_closed
            if fail:
                raise RuntimeError("连接中断")
    except RuntimeError as exc:
        assert fail and str(exc) == "连接中断"
    assert len(clients) == 1 and clients[0].is_closed


@pytest.mark.parametrize("ending", [b"", b"\n"])
async def test_http_url_split_across_reads_requires_a_complete_line(ending):
    from plugins.tool_backend.toolkit.mcp_tools import _read_http_output

    reader = asyncio.StreamReader()
    ready = asyncio.get_running_loop().create_future()
    task = asyncio.create_task(_read_http_output(reader, ready))
    reader.feed_data(b"Starting http://127.0.")
    await asyncio.sleep(0)
    assert not ready.done()
    reader.feed_data(b"0.1:12345/mcp" + ending)
    reader.feed_eof()
    await asyncio.wait_for(task, 1)
    assert ready.result() == "http://127.0.0.1:12345/mcp"


async def test_http_startup_deadline_does_not_restart_on_each_line(manager, tmp_path, monkeypatch):
    from plugins.tool_backend.toolkit import mcp_tools

    script = tmp_path / "no_endpoint.py"
    wr_code(script, "import time\nwhile True:\n    print('starting', flush=True)\n    time.sleep(0.01)\n")
    conn = mcp_tools.MCPServerConnection("deadline", {"command": sys.executable, "args": [str(script)]})
    monkeypatch.setattr(mcp_tools, "_HTTP_START_SECONDS", 0.3)
    with pytest.raises(TimeoutError, match="stdout"):
        await asyncio.wait_for(manager._lifespan_http_from_stdio(conn), 3)
    assert not any(
        task.get_coro().__qualname__ == "_read_http_output" for task in asyncio.all_tasks() if not task.done()
    )


@pytest.mark.parametrize("when", ["active", "idle", "queued", "cooperative", "cancel_one"])
async def test_mcp_disconnect_finishes_pending_calls_and_retires_consumer(monkeypatch, when):
    from plugins.tool_backend.toolkit.mcp_tools import MCPServerConnection

    loop = asyncio.get_running_loop()
    mgr = object.__new__(MCPClientManager)
    mgr._loop = loop
    conn = MCPServerConnection("local", {"type": "http"})
    conn._loop = loop
    conn._call_queue = asyncio.Queue()
    conn._ready_event = ready = asyncio.Event()
    conn._disconnect_event = stop = asyncio.Event()
    entered = asyncio.Event()
    calls = []
    consumers = []
    consume = mgr._call_loop

    async def record_consumer(connection):
        consumers.append(asyncio.current_task())
        await consume(connection)

    async def simulated_http(connection):
        ready.set()
        await stop.wait()

    async def first():
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if when == "cooperative":
                return "late"
            raise

    async def second():
        calls.append("second")
        return "ok"

    monkeypatch.setattr(mgr, "_lifespan_http", simulated_http)
    monkeypatch.setattr(mgr, "_call_loop", record_consumer)
    conn._task = task = asyncio.create_task(mgr._server_lifespan(conn))
    pending = []
    try:
        await asyncio.wait_for(ready.wait(), 1)
        if when == "queued":
            pending.append(conn.submit_call(second))
        elif when != "idle":
            pending.append(conn.submit_call(first))
            await asyncio.wait_for(entered.wait(), 1)
            pending.append(conn.submit_call(second))
            if when == "cancel_one":
                pending[0].cancel()
                assert await asyncio.wait_for(pending[1], 1) == "ok"
        stop.set()
        await asyncio.wait_for(task, 1)
        for _ in range(5):
            await asyncio.sleep(0)
        assert calls == (["second"] if when == "cancel_one" else [])
        assert all(item.done() for item in pending)
        assert all(item.cancelled() for item in pending if when != "cancel_one" or item is pending[0])
        assert all(consumer.done() for consumer in consumers)
        with pytest.raises(RuntimeError, match="未就绪|已断开"):
            conn.submit_call(second)
    finally:
        stop.set()
        for item in pending:
            item.cancel()
        for t in (task, *consumers):
            if not t.done():
                t.cancel()
        await asyncio.gather(task, *consumers, return_exceptions=True)


def test_mcp_failure_still_gives_feedback_without_desktop(monkeypatch):
    from plugins.tool_backend import dependencies
    from plugins.tool_backend.toolkit.mcp_tools import _connection_feedback

    from types import SimpleNamespace

    monkeypatch.setattr(dependencies, "dispatch", SimpleNamespace(frontend_attached=lambda: False))
    message = _connection_feedback("local-demo", "timeout", on_demand=True)
    assert message and "local-demo" in message and "连接超时" in message


@pytest.mark.parametrize("crash", [False, True])
@pytest.mark.parametrize("moment", ["ready", "later"])
def test_mcp_server_exit_cannot_leave_a_connected_indicator(manager, monkeypatch, moment, crash):
    from plugins.tool_backend.toolkit.mcp_tools import MCPState

    async def simulate():
        close = asyncio.Event()

        async def remote(connection):
            connection.session = object()
            connection._ready_event.set()
            if moment == "later":
                await close.wait()
            if crash:
                raise RuntimeError("通信中断")

        monkeypatch.setattr(manager, "_lifespan_http", remote)
        ok, reason = await manager._connect_single("exit-test", {"type": "http"})
        connection = manager._connections["exit-test"]
        if moment == "later":
            assert ok and manager.is_connected
        else:
            assert not ok and reason
        close.set()
        await asyncio.wait_for(connection._task, 1)
        assert connection.state == MCPState.FAILED
        assert not manager.is_connected

    manager._run_async(simulate(), timeout=4)


@pytest.mark.parametrize("exit_mode", ["caller", "disabled"])
def test_abandoned_connection_does_not_keep_running_or_replace_disabled_status(manager, monkeypatch, exit_mode):
    from plugins.tool_backend.toolkit.mcp_tools import MCPState

    async def simulate():
        waiting = asyncio.Event()
        stopped = asyncio.Event()

        async def remote(connection):
            waiting.set()
            try:
                await connection._disconnect_event.wait()
            finally:
                stopped.set()

        monkeypatch.setattr(manager, "_lifespan_http", remote)
        name = "startup-test"
        attempt = asyncio.create_task(manager._connect_single(name, {"type": "http", "timeout": 5}))
        await asyncio.wait_for(waiting.wait(), 1)
        connection = manager._connections[name]
        if exit_mode == "caller":
            attempt.cancel()
            with pytest.raises(asyncio.CancelledError):
                await attempt
        else:
            assert await manager._disconnect_single(name, keep_record=True)
            ok, reason = await asyncio.wait_for(attempt, 1)
            assert not ok and reason
        await asyncio.wait_for(stopped.wait(), 1)
        assert connection._task.done()
        assert connection.state == MCPState.DISABLED
        assert not manager.is_connected

    manager._run_async(simulate(), timeout=4)


def test_mcp_inner_timeout_is_not_reported_as_outer_wait_limit(manager):
    async def timeout():
        raise TimeoutError("上游回复超时")

    with pytest.raises(TimeoutError, match="上游回复超时"):
        manager._run_async(timeout(), timeout=10)


def test_mcp_one_server_exit_keeps_other_connection_alive(manager, monkeypatch):
    async def simulate():
        close = asyncio.Event()

        async def remote(connection):
            connection.session = object()
            connection._ready_event.set()
            if connection.name == "first":
                await close.wait()
            else:
                await connection._disconnect_event.wait()

        monkeypatch.setattr(manager, "_lifespan_http", remote)
        for name in ("first", "second"):
            assert (await manager._connect_single(name, {"type": "http"}))[0]
        close.set()
        await asyncio.wait_for(manager._connections["first"]._task, 1)
        assert manager.is_connected and manager._connections["second"].session is not None
        await manager._disconnect_single("second")
        assert not manager.is_connected

    manager._run_async(simulate(), timeout=4)
