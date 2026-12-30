"""应用进程的双向请求、应答和单向通知。复用独立服务的限长 JSON 帧。"""

import itertools
import socket
import threading
from concurrent.futures import Future

from .loaders._service_worker import encode, receive

_ERRORS = {cls.__name__: cls for cls in (ValueError, KeyError, TypeError, PermissionError, LookupError, RuntimeError)}


class DuplexChannel:
    def __init__(self, sock, handler, disconnected, *, post, default=None, limit=4 * 1024 * 1024):
        self.post = post
        self.default = default
        self.limit = limit
        self.socket = sock
        self.handler = handler
        self.disconnected = disconnected
        self.pending = {}
        self.sequence = itertools.count(1)
        self.closed = threading.Event()
        self.lock = threading.Lock()
        self.writing = threading.Lock()

    def start(self):
        threading.Thread(target=self._read, name="zero-duplex-reader", daemon=True).start()

    def close(self):
        with self.lock:
            if self.closed.is_set():
                return
            self.closed.set()
            pending, self.pending = self.pending, {}
        try:
            self.socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.socket.close()
        for future in pending.values():
            future.set_exception(ConnectionError("进程连接已断开"))
        self.post(self.disconnected)

    def send(self, **frame):
        raw = encode(frame, default=self.default, limit=self.limit)
        with self.writing:
            self.socket.sendall(raw)

    def call(self, operation, *, timeout=30, **data):
        request = next(self.sequence)
        future = Future()
        with self.lock:
            if self.closed.is_set():
                raise ConnectionError("进程连接已断开")
            self.pending[request] = future
        try:
            self.send(request=request, op=operation, data=data)
            return future.result(timeout)
        except TimeoutError:
            raise TimeoutError(f"等待操作 {operation} 超时") from None
        finally:
            with self.lock:
                self.pending.pop(request, None)

    def _read(self):
        try:
            while not self.closed.is_set():
                frame = receive(self.socket, limit=self.limit)
                if "reply" not in frame:
                    self.post(lambda packet=frame: self._deliver(packet))
                    continue
                with self.lock:
                    future = self.pending.pop(frame["reply"], None)
                if future is not None:
                    if error := frame.get("error"):
                        future.set_exception(_ERRORS.get(error, RuntimeError)(frame["message"]))
                    else:
                        future.set_result(frame["result"])
        except (OSError, ValueError, EOFError):
            pass
        finally:
            self.close()

    def _deliver(self, frame):
        if self.closed.is_set():
            return
        request = frame.get("request")
        try:
            result = self.handler(frame["op"], **frame["data"])
            if request:
                self.send(reply=request, result=result)
        except Exception as exc:
            if not request:
                raise
            self.send(reply=request, error=type(exc).__name__, message=str(exc))
