"""应用进程的双向请求、应答和单向通知。复用独立服务的限长 JSON 帧。"""

import itertools
import queue
import time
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
        self.local = threading.local()
        self.waiters = {}
        self.owner = threading.current_thread()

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
        # 只允许在所属线程内嵌套执行当前请求的回调，不泵送无关 UI 事件。
        inbox = queue.Queue() if threading.current_thread() is self.owner else None
        with self.lock:
            if self.closed.is_set():
                raise ConnectionError("进程连接已断开")
            self.pending[request] = future
            if inbox is not None:
                self.waiters[request] = inbox
                future.add_done_callback(lambda _: inbox.put(None))
        try:
            self.send(request=request, parent=getattr(self.local, "parent", None), op=operation, data=data)
            if inbox is None:
                return future.result(timeout)
            deadline = time.monotonic() + timeout
            while not future.done():
                try:
                    frame = inbox.get(timeout=max(0, deadline - time.monotonic()))
                except queue.Empty:
                    raise TimeoutError from None
                if frame is not None:
                    self._deliver(frame)
            return future.result()
        except TimeoutError:
            raise TimeoutError(f"等待操作 {operation} 超时") from None
        finally:
            with self.lock:
                self.pending.pop(request, None)
                self.waiters.pop(request, None)

    def _read(self):
        try:
            while not self.closed.is_set():
                frame = receive(self.socket, limit=self.limit)
                if "reply" not in frame:
                    with self.lock:
                        inbox = self.waiters.get(frame.get("parent"))
                    if inbox is not None:
                        inbox.put(frame)
                    else:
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
        previous = getattr(self.local, "parent", None)
        self.local.parent = request
        try:
            result = self.handler(frame["op"], **frame["data"])
            if request:
                self.send(reply=request, result=result)
        except Exception as exc:
            if not request:
                raise
            self.send(reply=request, error=type(exc).__name__, message=str(exc))
        finally:
            self.local.parent = previous
