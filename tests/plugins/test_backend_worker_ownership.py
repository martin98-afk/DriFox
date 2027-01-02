"""真实桌面执行进程生命周期：重复启动转发、并行写入者和异常退出。"""

import os
from pathlib import Path
import subprocess
import sys
import time

import pytest


def _host():
    import json

    from drifox_zero import configure

    configure(Path.cwd(), mode="desktop")
    from drifox_zero.process_pool import start_process
    from plugins.backend_host.dependencies import bind_desktop, dispatch
    from plugins.qt_frontend.dependencies import desktop_lifecycle
    from plugins.qt_frontend.dispatch import install_dispatcher
    from PyQt5.QtWidgets import QApplication

    app = QApplication([])
    assert app.platformName() == "offscreen"
    install_dispatcher()
    bind_desktop()
    result = Path(sys.argv[2])
    hub = start_process(entry="main.py", flag="--backend-worker", post=dispatch.post, parallel=True)
    try:
        assert dispatch.wait_for(lambda: hub.ready or hub.stopped.is_set(), 25000)
        if not hub.ready:
            result.write_text(json.dumps({"ready": False}), encoding="utf-8")
            return
        assert desktop_lifecycle.storage_ready()
        result.write_text(json.dumps({"ready": True, "pid": hub.process.pid}), encoding="utf-8")
        if sys.argv[3] == "hold":
            sentinel = result.with_suffix(".stop")
            assert dispatch.wait_for(sentinel.exists, 60000)
        elif sys.argv[3] == "crash":
            # 前端最后一次提交已完成，并不代表执行进程最终正常退出。
            assert desktop_lifecycle.flush()
            assert not (Path(os.environ["DRIFOX_DATA_DIR"]) / "clean_shutdown.flag").exists()
            hub.process.kill()
            hub.process.wait(5)
            assert dispatch.wait_for(hub.stopped.is_set, 5000)
    finally:
        hub.close()


def _spawn(root, data, name, mode):
    env = dict(os.environ, DRIFOX_DATA_DIR=str(data), HOME=str(root), QT_QPA_PLATFORM="offscreen")
    result = root / f"{name}.json"
    log = root / f"{name}.log"
    with log.open("w", encoding="utf-8") as stream:
        proc = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--host", str(result), mode],
            env=env, stdout=stream, stderr=stream, cwd=Path(__file__).resolve().parents[2],
        )
    try:
        deadline = time.monotonic() + 35
        while not result.exists() and proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert result.exists(), log.read_text(encoding="utf-8", errors="replace")[-5000:]
        import json

        # wait for the short write to finish if we raced file creation.
        for _ in range(20):
            try:
                return proc, result, json.loads(result.read_text(encoding="utf-8"))
            except ValueError:
                time.sleep(0.02)
        raise AssertionError("incomplete worker report")
    except BaseException:
        if proc.poll() is None:
            proc.kill()
            proc.wait(10)
        raise


def test_parallel_worker_cannot_mark_active_owner_clean(tmp_path):
    data = tmp_path / "shared"
    owner, report, live = _spawn(tmp_path, data, "owner", "hold")
    try:
        assert live["ready"]
        marker = data / "clean_shutdown.flag"
        assert not marker.exists()
        concurrent, _, accepted = _spawn(tmp_path, data, "concurrent", "close")
        assert concurrent.wait(15) == 0 and accepted["ready"]
        assert owner.poll() is None and not marker.exists()
        # 另一个明确隔离的数据目录仍可独立运行。
        independent, _, accepted = _spawn(tmp_path, tmp_path / "independent", "independent", "close")
        assert independent.wait(15) == 0 and accepted["ready"]
        assert not marker.exists()
    finally:
        report.with_suffix(".stop").touch()
        try:
            assert owner.wait(15) == 0
        except subprocess.TimeoutExpired:
            owner.kill()
            owner.wait(10)
            raise
    assert marker.exists()


def test_worker_lock_released_on_abrupt_worker_exit(tmp_path):
    data = tmp_path / "crashed"
    crashed, _, report = _spawn(tmp_path, data, "crash", "crash")
    assert crashed.wait(15) == 0 and report["ready"]
    marker = data / "clean_shutdown.flag"
    assert not marker.exists()
    reopened, _, report = _spawn(tmp_path, data, "reopen", "close")
    assert reopened.wait(15) == 0 and report["ready"]
    assert marker.exists()


