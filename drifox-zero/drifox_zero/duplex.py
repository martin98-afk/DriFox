"""应用进程的双向请求、应答和单向通知。复用独立服务的限长 JSON 帧。"""

import heapq
import itertools
import queue
import socket
import threading
import time
from collections import deque
from concurrent.futures import Future

from .loaders._service_worker import encode, receive

_ERRORS = {cls.__name__: cls for cls in (ValueError, KeyError, TypeError, PermissionError, LookupError, RuntimeError)}


class _Reply(queue.SimpleQueue):
    """同步调用只有一个等待者。先发布结果再唤醒，不分配 Future 的锁和回调表。"""

    outcome = None

    def set_result(self, value):
        self.outcome = value, None
        self.put(None)

    def set_exception(self, error):
        self.outcome = None, error
        self.put(None)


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
        self.writing = threading.Condition(threading.RLock())
        self.outbox = deque()
        self.writer = threading.Thread(target=self._write, name="zero-duplex-writer", daemon=True)
        self.measuring = threading.RLock()
        self.incoming, self._notifications = deque(), deque()
        self._wake = None
        self._timeouts = threading.Condition(self.lock)
        self._deadlines = []
        self._timer = None
        self._metrics = {}
        self.owner = threading.current_thread()
        self.owner_call_observer = None
        self.reader = threading.Thread(target=self._read, name="zero-duplex-reader", daemon=True)

    def start(self):
        self.writer.start()
        self.reader.start()

    def join(self):
        for thread in (self.reader, self.writer, self._timer):
            if thread and thread.is_alive() and thread is not threading.current_thread():
                thread.join(timeout=2)

    def close(self):
        with self.lock:
            if self.closed.is_set():
                return
            self.closed.set()
            pending, self.pending = self.pending, {}
            self.incoming, self._notifications = deque(), deque()
            self._deadlines.clear()
            self._timeouts.notify()
        with self.writing:
            self.outbox.clear()
            self.writing.notify()
        try:
            self.socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.socket.close()
        for future in pending.values():
            future.set_exception(ConnectionError("进程连接已断开"))
        self.post(self.disconnected)

    def send(self, **frame):
        # References 已按值打包。交接后发送者不再改动帧，锁内不得编码、写 socket 或等待空位。
        with self.writing:
            if self.closed.is_set():
                raise ConnectionError("进程连接已断开")
            if len(self.outbox) < 256:
                self.outbox.append(frame)
                self.writing.notify()
                return
        self._record("overflows", 1)
        if "request" not in frame:
            # 通知和应答无法重试。使对端感知断线，避免只丢撤销/状态帧后继续使用旧视图。
            self.socket.shutdown(socket.SHUT_RDWR)
        raise BlockingIOError("进程发送队列已满")

    def _write(self):
        try:
            while True:
                with self.writing:
                    while not self.outbox:
                        if self.closed.is_set():
                            return
                        self.writing.wait()
                    frame = self.outbox.popleft()
                self._write_frame(frame)
                del frame
        except OSError:
            pass
        finally:
            self.close()

    def _write_frame(self, frame):
        request = frame.get("request")
        if request is not None:
            with self.lock:
                if request not in self.pending:
                    return
        try:
            raw = encode(frame, default=self.default, limit=self.limit)
        except Exception as exc:
            if request is not None:
                with self.lock:
                    future = self.pending.pop(request, None)
                if future is not None:
                    future.set_exception(exc.with_traceback(None))
                return
            if "reply" not in frame:
                raise
            raw = encode(dict(reply=frame["reply"], error="ValueError", message=str(exc)), limit=self.limit)
        if request is not None:
            # 编码期间也可能超时，尚未开始写的命令不应在调用方放弃后才执行。
            with self.lock:
                if request not in self.pending:
                    return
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

    def _track(self, future):
        with self.lock:
            if self.closed.is_set():
                raise ConnectionError("进程连接已断开")
            request = next(self.sequence)
            self.pending[request] = future
            return request

    def _expire(self):
        # 每条通道共享一个计时线程。堆里只放编号和操作名，完成通知在锁外投递。
        while True:
            with self._timeouts:
                if self.closed.is_set():
                    return
                if not self._deadlines:
                    self._timeouts.wait()
                    continue
                when, request, operation = self._deadlines[0]
                if request in self.pending and (delay := when - time.monotonic()) > 0:
                    self._timeouts.wait(min(delay, threading.TIMEOUT_MAX))
                    continue
                heapq.heappop(self._deadlines)
                future = self.pending.pop(request, None)
            if future is not None:
                future.set_exception(TimeoutError(f"等待操作 {operation} 超时"))
                del future

    def _schedule(self, request, operation, timeout):
        with self._timeouts:
            if request not in self.pending or timeout is None:
                return
            deadline = (time.monotonic() + timeout, request, operation)
            heapq.heappush(self._deadlines, deadline)
            if self._timer is None:
                timer = threading.Thread(target=self._expire, name="zero-duplex-timeout", daemon=True)
                timer.start()
                self._timer = timer
            elif self._deadlines[0] is deadline:
                self._timeouts.notify()

    def submit(self, operation, done, *, timeout=30, **data):
        # 和同步调用共用发送队列，避免取消、切换会话等后续命令越过本次提交。
        future = Future()
        started = time.monotonic()

        def deliver(result):
            self._record("async_seconds", time.monotonic() - started)
            self.post(lambda: done(result))

        future.add_done_callback(deliver)
        request = self._track(future)
        self._record("async_calls", 1)
        try:
            self.send(request=request, op=operation, data=data)
            self._schedule(request, operation, timeout)
        except Exception as exc:
            with self.lock:
                pending = self.pending.pop(request, None)
            if pending is not None:
                pending.set_exception(exc)
        return request

    def call(self, operation, *, timeout=30, **data):
        reply = _Reply()
        started = time.monotonic()
        self._record("calls", 1)
        request = self._track(reply)
        # 只有主线程会在等待回复时派发对端请求。每层嵌套独立唤醒，普通派发不能取走唤醒信号。
        owner = threading.current_thread() is self.owner
        previous = self._wake if owner else None
        if owner:
            self._wake = reply
        try:
            self.send(request=request, op=operation, data=data)
            deadline = time.monotonic() + timeout if timeout is not None else None
            while (outcome := reply.outcome) is None:
                remaining = deadline - time.monotonic() if deadline is not None else None
                if remaining is not None and remaining <= 0:
                    raise TimeoutError
                if owner and self.incoming:
                    self._dispatch_request()
                else:
                    reply.get(timeout=remaining)
            value, error = outcome
            if error is not None:
                raise error
            return value
        except TimeoutError, queue.Empty:
            raise TimeoutError(f"等待操作 {operation} 超时") from None
        finally:
            elapsed = time.monotonic() - started
            self._record("wait_seconds", elapsed)
            if owner:
                self._wake = previous
                self._record("owner_wait_seconds", elapsed)
            with self.lock:
                self.pending.pop(request, None)
            if owner and (observe := self.owner_call_observer) is not None:
                try:
                    observe(operation, elapsed)
                except Exception:
                    # 诊断失败也不能改变业务应答，或覆盖真正的调用异常。
                    self._record("observer_errors", 1)

    def _read(self):
        try:
            while not self.closed.is_set():
                # 在下一次阻塞读取前释放上一帧及 Future，空闲时不保留大回复。
                self._accept(receive(self.socket, limit=self.limit))
        except OSError, ValueError, EOFError:
            pass
        finally:
            self.close()

    def _accept(self, frame):
        if "reply" not in frame:
            # 事件循环只持有派发方法。关闭时换掉队列，即使已停止派发也能释放消息。
            request = frame.get("request")
            inbox = self.incoming if request else self._notifications
            if self.closed.is_set():
                return
            inbox.append(frame)
            if request and (wake := self._wake) is not None:
                wake.put(None)
            self.post(self._dispatch_request if request else self._dispatch_notification)
            return
        with self.lock:
            future = self.pending.pop(frame["reply"], None)
            # 长超时请求排在堆顶时，限制后续已完成请求积累的失效条目。
            if len(self._deadlines) > 2 * len(self.pending) + 32:
                self._deadlines = [entry for entry in self._deadlines if entry[1] in self.pending]
                heapq.heapify(self._deadlines)
        if future is None:
            return
        error = frame.get("error")
        if not error and "result" in frame:
            future.set_result(frame["result"])
        elif isinstance(error, str) and "message" in frame:
            future.set_exception(_ERRORS.get(error, RuntimeError)(frame["message"]))
        else:
            future.set_exception(ValueError("进程应答不完整"))

    def _dispatch_request(self):
        self._deliver(self.incoming)

    def _dispatch_notification(self):
        self._deliver(self._notifications)

    def _deliver(self, inbox):
        if self.closed.is_set():
            return
        try:
            frame = inbox.popleft()
        except IndexError:
            return
        request = frame.get("request")
        try:
            result = self.handler(frame["op"], **frame["data"])
            if request and not self.closed.is_set():
                self.send(reply=request, result=result)
        except Exception as exc:
            if not request:
                raise
            if self.closed.is_set():
                return
            error = next((cls.__name__ for cls in type(exc).__mro__ if cls.__name__ in _ERRORS), "RuntimeError")
            self.send(reply=request, error=error, message=str(exc))
