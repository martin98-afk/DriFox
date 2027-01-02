"""从仓库根执行 python -m pytest -q -s tests/perf/test_frontend_contract_stress.py。

每轮独立 HOME、数据目录和离屏 Qt 进程。统计最近秩分位数，排除启动及建会话。
查询批量连续提交，回执耗时包含排队。切换为串行同步命令，计至信号和当前会话一致，
不含绘制。10 ms 心跳覆盖查询与切换。比较时须保持机器负载、版本和样本数一致。
"""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from tools.eol_guard import write_text_keep_eol

ROOT = Path(__file__).resolve().parents[2]
pytestmark = [pytest.mark.perf, pytest.mark.stress]


# 由 Python 启动时加载，覆盖探针及其派生的真实 Worker。
OFFLINE = """
import ipaddress
import socket
import sys


def guard(event, args):
    if event in ("socket.connect", "socket.sendto", "socket.bind"):
        if args[0].family not in (socket.AF_INET, socket.AF_INET6):
            return
        host = args[1][0]
    elif event in ("socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"):
        host = args[0]
    else:
        return
    if isinstance(host, bytes):
        host = host.decode("ascii")
    if host in ("localhost", None):
        return
    try:
        if ipaddress.ip_address(host).is_loopback:
            return
    except ValueError:
        pass
    raise PermissionError("offline frontend stress")


sys.addaudithook(guard)
sys.frontend_stress_offline = True
"""


def probe(tmp_path, script, *args):
    write_text_keep_eol(tmp_path / "sitecustomize.py", OFFLINE)
    env = dict(
        os.environ,
        PYTHONPATH=os.pathsep.join(
            [str(tmp_path), str(ROOT), str(ROOT / "drifox-zero"), str(ROOT / "fox-runtime/src")]
        ),
        HOME=str(tmp_path),
        USERPROFILE=str(tmp_path),
        DRIFOX_DATA_DIR=str(tmp_path / "data"),
        QT_QPA_PLATFORM="offscreen",
        DRIFOX_NO_CODEBUDDY_REFRESH="1",
        DRIFOX_NO_CODEX_RESET_FEED="1",
        DRIFOX_SERVO_SWEEP="0",
    )
    result = subprocess.run(
        [sys.executable, "-u", script, *args],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=150,
    )
    assert result.returncode == 0, result.stdout[-5000:]
    line = result.stdout.strip().splitlines()[-1]
    print(line)
    return json.loads(line)


def test_qt_slow_reader(tmp_path):
    report = probe(tmp_path, "tools/verify_zero_qt_backpressure.py", "--pause-ms", "500")
    assert report["payload_bytes"] == 2 * 1024**2
    assert report["submit_ms"] < report["pause_ms"] / 2
    assert report["max_gap_ms"] < report["pause_ms"] / 2
    assert report["ticks"] >= 10


def test_qt_notification_fairness(tmp_path):
    report = probe(tmp_path, "tools/verify_zero_qt_backpressure.py", "--flood", "2048")
    assert report["inbox"] and report["count"] == 2048
    assert report["ahead"] == 1
    assert report["marker_ms"] < report["drain_ms"]


def test_worker_frontend_contract(tmp_path):
    report = probe(tmp_path, __file__, "--worker-probe")
    assert report["sessions"] == 64 and report["switches"] == 128
    assert report["queries"] == 256 and report["sync_query_calls"] == 0


