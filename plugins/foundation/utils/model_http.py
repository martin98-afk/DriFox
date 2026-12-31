"""内置模型 HTTP 客户端的定长分块上传、读写取消和剩余时间控制。"""

from __future__ import annotations

import os
import ssl
import time
from collections.abc import Iterator
from contextvars import ContextVar
from typing import Any

import httpcore
import httpx
from loguru import logger

from ..dependencies import request_control

# 仅让模型客户端直连常用本机端点，保留外部服务和重定向的代理配置。
LOCAL_MODEL_MOUNTS = {"all://127.0.0.1": None, "all://localhost": None, "all://[::1]": None}
_BLOCK_SIZE = 16 * 1024
_TAIL_DEADLINE: ContextVar[float | None] = ContextVar("http_tail_deadline", default=None)


class _Upload(httpx.SyncByteStream):
    """可重复迭代，原 Content-Length 不变，不启用 Transfer-Encoding: chunked。"""

    def __init__(self, data: bytes):
        self.data = data

    def __iter__(self) -> Iterator[bytes]:
        control = request_control.current_request()
        if control:
            control.mark("upload_start_ms")
        for start in range(0, len(self.data), _BLOCK_SIZE):
            if control:
                control.remaining()
            yield self.data[start : start + _BLOCK_SIZE]
        if control:
            control.mark("upload_end_ms")


def _prepare_request(request: httpx.Request) -> None:
    control = request_control.current_request()
    if control:
        remaining = control.remaining()
        for name, value in request.extensions.get("timeout", {}).items():
            # 断线后的 TCP / TLS 建连尽快失败，首轮连接、上传和模型思考时间不变。
            limit = remaining
            if name == "connect" and getattr(control, "reconnecting", False):
                limit = min(limit, 10.0)
            request.extensions["timeout"][name] = min(value, limit) if value is not None else limit
    if not isinstance(request.stream, httpx.ByteStream):
        return
    body = request.content
    if control and request.method == "POST" and request.headers.get("content-type", "").startswith("application/json"):
        control.metrics.update(channel="http", full_bytes=len(body))
        encoding = control.encoding
        if not encoding and control.transport_session:
            encoding = control.transport_session.request_encoding(request.url)
        if encoding and len(body) >= 4096 and "content-encoding" not in request.headers:
            if encoding == "zstd":
                from compression import zstd

                packed = zstd.compress(body, level=3)
            else:
                import gzip

                packed = gzip.compress(body, compresslevel=3, mtime=0)
            if len(packed) < len(body):
                body = packed
                request.headers["Content-Encoding"] = encoding
                request.headers["Content-Length"] = str(len(body))
                control.metrics["encoding"] = encoding
        control.metrics["request_bytes"] = len(body)
        request.stream = _Upload(body)
    elif len(body) > _BLOCK_SIZE:
        request.stream = _Upload(body)


class _SSETail(httpx.SyncByteStream):
    """SDK 收到 [DONE] 会提前 close。保留迭代器，在归还连接前读到 HTTP 报文边界。"""

    def __init__(self, stream):
        self.stream = stream
        self.iterator = None

    def __iter__(self):
        self.iterator = iter(self.stream)
        return self.iterator

    def close(self):
        try:
            control = request_control.current_request()
            if self.iterator is not None and control and not control.cancelled():
                _NetworkStream.drain_response_tail(self.iterator)
        finally:
            self.iterator = None
            self.stream.close()


def _response_headers(response: httpx.Response) -> None:
    control = request_control.current_request()
    if control:
        control.response_started = response.is_success
        if control.metrics.get("channel") == "http":
            control.mark("headers_ms")
            if (
                response.is_success
                and response.headers.get("content-type", "").lower().startswith("text/event-stream")
                and isinstance(response.extensions.get("network_stream"), _NetworkStream)
                and isinstance(response.stream, httpx.SyncByteStream)
            ):
                response.stream = _SSETail(response.stream)
            if response.is_success and control.transport_session and "accept-encoding" in response.headers:
                control.transport_session.observe_encoding(response.request.url, response.headers["accept-encoding"])


