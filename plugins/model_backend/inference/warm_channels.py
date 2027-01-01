"""短时复用同一会话的空闲连接。仅在请求线程交接所有权，不共享在用连接。"""

import hashlib
import threading
import time
from collections import OrderedDict
from concurrent.futures import Future
from contextlib import suppress

import httpx

from ..contracts.request_control import RequestControl, proxy_fingerprint
from .response_socket import ResponsesSocket


def build_client(key, base, native, preparation=None):
    if native:
        from ..dependencies import model_http

        return model_http.build_model_http_client()
    from ..dependencies import http_client

    return http_client.build_openai_client(
        api_key=key,
        base_url=base or None,
        timeout=httpx.Timeout(600.0, connect=60.0),
        **({"preparation": preparation} if preparation is not None else {}),
    )


def identity(session_id, config, protocol, headers, native, proxy, settings):
    parts = (
        session_id,
        config.get("API_URL"),
        config.get("API_KEY"),
        config.get("模型名称"),
        protocol,
        native,
        proxy,
        sorted(httpx.Headers(headers or {}).multi_items()),
        sorted(settings.items()),
    )
    return hashlib.sha256(repr(parts).encode()).digest()


def _close(pair):
    for resource in pair:
        with suppress(Exception):
            resource.close()


class IdleChannels:
    def __init__(self, limit=8, ttl=55):
        self.lock = threading.Lock()
        self.idle = OrderedDict()
        self.limit = limit
        self.ttl = ttl

    def take(self, key):
        with self.lock:
            entry = self.idle.pop(key, None)
        if entry:
            deadline, timer, pair, _ = entry
            timer.cancel()
            if time.monotonic() < deadline:
                return pair
            _close(pair)
        return None

    def put(self, key, pair):
        token = object()

        def expire():
            with self.lock:
                current = self.idle.get(key)
                if not current or current[3] is not token:
                    return
                del self.idle[key]
            _close(pair)

        now = time.monotonic()
        ws = pair[1]
        deadline = now + self.ttl
        if getattr(ws, "followup", False) is True:
            # 只延长可续接的 Codex 连接，仍共用原来的容量，按实际末次响应和握手计时。
            deadline = min(ws.used + ws.idle_seconds, ws.opened + ws.lifetime_seconds)
        timer = threading.Timer(max(0, deadline - now), expire)
        timer.daemon = True
        entry = (deadline, timer, pair, token)
        with self.lock:
            old = self.idle.pop(key, None)
            self.idle[key] = entry
            if len(self.idle) > self.limit:
                old = self.idle.popitem(last=False)[1]
        try:
            timer.start()
        except RuntimeError:
            # 进程退出或线程额度不足时立即释放，不能影响已完成的回合。
            expire()
        if old:
            old[1].cancel()
            _close(old[2])


idle = IdleChannels()


def _start(fn, *args):
    future = Future()

    def run():
        try:
            future.set_result(fn(*args))
        except Exception as exc:
            future.set_exception(exc)

    try:
        threading.Thread(target=run, daemon=True, name="ModelPreconnect").start()
    except RuntimeError as exc:
        future.set_exception(exc)
    return future


# 仅保存尚未发送过任何请求的新客户端，不借用其它会话的连接或响应状态。
_drafts = IdleChannels(limit=1, ttl=30)
_draft_lock = threading.Lock()


def _draft_key(config, settings):
    import os

    # 身份包含模型、地址、认证、代理、设置及证书环境。不同配置不能接管。
    trust = {k: os.getenv(k) or "" for k in ("SSL_CERT_FILE", "SSL_CERT_DIR")}
    return identity("", config, "openai_chat", {}, False, proxy_fingerprint(), {**settings, **trust})


class _Draft:
    def __init__(self, config):
        from ..dependencies import http_client

        self.metrics = {"draft_client": True}
        self.future = _start(
            lambda: http_client.build_openai_client(
                api_key=str(config["API_KEY"]),
                base_url=config["API_URL"],
                timeout=httpx.Timeout(600.0, connect=60.0),
                preparation=self.metrics,
                draft=True,
            )
        )

    def close(self):
        def discard(done):
            if not done.exception():
                _close((done.result(),))

        self.future.add_done_callback(discard)


def prepare_chat(config, settings):
    """连接提前准备，发送期间仍由唯一的会话请求线程接管。"""
    url = httpx.URL(config.get("API_URL") or "")
    if (
        url.scheme != "https"
        or not url.host
        or url.host in ("localhost", "127.0.0.1", "::1")
        or url.userinfo
        or not str(config.get("API_KEY") or "").strip()
    ):
        return False
    key = _draft_key(config, settings)
    with _draft_lock:
        with _drafts.lock:
            if key in _drafts.idle:
                return True
        _drafts.put(key, (_Draft(config), None))
    return True


class WarmChannels:
    def __init__(self, session, config, protocol, headers, native, probe, prewarm=None):
        self.key = identity(session, config, protocol, headers, native, proxy_fingerprint(), probe.settings)
        self.pair = idle.take(self.key)
        self.pending = []
        self.stopped = threading.Event()
        if self.pair:
            return
        if protocol == "openai_chat" and not native and not probe.ws_url and probe.settings.get("draft_preconnect", True):
            if prepared := _drafts.take(_draft_key(config, probe.settings)):
                draft = prepared[0]
                self.pending.append(draft.future)
                self.preparation = draft.metrics
                return

        def connect():
            start = time.monotonic()
            ws = ResponsesSocket()
            control = RequestControl(self.stopped.is_set, timeout=6)
            opened = ws._open(probe.ws_url, probe.headers, control)
            self.connect_ms = round((time.monotonic() - start) * 1000, 1)
            if opened and prewarm:
                ws.prewarm(prewarm, control)
            return ws

        if probe.ws_url:
            self.pending.append(_start(connect))
        self.preparation = {}
        phases = self.preparation if protocol == "openai_chat" else None
        self.pending.insert(
            0, _start(build_client, str(config.get("API_KEY") or ""), config["API_URL"], native, phases)
        )

    def close(self):
        self.stopped.set()
        if self.pair:
            _close(self.pair)
            self.pair = None

        def discard(done):
            if not done.exception():
                _close((done.result(),))

        for future in self.pending:
            future.add_done_callback(discard)
        self.pending.clear()

    def take(self, key, control):
        try:
            if key != self.key:
                return None
            control.remaining()
            if self.pair:
                pair, self.pair = self.pair, None
                control.preparation = {"reused_client": True}
                return pair
            start = time.monotonic()
            for future in self.pending:
                while not future.done():
                    # 请求截止异常同样继承 TimeoutError，不能被下面的轮询超时吞掉。
                    interval = min(0.05, control.remaining())
                    try:
                        future.result(timeout=interval)
                    except TimeoutError:
                        continue
                    except Exception:
                        control.remaining()
                        return None
                if future.exception():
                    return None
            control.remaining()
            control.preparation = {"prepare_wait_ms": round((time.monotonic() - start) * 1000, 1)}
            control.preparation.update(self.preparation)
            if len(self.pending) > 1:
                control.preparation["preconnect_ms"] = self.connect_ms
            resources = [f.result() for f in self.pending]
            self.pending.clear()
            return resources[0], resources[1] if len(resources) > 1 else ResponsesSocket()
        finally:
            self.close()
