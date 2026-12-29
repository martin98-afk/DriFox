"""真实 MCP 事件循环的退出与子进程回收。"""

import asyncio
import os
import sys
import threading
import time
from unittest.mock import AsyncMock

import psutil
import pytest

from plugins.tool_runtime.toolkit.mcp_tools import MCPClientManager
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
