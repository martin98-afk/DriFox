"""语言服务进程必须在正常关闭和无响应时都能回收。"""

import asyncio
import sys
from types import SimpleNamespace

import psutil

from plugins.tool_runtime.lsp import lsp_client, lsp_manager
from plugins.tool_runtime.lsp.lsp_config import LspServerConfig
from plugins.tool_runtime.toolkit.child_process import launch_options


async def test_stop_all_reaps_stalled_and_initializing_servers(monkeypatch, tmp_path):
    started = []
    processes = []
    monkeypatch.setattr(lsp_manager, "_lsp_manager_instance", None)
    manager = lsp_manager.LspManager()
    monkeypatch.setattr(lsp_client, "_protocol", lambda: (SimpleNamespace(SHUTDOWN="shutdown", EXIT="exit"), None))

    async def stalled(method, params):
        started.append(asyncio.get_running_loop().time())
        await asyncio.Future()

    try:
        for index in range(4):
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-c", "import time;time.sleep(30)", **launch_options()
            )
            processes.append(proc)
            client = lsp_client.LspClient(LspServerConfig(name=str(index), command="test"), str(tmp_path))
            client._client = SimpleNamespace(
                _server=proc, _stop_event=asyncio.Event(), protocol=SimpleNamespace(send_request_async=stalled)
            )
            client._started = index != 0
            manager._clients[str(index)] = client
        await asyncio.wait_for(manager.stop_all(), timeout=2.0)
        assert len(started) == 3 and max(started) - min(started) < 0.15
        assert all(proc.returncode is not None and not psutil.pid_exists(proc.pid) for proc in processes)
        await manager.stop_all()
    finally:
        for proc in processes:
            if proc.returncode is None:
                proc.kill()
            await proc.wait()


def test_shutdown_reaps_running_diagnostic_command(monkeypatch, tmp_path):
    import time

    monkeypatch.setattr(lsp_manager, "_lsp_manager_instance", None)
    manager = lsp_manager.LspManager()
    manager._ensure_loop()
    marker = tmp_path / "pid"
    args = [
        sys.executable,
        "-c",
        "import os,pathlib,sys,time;pathlib.Path(sys.argv[1]).write_text(str(os.getpid()));time.sleep(20)",
        str(marker),
    ]
    future = asyncio.run_coroutine_threadsafe(lsp_manager._diagnostic_output(args, 30), manager._loop)
    child = None
    try:
        deadline = time.monotonic() + 4
        while not (marker.exists() and marker.stat().st_size) and time.monotonic() < deadline:
            time.sleep(0.01)
        child = psutil.Process(int(marker.read_text()))
        manager.shutdown()
        assert future.cancelled()
        assert not child.is_running()
    finally:
        manager.shutdown()
        if child and child.is_running():
            child.kill()
