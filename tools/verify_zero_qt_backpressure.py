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


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--application-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--pause-ms", type=int, default=500)
    args = parser.parse_args()
    print(json.dumps(measure(args.application_root, args.pause_ms)))
