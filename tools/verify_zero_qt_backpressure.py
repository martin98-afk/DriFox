"""用真实 socket 和 Qt 心跳检查对端暂停读取时的主线程延迟。每个版本单独运行。"""

import argparse
import json
import socket
import sys
import threading
import time
from pathlib import Path


def measure(application_root: Path, pause_ms: int):
    from PyQt5.QtCore import QCoreApplication, QObject, Qt, QTimer, pyqtSignal

    sys.path.insert(0, str(application_root / "drifox-zero"))
    from drifox_zero.duplex import DuplexChannel
    from drifox_zero.loaders._service_worker import encode, receive

    class Dispatcher(QObject):
        post = pyqtSignal(object)

    app = QCoreApplication([])
    dispatcher = Dispatcher()
    dispatcher.post.connect(lambda callback: callback(), Qt.QueuedConnection)
    sock, peer = socket.socketpair()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
    peer.settimeout(5)
    channel = DuplexChannel(sock, lambda op: None, lambda: None, post=dispatcher.post.emit)
    channel.start()
    sending = threading.Event()
    payload = "x" * (2 * 1024 * 1024)
    ticks, completed, costs = [], [], []

    def delayed_peer():
        with peer:
            if not sending.wait(3):
                return
            time.sleep(pause_ms / 1000)
            request = receive(peer)
            peer.sendall(encode(dict(reply=request["request"], result=len(request["data"]["text"]))))

    def done(future):
        completed.append(future)
        QTimer.singleShot(100, app.quit)

    def send():
        start = time.monotonic()
        sending.set()
        channel.submit("write", done, text=payload)
        costs.append((time.monotonic() - start) * 1000)

    thread = threading.Thread(target=delayed_peer, daemon=True)
    thread.start()
    timer = QTimer()
    timer.setTimerType(Qt.PreciseTimer)
    timer.timeout.connect(lambda: ticks.append(time.monotonic()))
    timer.start(20)
    QTimer.singleShot(110, send)
    QTimer.singleShot(6000 + pause_ms, app.quit)
    try:
        app.exec()
        assert len(completed) == 1 and completed[0].result() == len(payload)
        return {
            "pause_ms": pause_ms,
            "payload_bytes": len(payload),
            "submit_ms": round(costs[0], 3),
            "max_gap_ms": round(max(b - a for a, b in zip(ticks, ticks[1:])) * 1000, 3),
            "ticks": len(ticks),
        }
    finally:
        channel.close()
        channel.join()
        thread.join(timeout=3)


def flood(application_root: Path, count: int):
    """先收齐通知，再投递一个普通 Qt 事件，测量积压时的排队时间和全部处理耗时。"""
    from PyQt5.QtCore import QCoreApplication, QObject, Qt, QTimer, pyqtSignal

    sys.path[:0] = [str(application_root / "drifox-zero"), str(application_root)]
    from drifox_zero.duplex import DuplexChannel
    from drifox_zero.loaders._service_worker import encode

    class Dispatcher(QObject):
        post = pyqtSignal(object)

    app = QCoreApplication([])
    dispatcher = Dispatcher()
    dispatcher.post.connect(lambda callback: callback(), Qt.QueuedConnection)
    post = dispatcher.post.emit
    inbox = None
    if (application_root / "plugins/backend_host/desktop_ipc.py").is_file():
        from plugins.backend_host.desktop_ipc import DesktopInbox

        inbox = DesktopInbox(post)
        post = inbox.post

    sock, peer = socket.socketpair()
    ready = threading.Event()
    queued = 0
    received, marker, ticks = [], [], []

    def enqueue(callback):
        nonlocal queued
        post(callback)
        queued += 1
        if queued == count:
            ready.set()

    def handle(op, index):
        # 每条模拟 100 微秒前台处理工作。只比较排队策略。
        until = time.perf_counter() + 0.0001
        while time.perf_counter() < until:
            pass
        received.append(index)
        if len(received) == count:
            ticks.append(time.perf_counter())
            QTimer.singleShot(0, app.quit)

    channel = DuplexChannel(sock, handle, lambda: None, post=enqueue)
    channel.start()
    try:
        peer.settimeout(5)
        peer.sendall(b"".join(encode(dict(op="notify", data=dict(index=i))) for i in range(count)))
        if not ready.wait(5):
            raise TimeoutError("通知未收齐")
        timer = QTimer()
        timer.setTimerType(Qt.PreciseTimer)
        timer.timeout.connect(lambda: ticks.append(time.perf_counter()))
        QTimer.singleShot(10000, app.quit)
        dispatcher.post.emit(lambda: marker.append((time.perf_counter(), len(received))))
        timer.start(20)
        ticks.append(time.perf_counter())
        app.exec()
        assert received == list(range(count)) and len(marker) == 1
        return dict(
            inbox=inbox is not None,
            count=count,
            ahead=marker[0][1],
            marker_ms=round((marker[0][0] - ticks[0]) * 1000, 3),
            drain_ms=round((ticks[-1] - ticks[0]) * 1000, 3),
            longest_ms=round(max(b - a for a, b in zip(ticks, ticks[1:])) * 1000, 3),
        )
    finally:
        if inbox:
            inbox.close()
        peer.close()
        channel.close()
        channel.join()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--application-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--pause-ms", type=int, default=500)
    parser.add_argument("--flood", type=int, default=0, help="预先积压指定条数的通知，测量普通 Qt 事件延迟")
    args = parser.parse_args()
    if not 0 <= args.flood <= 50000:
        parser.error("--flood 取值范围为 0 到 50000")
    result = flood(args.application_root, args.flood) if args.flood else measure(args.application_root, args.pause_ms)
    print(json.dumps(result))