class _NetworkStream(httpcore.NetworkStream):
    """复用连接时按当前调用取控制对象，池中的连接不能持有上一次的请求状态。"""

    def __init__(self, stream: httpcore.NetworkStream):
        self._inner = stream

    def get_extra_info(self, info: str) -> Any:
        return self._inner.get_extra_info(info)

    def close(self) -> None:
        self._inner.close()

    @staticmethod
    def drain_response_tail(lines: Iterator[str] | Iterator[bytes]) -> None:
        """SSE 结束后读到 HTTP 报文边界才可复用连接。异常尾段直接丢弃连接。"""
        token = _TAIL_DEADLINE.set(time.monotonic() + 0.05)
        try:
            for _ in range(8):
                if next(lines, None) is None:
                    break
        except (httpx.TransportError, httpx.DecodingError):
            pass
        finally:
            _TAIL_DEADLINE.reset(token)

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        if (deadline := _TAIL_DEADLINE.get()) is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise httpcore.ReadTimeout("HTTP response tail timeout")
            timeout = min(timeout, remaining) if timeout is not None else remaining
        control = request_control.current_request()
        if not control:
            return self._inner.read(max_bytes, timeout)
        with control.blocking_io(self.get_extra_info("socket"), timeout) as limit:
            return self._inner.read(max_bytes, limit)

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        control = request_control.current_request()
        if not control:
            return self._inner.write(buffer, timeout)
        with control.blocking_io(self.get_extra_info("socket"), timeout) as limit:
            self._inner.write(buffer, limit)

    def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        control = request_control.current_request()
        if control:
            timeout = min(timeout, control.remaining()) if timeout is not None else control.remaining()
        stream = self._inner.start_tls(ssl_context, server_hostname, timeout)
        if control and control.metrics.get("channel") == "http":
            control.mark("tls_ready_ms")
        return _NetworkStream(stream)


class _NetworkBackend(httpcore.NetworkBackend):
    def __init__(self, backend: httpcore.NetworkBackend):
        self._inner = backend

    def connect_tcp(self, *args, **kwargs):
        control = request_control.current_request()
        if control and control.metrics.get("channel") == "http":
            control.mark("tcp_start_ms")
        stream = self._inner.connect_tcp(*args, **kwargs)
        if control and control.metrics.get("channel") == "http":
            control.mark("tcp_ready_ms")
        return _NetworkStream(stream)

    def connect_unix_socket(self, *args, **kwargs):
        return _NetworkStream(self._inner.connect_unix_socket(*args, **kwargs))

    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)


def instrument_client(client: httpx.Client) -> httpx.Client:
    client.event_hooks["request"].append(_prepare_request)
    client.event_hooks["response"].append(_response_headers)
    # httpx 的 HTTPTransport 未公开 network_backend 入参。只在本应用自建客户端
    # 首次使用前装饰各自的直连及代理池，保留原代理、证书、连接复用及 SDK 默认值。
    for transport in (getattr(client, "_transport", None), *getattr(client, "_mounts", {}).values()):
        if not isinstance(transport, httpx.HTTPTransport):
            continue
        pool = getattr(transport, "_pool", None)
        backend = getattr(pool, "_network_backend", None)
        if backend is None:
            logger.warning("[ModelHTTP] 当前连接池不支持中断阻塞读写，将按请求超时退出")
        elif not isinstance(backend, _NetworkBackend):
            pool._network_backend = _NetworkBackend(backend)
            # 工具返回常超过 httpx 默认的 5 秒。只扩展尚未建连的默认池，保留定制值和禁用复用设置。
            if getattr(pool, "_keepalive_expiry", None) == 5.0:
                pool._keepalive_expiry = 30.0
    return client


def build_model_http_client() -> httpx.Client:
    """原生协议专用客户端，兼容 requests 既有的代理证书环境变量。"""
    bundle = os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("CURL_CA_BUNDLE")
    verify: ssl.SSLContext | bool = True
    if bundle:
        verify = (
            ssl.create_default_context(capath=bundle)
            if os.path.isdir(bundle)
            else ssl.create_default_context(cafile=bundle)
        )
    return instrument_client(httpx.Client(verify=verify, mounts=LOCAL_MODEL_MOUNTS))