def test_crashed_peer_keeps_marker_dirty_after_other_writer_closes(tmp_path):
    data = tmp_path / "shared"
    owner, report, live = _spawn(tmp_path, data, "owner", "hold")
    try:
        assert live["ready"]
        marker = data / "clean_shutdown.flag"
        crashed, _, accepted = _spawn(tmp_path, data, "peer-crash", "crash")
        assert crashed.wait(15) == 0 and accepted["ready"]
        assert owner.poll() is None and not marker.exists()
    finally:
        report.with_suffix(".stop").touch()
        try:
            assert owner.wait(15) == 0
        except subprocess.TimeoutExpired:
            owner.kill()
            owner.wait(10)
            raise
    assert not marker.exists()
    reopened, _, report = _spawn(tmp_path, data, "recover", "close")
    assert reopened.wait(15) == 0 and report["ready"]
    assert marker.exists()


def _duplicate_entry():
    # 真实 main.py + Qt guard，仅替换测试实例名字：offscreen 默认按 PID 隔离。
    from plugins.qt_frontend.utils import single_instance
    original = single_instance.SingleInstanceGuard
    name = sys.argv[2]

    class IsolatedGuard(original):
        def __init__(self, _):
            super().__init__(name)

    if sys.argv[1] == "--duplicate-rejected":
        class RejectedGuard(IsolatedGuard):
            def try_lock(self):
                return False

            def request_show_window(self):
                Path(os.environ["DRIFOX_TEST_REJECTED"]).touch()

        single_instance.SingleInstanceGuard = RejectedGuard
    else:
        single_instance.SingleInstanceGuard = IsolatedGuard

    def audit(event, args):
        if event == "subprocess.Popen" and "--backend-worker" in args[1]:
            raise AssertionError("被拒绝的重复启动不应派生执行进程")

    sys.addaudithook(audit)
    sys.argv = [str(Path.cwd() / "main.py")]
    import main

    main.main()


def test_actual_duplicate_desktop_entry_forwards_without_worker(tmp_path, qapp):
    import json
    from uuid import uuid4
    from plugins.qt_frontend.utils.single_instance import SingleInstanceGuard

    data = tmp_path / "duplicate"
    data.mkdir()
    (data / "app.config").write_text(
        json.dumps({"General": {"EnableSingleInstance": True}}), encoding="utf-8"
    )
    guard = SingleInstanceGuard(f"Drifox-test-{uuid4().hex}")
    received = []
    try:
        assert guard.try_lock()
        if guard._server is None or not guard._server.isListening():
            pytest.skip("当前运行环境不允许 QLocalServer 监听")
        guard.show_requested.connect(lambda: received.append(True))
        env = dict(os.environ, DRIFOX_DATA_DIR=str(data), HOME=str(tmp_path), QT_QPA_PLATFORM="offscreen")
        log = tmp_path / "duplicate.log"
        with log.open("w", encoding="utf-8") as stream:
            proc = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "--duplicate-entry", guard._app_name],
                env=env, stdout=stream, stderr=stream, cwd=Path(__file__).resolve().parents[2],
            )
            try:
                deadline = time.monotonic() + 20
                while proc.poll() is None and time.monotonic() < deadline:
                    qapp.processEvents()
                    time.sleep(0.02)
                assert proc.poll() == 0, log.read_text(encoding="utf-8", errors="replace")[-4000:]
                qapp.processEvents()
                assert received
                assert not (data / "sessions.db").exists()
                assert not data.with_name(f".{data.name}.backend-writers").exists()
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(10)
    finally:
        guard.cleanup()


def test_rejected_main_entry_never_spawns_backend(tmp_path):
    import json
    from uuid import uuid4

    data = tmp_path / "data"
    data.mkdir()
    (data / "app.config").write_text(
        json.dumps({"General": {"EnableSingleInstance": True}}), encoding="utf-8"
    )
    notified = tmp_path / "notified"
    env = dict(
        os.environ, DRIFOX_DATA_DIR=str(data), HOME=str(tmp_path), QT_QPA_PLATFORM="offscreen",
        DRIFOX_TEST_REJECTED=str(notified),
    )
    result = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--duplicate-rejected", uuid4().hex],
        env=env, capture_output=True, cwd=Path(__file__).resolve().parents[2], timeout=20,
    )
    assert not result.returncode, result.stderr.decode(errors="replace")[-4000:]
    assert notified.exists()
    assert not (data / "sessions.db").exists()
    assert not data.with_name(f".{data.name}.backend-writers").exists()


if __name__ == "__main__":
    if sys.argv[1] in ("--duplicate-entry", "--duplicate-rejected"):
        _duplicate_entry()
    else:
        _host()
