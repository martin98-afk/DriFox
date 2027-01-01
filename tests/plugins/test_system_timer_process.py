"""Exercise the timer tool across a real host/worker connection."""

import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
CAP = "service.qt_frontend:timer_scheduler"
PROMPT = "timer process regression"


def test_timer_crosses_process_boundary(tmp_path):
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--host"],
        cwd=ROOT,
        env=dict(os.environ, HOME=str(tmp_path), DRIFOX_DATA_DIR=str(tmp_path / "data"), QT_QPA_PLATFORM="offscreen", PYTHONPATH=os.pathsep.join(map(str, (ROOT, ROOT / "drifox-zero")))),
        capture_output=True,
        text=True,
        timeout=40,
    )
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-5000:]


def _worker():
    import socket
    from importlib import import_module

    from drifox_zero import configure
    configure(ROOT, mode="cli")
    from drifox_zero.capabilities.registry import CapabilityRegistry
    from drifox_zero.process_pool import ProcessPool
    from plugins.backend_host.dependencies import dispatch
    from plugins.extension_host.managers.plugin_manager import PluginManager

    with socket.socket(fileno=int(os.environ.pop("ZERO_PROCESS_FD"))) as channel:
        node = ProcessPool(channel, post=dispatch.post, worker=True)
        started = []
        def start():
            PluginManager.get_instance().initialize(Path(os.environ["DRIFOX_DATA_DIR"]))
            started.append(True)

        node.join(start)
        try:
            assert dispatch.wait_for(lambda: bool(started), 5000)
            tool = import_module("plugins.system-timer.tools.timer_tasks")
            assert tool._resolve_scheduler() is None
            registry = CapabilityRegistry.get_instance()
            pool = registry.build_pool(surface="tool", plugin="system-timer", host=None, declared={CAP}).branch(CAP)

            def call(action, sid="a", **kwargs):
                result = tool._timer_impl({"session_id": sid, "window_id": "w", "capabilities": pool}, action=action, **kwargs)
                assert result.success, result.error
                return result

            try:
                task = call("create", prompt=PROMPT, delay_seconds=900, mode="hook").data["task"]
                assert call("list").data["tasks"][0]["id"] == task["id"]
                assert not call("list", sid="b").data
                call("cancel", task_id=task["id"])
                assert not call("list").data
                call("create", prompt=PROMPT, delay_seconds=1, mode="hook")
                print("TIMER_WORKER_OK", flush=True)
            finally:
                pool.close()
        finally:
            node.close()


def _host():
    from PyQt5.QtWidgets import QApplication

    from drifox_zero import configure
    configure(ROOT, mode="desktop")
    from drifox_zero.process_pool import start_process
    from plugins.extension_host.managers.plugin_manager import PluginManager
    from plugins.qt_frontend.dependencies import dispatch
    from plugins.qt_frontend.dispatch import install_dispatcher
    from plugins.qt_frontend.loaders.webview_imports import ui_package
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    app = QApplication([])
    install_dispatcher()
    PluginManager.get_instance().initialize(Path(os.environ["DRIFOX_DATA_DIR"]))
    registry = UIPluginRegistry.get_instance()
    assert registry.load_plugin("system-timer", ROOT / "plugins" / "system-timer")
    name, modules = ui_package("system-timer")
    scheduler = modules[name].get_scheduler()
    seen = []
    # Record the delivery boundary, without sending to a real conversation or model.
    scheduler._status = lambda *_: {"exists": True, "busy": True, "window_id": "w"}
    scheduler._send = lambda text, window_id, mode, session_id: seen.append((text, window_id, mode, session_id)) or True
    hub = start_process(entry=__file__, flag="--worker", post=dispatch.post)
    try:
        assert hub.process.pid != os.getpid()
        assert dispatch.wait_for(lambda: bool(seen) or hub.process.poll() not in (None, 0), 12000)
        assert hub.process.wait(5) == 0
        assert seen == [(f"⏰ 定时任务触发：{PROMPT}", "w", "hook", "a")]
    finally:
        hub.close()
        registry.unload_plugin("system-timer")
        app.quit()


if __name__ == "__main__":
    if sys.argv[1] == "--worker":
        _worker()
    else:
        _host()
