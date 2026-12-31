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
        # 弱引用清理可在任意分配点发送撤销帧，统计不得再获取请求表的锁。
        self.writing = threading.RLock()
        self.measuring = threading.RLock()
        self.incoming = queue.SimpleQueue()
        self._metrics = {}
        self.owner = threading.current_thread()
        self.reader = threading.Thread(target=self._read, name="zero-duplex-reader", daemon=True)

    def start(self):
        self.reader.start()

    def join(self):
        if self.reader.is_alive() and self.reader is not threading.current_thread():
            self.reader.join(timeout=2)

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
        with self.measuring:
            self._metrics["frames"] = self._metrics.get("frames", 0) + 1
            self._metrics["bytes"] = self._metrics.get("bytes", 0) + len(raw)

    def _record(self, key, amount):
        with self.measuring:
            self._metrics[key] = self._metrics.get(key, 0) + amount

    def metrics(self):
        with self.measuring:
            return dict(self._metrics)

    def submit(self, operation, done, *, timeout=30, **data):
        # 和同步调用共用发送队列，避免取消、切换会话等后续命令越过本次提交。
        request = next(self.sequence)
        future = Future()
        started = time.monotonic()

        def expire():
            with self.lock:
                pending = self.pending.pop(request, None)
            if pending is not None:
                pending.set_exception(TimeoutError(f"等待操作 {operation} 超时"))

        deadline = threading.Timer(timeout, expire)
        deadline.daemon = True

        def deliver(result):
            deadline.cancel()
            self._record("async_seconds", time.monotonic() - started)
            self.post(lambda: done(result))

        future.add_done_callback(deliver)
        with self.lock:
            if self.closed.is_set():
                raise ConnectionError("进程连接已断开")
            self.pending[request] = future
        self._record("async_calls", 1)
        try:
            self.send(request=request, op=operation, data=data)
        except Exception as exc:
            with self.lock:
                pending = self.pending.pop(request, None)
            if pending is not None:
                pending.set_exception(exc)
        else:
            deadline.start()
        return request

    def call(self, operation, *, timeout=30, **data):
        request = next(self.sequence)
        future = Future()
        started = time.monotonic()
        self._record("calls", 1)
        # 两个主线程可能同时调用对方。等待时只派发对端的请求，不运行 UI 和通知队列。
        inbox = self.incoming if threading.current_thread() is self.owner else None
        if inbox is not None:
            future.add_done_callback(lambda _: inbox.put(None))
        with self.lock:
            if self.closed.is_set():
                raise ConnectionError("进程连接已断开")
            self.pending[request] = future
        try:
            self.send(request=request, op=operation, data=data)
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
            elapsed = time.monotonic() - started
            self._record("wait_seconds", elapsed)
            if inbox is not None:
                self._record("owner_wait_seconds", elapsed)
            with self.lock:
                self.pending.pop(request, None)

    def _read(self):
        try:
            while not self.closed.is_set():
                frame = receive(self.socket, limit=self.limit)
                if "reply" not in frame:
                    if frame.get("request"):
                        self.incoming.put(frame)
                        self.post(self._dispatch_request)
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
        except OSError, ValueError, EOFError:
            pass
        finally:
            self.close()

    def _dispatch_request(self):
        try:
            frame = self.incoming.get_nowait()
            while frame is None:
                frame = self.incoming.get_nowait()
        except queue.Empty:
            return
        self._deliver(frame)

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
            error = next((cls.__name__ for cls in type(exc).__mro__ if cls.__name__ in _ERRORS), "RuntimeError")
            self.send(reply=request, error=error, message=str(exc))
