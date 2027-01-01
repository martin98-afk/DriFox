"""离屏验证重复启动与窗口唤起。每个用例使用独立实例名。"""

from uuid import uuid4

import pytest
from PyQt5.QtNetwork import QLocalSocket

from plugins.qt_frontend.utils import single_instance
from plugins.qt_frontend.utils.single_instance import SingleInstanceGuard


@pytest.fixture
def instances(qapp, monkeypatch):
    guards = []
    monkeypatch.setattr(single_instance, "_CURRENT_GUARD", None)

    def create(name):
        guard = SingleInstanceGuard(name)
        guards.append(guard)
        return guard

    yield create
    for guard in reversed(guards):
        guard.cleanup()


def test_long_instance_names_keep_exactly_one_listener_and_forward(instances, qtbot):
    prefix = "DriFox-test-" + uuid4().hex + "测试" * 50
    for suffix in ("甲", "乙"):
        primary, duplicate = instances(prefix + suffix), instances(prefix + suffix)
        assert primary.try_lock()
        assert primary._server is not None and primary._server.isListening()
        assert not duplicate.try_lock()
        delivered = []
        primary.show_requested.connect(lambda: delivered.append(True))
        duplicate.request_show_window()
        duplicate.cleanup()
        qtbot.waitUntil(lambda: len(delivered) == 1)
        assert primary._server.isListening()


def test_primary_keeps_lock_while_local_server_is_starting(instances, monkeypatch):
    name = "df" + uuid4().hex[:12]
    primary, duplicate = instances(name), instances(name)
    other = []
    listen = primary._start_local_server

    def before_listen():
        other.append(duplicate.try_lock())
        listen()

    monkeypatch.setattr(primary, "_start_local_server", before_listen)
    assert primary.try_lock()
    assert other == [False]
    assert single_instance._CURRENT_GUARD is primary
    assert primary.try_lock()
    assert len(other) == 1
    duplicate.cleanup()
    single_instance.release_current_lock()
    primary.cleanup()
    assert duplicate.try_lock()
    assert not instances(name).try_lock()


def test_missing_ipc_listener_does_not_create_two_backends(instances, monkeypatch):
    name = "df" + uuid4().hex[:12]
    primary, duplicate = instances(name), instances(name)
    monkeypatch.setattr(primary, "_start_local_server", lambda: None)
    assert primary.try_lock()
    assert not duplicate.try_lock()
    primary.cleanup()
    assert duplicate.try_lock()


def test_window_activation_reads_fragments_without_blocking_qt(instances, qtbot, monkeypatch):
    primary = instances("df" + uuid4().hex[:12])
    assert primary.try_lock()
    server = primary._server
    assert server is not None and server.isListening()
    delivered = []
    waits = []
    primary.show_requested.connect(lambda: delivered.append(True))
    monkeypatch.setattr(QLocalSocket, "waitForReadyRead", lambda self, ms: waits.append(ms) or False)
    first, second = QLocalSocket(), QLocalSocket()
    try:
        first.connectToServer(server.serverName())
        assert first.waitForConnected(500)
        first.write(b"sh")
        first.flush()
        qtbot.waitUntil(lambda: bool(server.findChildren(QLocalSocket)) or bool(waits))
        assert not waits
        assert not delivered
        # 一个尚未写完的请求不能阻止另一位来访者立刻唤起窗口。
        second.connectToServer(server.serverName())
        assert second.waitForConnected(500)
        second.write(b"show")
        second.flush()
        qtbot.waitUntil(lambda: len(delivered) == 1)
        first.write(b"ow")
        first.flush()
        qtbot.waitUntil(lambda: len(delivered) == 2)
        qtbot.waitUntil(lambda: not server.findChildren(QLocalSocket))
        assert not waits
    finally:
        first.abort()
        second.abort()


def test_old_and_new_versions_share_normal_window_notifications(instances, qtbot):
    from PyQt5.QtCore import QSharedMemory
    from PyQt5.QtNetwork import QLocalServer

    name = "df" + uuid4().hex[:12]
    key = f"{name}_SingleInstance"
    channel = f"{name}_SingleInstanceServer"
    legacy = QSharedMemory(key)
    server = QLocalServer()
    assert legacy.create(1)
    sockets = []
    try:
        assert server.listen(channel)
        duplicate = instances(name)
        assert not duplicate.try_lock()
        duplicate.request_show_window()
        duplicate.cleanup()

        def received_show():
            while server.hasPendingConnections():
                sockets.append(server.nextPendingConnection())
            return any(bytes(sock.peek(4)) == b"show" for sock in sockets if sock is not None)

        qtbot.waitUntil(received_show)
    finally:
        server.close()
        legacy.detach()

    primary = instances(name)
    assert primary.try_lock()
    requests = []
    primary.show_requested.connect(lambda: requests.append(True))
    old_client = QLocalSocket()
    assert legacy.attach()
    try:
        old_client.connectToServer(channel)
        assert old_client.waitForConnected(500)
        old_client.write(b"show")
        old_client.flush()
        qtbot.waitUntil(lambda: len(requests) == 1)
    finally:
        old_client.abort()
        legacy.detach()


def test_parallel_processes_elect_one_instance_and_recover_after_abrupt_exit(instances, qtbot, tmp_path):
    import subprocess
    import sys

    name = "df" + uuid4().hex[:12]
    worker = """
import os, sys, time
from pathlib import Path
from PyQt5.QtCore import QCoreApplication
from plugins.qt_frontend.utils.single_instance import SingleInstanceGuard

app = QCoreApplication([])
root, name, rank = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
guard = SingleInstanceGuard(name)

def wait_for(flag):
    end = time.monotonic() + 15
    while not (root / flag).exists():
        if time.monotonic() > end:
            os._exit(2)
        time.sleep(0.005)

(root / ("ready-" + rank)).touch()
wait_for("start")
won = guard.try_lock()
(root / ("result-" + rank + "-" + str(int(won)))).touch()
wait_for("exit")
os._exit(0)
"""
    workers = []
    try:
        for i in range(3):
            workers.append(subprocess.Popen([sys.executable, "-c", worker, str(tmp_path), name, str(i)]))
        qtbot.waitUntil(lambda: len(list(tmp_path.glob("ready-*"))) == 3, timeout=10000)
        (tmp_path / "start").touch()
        qtbot.waitUntil(lambda: len(list(tmp_path.glob("result-*"))) == 3, timeout=10000)
        assert len(list(tmp_path.glob("result-*-1"))) == 1
        assert not instances(name).try_lock()
    finally:
        (tmp_path / "start").touch(exist_ok=True)
        (tmp_path / "exit").touch()
        for proc in workers:
            proc.wait(timeout=20)
    assert all(proc.returncode == 0 for proc in workers)
    # 子进程未调用 cleanup。后续进程仍可持锁，并且能重新监听同名通知通道。
    restarted = instances(name)
    assert restarted.try_lock()
    assert restarted._server is not None and restarted._server.isListening()
    assert not instances(name).try_lock()
