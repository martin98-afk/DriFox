"""真实 Qt → Worker 浏览器记录：后台停顿时 UI 可用，恢复后按序落盘。"""
import json
import os
import signal
import subprocess
import sys
import threading
from importlib import import_module
from pathlib import Path

import pytest


def _desktop(restore):
    from drifox_zero import configure

    configure(Path.cwd(), mode="desktop")
    from PyQt5.QtCore import QTimer
    from PyQt5.QtWidgets import QApplication
    from drifox_zero.process_pool import start_process
    from plugins.backend_host.dependencies import bind_desktop
    from plugins.qt_frontend.dependencies import dispatch
    from plugins.qt_frontend.dispatch import install_dispatcher

    events = []
    sys.addaudithook(lambda event, args: events.append(str(args[0])) if event == "sqlite3.connect" else None)
    app = QApplication([])
    assert app.platformName() == "offscreen"
    install_dispatcher()
    bind_desktop()
    hub = start_process(entry=Path(__file__).with_name("test_storage_process.py"), flag="--backend-worker", post=dispatch.post, parallel=True)
    worker = hub.process
    try:
        assert dispatch.wait_for(lambda: hub.ready, 20000)
        browser = import_module("plugins.system-browser.ui.data")
        url = "https://example.invalid/worker-visits"
        if not restore:
            # 先创建数据库和绑定真实远端能力，再冻结独立 Worker（没有真实网络）。
            assert browser.add_bookmark(url, "init")
            loader = browser.AsyncDataLoader()
            resumed, painted = threading.Event(), threading.Event()
            outcomes = []

            def continue_worker():
                resumed.set()
                os.kill(worker.pid, signal.SIGCONT)

            os.kill(worker.pid, signal.SIGSTOP)
            watchdog = threading.Timer(2.5, continue_worker)
            watchdog.start()
            try:
                loader.record_visit(url, "before-clear", outcomes.append, on_error=outcomes.append)
                loader.clear_history(outcomes.append, on_error=outcomes.append)
                for title in ("one", "two", "three"):
                    loader.record_visit(url, title, outcomes.append, on_error=outcomes.append)
                QTimer.singleShot(20, painted.set)
                assert dispatch.wait_for(painted.is_set, 1000)
                assert not resumed.is_set() and not outcomes
            finally:
                watchdog.cancel()
                os.kill(worker.pid, signal.SIGCONT)
                watchdog.join()
            assert dispatch.wait_for(lambda: len(outcomes) == 5, 8000)
            assert outcomes == [True, 1, True, True, True]
            loader.cleanup()
        row = next(item for item in browser.query_history() if item["url"] == url)
        assert (row["title"], row["visit_count"]) == ("three", 3)
        # 这里只验证宿主没有直开会话库或浏览器库，不强制其他 UI 插件不使用其独立库。
        assert not any("browser.db" in path or "sessions.db" in path for path in events)
        if not restore:
            # 已确认的三条历史即使 Worker 随后被强制结束，也必须能由新进程读取。
            worker.kill()
            worker.wait(5)
            assert browser.add_bookmark("https://example.invalid/must-not-save", "not saved") is None
            assert not any("browser.db" in path for path in events)
        else:
            assert not any(item["url"].endswith("must-not-save") for item in browser.query_bookmarks())
        print(json.dumps({"title": row["title"], "count": row["visit_count"]}), flush=True)
    finally:
        hub.close()


@pytest.mark.skipif(not hasattr(signal, "SIGSTOP"), reason="需要 POSIX 进程暂停注入")
def test_browser_async_history_survives_worker_pause_and_restart(tmp_path):
    root = Path(__file__).resolve().parents[2]
    env = dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path), DRIFOX_DATA_DIR=str(tmp_path / "data"),
               QT_QPA_PLATFORM="offscreen", DRIFOX_NO_CODEBUDDY_REFRESH="1", DRIFOX_SERVO_SWEEP="0",
               PYTHONPATH=os.pathsep.join((str(root), str(root / "drifox-zero"), os.environ.get("PYTHONPATH", ""))))
    for mode in ("first", "restore"):
        run = subprocess.run([sys.executable, __file__, mode], cwd=root, env=env, capture_output=True, text=True, timeout=60)
        assert run.returncode == 0, run.stderr[-4000:]
        assert json.loads(run.stdout.splitlines()[-1]) == {"title": "three", "count": 3}


if __name__ == "__main__":
    _desktop(sys.argv[1] == "restore")