def worker_probe():
    if not getattr(sys, "frontend_stress_offline", False) or not __debug__:
        raise RuntimeError("请通过 pytest 隔离入口执行")
    from math import ceil
    from time import perf_counter as clock

    from drifox_zero import configure

    configure(ROOT, mode="desktop")
    from drifox_zero.process_pool import start_process
    from plugins.backend_host.dependencies import bind_desktop, dispatch
    from plugins.backend_host.desktop_ipc import DesktopInbox
    from plugins.qt_frontend.dispatch import install_dispatcher
    from plugins.qt_frontend.session_client import SessionClient
    from PyQt5.QtCore import QT_VERSION_STR, Qt, QTimer
    from PyQt5.QtWidgets import QApplication

    def summary(samples):
        values = sorted(samples)
        return {
            key: round(values[ceil(len(values) * p) - 1] * 1000, 4)
            for key, p in (("p50", 0.5), ("p95", 0.95), ("max", 1))
        }

    app = QApplication([])
    assert app.platformName() == "offscreen"
    install_dispatcher()
    bind_desktop()
    inbox = DesktopInbox(dispatch.post)
    hub = start_process(entry="main.py", flag="--backend-worker", post=inbox.post, parallel=True)
    client = None
    try:
        assert dispatch.wait_for(lambda: hub.ready or hub.stopped.is_set(), 60000) and hub.ready
        client = SessionClient("stress", None)

        created, changed, ids = [], [], []
        client.session_created.connect(created.append)
        client.session_changed.connect(changed.append)
        client.initialize(workdir=os.environ["HOME"])
        client.add_input_history("synthetic-history", [])
        assert dispatch.wait_for(lambda: bool(created), 5000)
        assert created == [client.get_current_session().session_id]
        created.clear()
        changed.clear()
        for _ in range(64):
            receipt = []
            client.create_session_async(
                lambda value, error, target=receipt: target.append((value, error)), trigger_hook=False
            )
            assert dispatch.wait_for(lambda: bool(receipt), 5000)
            ((session, error),) = receipt
            assert error is None, error
            ids.append(session.session_id)
        assert dispatch.wait_for(lambda: len(created) >= len(ids), 5000)
        assert created == ids and len(set(ids)) == 64, (len(created), len(set(ids)), created[:2], ids[:2])
        members = client.session_manager.get_session_ids()
        # 默认 LRU 保留 32 个会话，核对真实成员列表，禁止按创建序号猜下标。
        active = ids[-32:]
        positions = {sid: members.index(sid) for sid in active}
        ticks = [clock()]
        timer = QTimer()
        timer.setTimerType(Qt.PreciseTimer)
        timer.timeout.connect(lambda: ticks.append(clock()))
        timer.start(10)
        sync, submit, latency, replies = [], [], [], []
        hub.channel.owner_call_observer = lambda op, elapsed: sync.append(op)
        for i in range(256):
            start = clock()

            def settled(value, error, index=i, sent=start):
                latency.append(clock() - sent)
                replies.append((index, error, value, dispatch.is_owner_thread()))

            client.get_input_history_async(settled)
            submit.append(clock() - start)
        assert not replies
        assert dispatch.wait_for(lambda: len(replies) >= 256, 15000)
        hub.channel.owner_call_observer = None
        assert not sync, sync
        assert sorted(row[0] for row in replies) == list(range(256))
        assert all(
            not err and owner and value and value[0]["text"] == "synthetic-history" for _, err, value, owner in replies
        ), replies[:1]
        switches = []
        order = active * 4
        for index, sid in enumerate(order):
            start = clock()
            assert client.switch_session(positions[sid], expected_session_id=sid)
            assert dispatch.wait_for(lambda: len(changed) > index, 5000)
            assert client.selected_session_id == sid == client.get_current_session().session_id
            switches.append(clock() - start)
        timer.stop()
        assert created == ids and len(replies) == 256
        assert changed == order
        assert len(ticks) > 1
        ticks.append(clock())
        report = dict(
            python=sys.version.split()[0],
            qt=QT_VERSION_STR,
            sessions=len(ids),
            active=len(active),
            switches=len(changed),
            queries=len(replies),
            sync_query_calls=len(sync),
            query_submit_ms=summary(submit),
            query_receipt_ms=summary(latency),
            switch_confirmed_ms=summary(switches),
            heartbeat_gap_ms=summary([b - a for a, b in zip(ticks, ticks[1:])]),
        )
    finally:
        try:
            if client is not None:
                client.cleanup()
        finally:
            hub.close()
            inbox.close()
    print(json.dumps(report))


if __name__ == "__main__" and sys.argv[1:] == ["--worker-probe"]:
    worker_probe()
