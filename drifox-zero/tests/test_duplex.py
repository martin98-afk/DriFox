"""全双工帧的双向并发、失败隔离和关闭。"""

import socket
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from drifox_zero.duplex import DuplexChannel


def test_duplex():
    events = []
    waiting = threading.Event()
    release = threading.Event()

    def server(op):
        if op == "bad":
            raise ValueError("invalid")
        if op == "wait":
            waiting.set()
            release.wait(5)
            return
        backend.send(op="chunk", data={"text": "first"})
        return backend.call("open")

    def client(op, text=None):
        events.append((op, text))
        return True

    a, b = socket.socketpair()
    with ThreadPoolExecutor(max_workers=1) as loop, ThreadPoolExecutor(max_workers=1) as callers:
        frontend = DuplexChannel(a, client, lambda: None, post=lambda callback: callback())
        backend = DuplexChannel(b, server, lambda: None, post=loop.submit)
        frontend.start()
        backend.start()
        try:
            assert frontend.call("run") is True
            assert events == [("chunk", "first"), ("open", None)]
            with pytest.raises(ValueError, match="invalid"):
                frontend.call("bad")
            with pytest.raises(TypeError):
                frontend.call("bad", invalid=object())
            future = callers.submit(frontend.call, "wait")
            assert waiting.wait(3)
            frontend.close()
            with pytest.raises(ConnectionError):
                future.result(3)
            assert not frontend.pending
        finally:
            release.set()
            frontend.close()
            backend.close()
