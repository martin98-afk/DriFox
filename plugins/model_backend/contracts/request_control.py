"""一次模型请求的发送上限、单调时钟截止点及取消信号。上下文只绑定在请求线程上。"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

MAX_SENDS = 6  # 首发 + 最多 5 次重试，鉴权刷新和参数降级也计入发送次数。
REQUEST_TIMEOUT = 600.0
_active: ContextVar[RequestControl | None] = ContextVar("model_request_control", default=None)


class RequestCancelled(Exception):
    """调用方已停止请求。"""


class RequestDeadline(TimeoutError):
    """本次调用（含等待重发）的时间已用尽。"""


class ResponseTimeout(TimeoutError):
    """请求已交付网络，等待响应头超时，无法确认服务端是否已经执行。"""


class UploadTimeout(TimeoutError):
    """传输器确认在写入阶段超时。"""


class TransportHTTPError(RuntimeError):
    """保留非 SDK 通道的状态码和响应头供重试、鉴权刷新及健康上报使用。"""

    def __init__(self, message: str, response: Any):
        super().__init__(message)
        self.response = response
        self.status_code = response.status_code


def current_request() -> RequestControl | None:
    return _active.get()


def proxy_fingerprint() -> int:
    """与 httpx 一样读取进程环境和系统代理。仅比较变化，不保存或记录代理凭据。"""
    from urllib.request import getproxies

    proxies = getproxies()
    return hash(tuple(proxies.get(key) for key in ("http", "https", "all", "no")))


def network_cause(error: BaseException) -> BaseException:
    """OpenAI SDK 把写入、连接、读取超时都包装为同一种异常，保留具体阶段。"""
    import httpx

    cause = error.__cause__
    return cause if isinstance(cause, httpx.TransportError) else error


class RequestControl:
    def __init__(self, cancelled: Callable[[], bool], timeout: float = REQUEST_TIMEOUT, attempts: int = MAX_SENDS):
        parent = current_request()
        # 嵌套上下文摘要共享转向信号，新的主推理请求获得全新信号。
        self.interrupted = parent.interrupted if parent else threading.Event()
        self.cancelled = lambda: self.interrupted.is_set() or cancelled()
        self.deadline = time.monotonic() + timeout
        if parent:
            self.deadline = min(self.deadline, parent.deadline)
        self.limit = min(MAX_SENDS, attempts)
        self.sent = 0
        self.transport_session: Any = None
        self.encoding = ""
        self.file_stats = {"bytes": 0, "reused": 0, "upload_ms": 0.0}
        self.image_stats: dict[str, int | float] = {}
        self.metrics: dict[str, Any] = {}
        self.preparation: dict[str, Any] = {}
        self.started = time.monotonic()
        self.reconnecting = False
        # 本请求已经明确被拒的可选字段。重建请求体时保留降级结果。
        self.unsupported: set[str] = set()
        self.response_started = False
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._socket: socket.socket | None = None
        self._watcher: threading.Thread | None = None

    @contextmanager
    def activate(self) -> Iterator[RequestControl]:
        token = _active.set(self)
        try:
            yield self
        finally:
            _active.reset(token)
            self._stop.set()
            with self._lock:
                self._socket = None

    def remaining(self) -> float:
        if self.cancelled():
            raise RequestCancelled("已停止模型请求")
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise RequestDeadline("模型请求已达到总时间上限")
        return left

    def mark(self, phase: str) -> None:
        self.metrics[phase] = round((time.monotonic() - self.started) * 1000, 1)

    def claim(self) -> None:
        self.remaining()
        if self.sent >= self.limit:
            raise RequestDeadline("模型请求已达到发送次数上限")
        self.sent += 1
        self.started = time.monotonic()
        self.metrics.clear()
        if self.sent == 1:
            self.metrics.update(self.preparation)
        self.response_started = False

    def can_retry(self, error: Exception) -> bool:
        import httpx

        if self.cancelled() or self.sent >= self.limit or time.monotonic() >= self.deadline:
            return False
        if isinstance(error, (RequestCancelled, RequestDeadline, ResponseTimeout)):
            return False
        cause = network_cause(error)
        if isinstance(cause, (UploadTimeout, httpx.WriteTimeout)):
            return self.sent - len(self.unsupported) < 2
        # 读取超时无法判断服务端是否还在生成，仍禁止重发。明确断流（ReadError、
        # RemoteProtocolError）即使已收到 2xx，也交给调用方按瞬态错误重试。
        return not (isinstance(cause, httpx.ReadTimeout) and (cause is not error or self.response_started))

    def remaining_retries(self, error: Exception, attempts_left: int) -> int:
        """通过 can_retry 后，按剩余循环次数和实际发送预算计算界面上的重试上限。"""
        import httpx

        # 参数降级和鉴权重发也会占用次数。写入超时只允许补发一次。
        remaining = min(attempts_left, self.limit - self.sent)
        if isinstance(network_cause(error), (UploadTimeout, httpx.WriteTimeout)):
            return min(remaining, 1)
        return remaining

    @contextmanager
    def blocking_io(self, sock: socket.socket | None, timeout: float | None) -> Iterator[float]:
        """仅在当前同步读写期间持有 socket，不能中断已经归还池的连接。"""
        left = self.remaining()
        if sock is not None:
            with self._lock:
                self.remaining()
                self._socket = sock
            if self._watcher is None:
                self._watcher = threading.Thread(target=self._watch, name="ModelRequestGuard", daemon=True)
                self._watcher.start()
        try:
            yield min(timeout, left) if timeout is not None else left
        finally:
            if sock is not None:
                with self._lock:
                    self._socket = None
            self.remaining()

    def interrupt(self) -> None:
        """只唤醒当前请求持有的同步 I/O，连接归还池后绝不碰它。"""
        self.interrupted.set()
        self._wake_io()

    def _wake_io(self) -> None:
        with self._lock:
            if self._socket is not None:
                try:
                    self._socket.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def _watch(self) -> None:
        while not self._stop.wait(0.1):
            if time.monotonic() < self.deadline and not self.cancelled():
                continue
            self._wake_io()
            return
