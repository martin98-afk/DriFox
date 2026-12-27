# -*- coding: utf-8 -*-
"""
回归测试：流式取消能真正中断阻塞读 + 空闲看门狗能在死连接上主动断开

背景（2026-12-07 线上问题「对话经常卡住一直没输出」）：

1) 取消链路失效（P0）
   `_shutdown_stream_socket` 靠 `_find_stream_socket` 从响应对象挖底层 socket。
   旧属性表只有 `_sock/_socket/_connection/_stream/stream/_raw_stream`，深度上限 5。
   而 openai 2.44 + httpx 0.28 的真实链路是：
     transport._EventStream._response → openai.Stream
     openai.Stream.response          → httpx.Response
     httpx.Response.stream           → BoundSyncStream
     BoundSyncStream._stream         → ResponseStream
     ResponseStream._httpcore_stream → PoolByteStream
     PoolByteStream._stream          → HTTP11ConnectionByteStream
     HTTP11ConnectionByteStream._connection → HTTP11Connection
     HTTP11Connection._network_stream → SyncStream.get_extra_info("socket")
   跨越 `_httpcore_stream` 的三层全部够不到 → 恒返回 None → 取消时无法 shutdown。
   日志证据：用户点停止（Interject 回收插话）后 worker 仍「已 656s 无活动」，
   直到 600s 读超时才退出。

2) 空闲挂死（P1）
   读超时固定 600s（`_get_http_client` 的 httpx.Timeout(600.0, connect=60.0)）。
   服务端保持 TCP 但不发 chunk 时，worker 静默阻塞到 600s，UI 一直转圈。
   `settimeout` 不可行：httpcore 每次 read 都自己调 `self._sock.settimeout()` 覆盖
   （httpcore/_backends/sync.py:82/127），只能在外侧计时。

本测试用假对象复刻上述属性链、用真实 socketpair 复刻唤醒，不依赖真实网络。
"""

import socket as _socket
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

from tests.core.protocol_test_helpers import install_fake_chat_plugins

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


# ──────────────────────── 复刻 SDK 属性链（openai 2.44 + httpx 0.28） ────────────────────────


class FakeSyncStream:
    """等价的 httpcore._backends.sync.SyncStream：get_extra_info('socket') 返回 socket。"""

    def __init__(self, sock):
        self._sock = sock

    def get_extra_info(self, info):
        return self._sock if info == "socket" else None


class FakePoolByteStream:
    """等价的 httpcore.PoolByteStream：socket 在 _stream 里，自身没有 get_extra_info。"""

    def __init__(self, inner):
        self._stream = inner
        self._pool_request = None
        self._pool = None
        self._closed = False


class FakeHTTP11ByteStream:
    def __init__(self, connection):
        self._connection = connection
        self._closed = False


class FakeHTTP11Connection:
    def __init__(self, network_stream):
        self._network_stream = network_stream


class FakeResponseStream:
    """等价的 httpx._transports.default.ResponseStream。"""

    def __init__(self, httpcore_stream):
        self._httpcore_stream = httpcore_stream


class FakeBoundSyncStream:
    """等价的 httpx._client.BoundSyncStream。"""

    def __init__(self, inner):
        self._stream = inner


class FakeHttpxResponse:
    """等价的 httpx.Response：socket 在 .stream._stream._httpcore_stream 之下。"""

    def __init__(self, bound):
        self.stream = bound
        self.is_closed = False

    def close(self):
        self.is_closed = True


class FakeOpenAIStream:
    """等价的 openai.Stream：真实 httpx 响应挂在 .response 上。"""

    def __init__(self, response):
        self.response = response

    def __iter__(self):
        return iter(())


class FakeEventStream:
    """等价的 transport._EventStream：真实响应挂在 ._response 上，自身无 .response。"""

    def __init__(self, events, response):
        self._events = events
        self._response = response

    def __iter__(self):
        return iter(self._events)

    def close(self):
        pass


def _sdk_like_response(sock):
    """按 openai 2.44 + httpx 0.28 的真实层次拼一条 response。"""
    network = FakeSyncStream(sock)
    http11 = FakeHTTP11ByteStream(FakeHTTP11Connection(network))
    pool = FakePoolByteStream(http11)
    response_stream = FakeResponseStream(pool)
    bound = FakeBoundSyncStream(response_stream)
    httpx_response = FakeHttpxResponse(bound)
    return FakeOpenAIStream(httpx_response)


def _real_socketpair():
    """建一对真实 socket：一端交给 response 被挖掘+shutdown，另一端用来阻塞读。

    必须用真 socket.socket：_find_stream_socket 的终判据是
    `isinstance(obj, socket.socket)`，替身对象会被静默跳过。
    """
    return _socket.socketpair()


# ──────────────────────────── P0：socket 挖掘 ────────────────────────────


def test_find_stream_socket_walks_real_sdk_chain():
    """P0 核心：沿 openai→httpx→httpcore 的真实链能挖到 socket。"""
    from plugins.conversation_engine.core.workers.chat_worker import OpenAIChatWorker

    sock_a, sock_b = _real_socketpair()
    try:
        event_stream = FakeEventStream([], _sdk_like_response(sock_a))
        # 生产调用点是 getattr(response, "response", response)：_EventStream 无
        # .response 时回退自身，故这里同样传 event_stream 本身
        found = OpenAIChatWorker._find_stream_socket(getattr(event_stream, "response", event_stream))
        assert found is sock_a, (
            "socket 挖掘必须能穿过 _EventStream._response → Stream.response → httpx .stream "
            "→ _httpcore_stream → _network_stream 这 8 层，否则取消时无法 shutdown"
        )
    finally:
        sock_a.close()
        sock_b.close()


def test_find_stream_socket_handles_cycle_without_hanging():
    """属性图成环时必须终止：调用方是 UI 线程，挂死等于冻结主线程。"""

    class Node:
        def __init__(self):
            self._stream = None

    a, b = Node(), Node()
    a._stream, b._stream = b, a

    from plugins.conversation_engine.core.workers.chat_worker import OpenAIChatWorker

    t0 = time.monotonic()
    assert OpenAIChatWorker._find_stream_socket(a) is None
    assert time.monotonic() - t0 < 1.0, "成环输入必须在毫秒级返回，不能指数级遍历"


def test_shutdown_stream_socket_reaches_socket():
    """_shutdown_stream_socket 走同一条链，必须真的让对端读到 EOF。"""
    from plugins.conversation_engine.core.workers.chat_worker import OpenAIChatWorker

    sock_a, sock_b = _real_socketpair()
    try:
        event_stream = FakeEventStream([], _sdk_like_response(sock_a))
        assert OpenAIChatWorker._shutdown_stream_socket(event_stream) is True
        # shutdown 生效的硬证据：对端 recv 立刻返回空（而不是阻塞到超时）
        sock_b.settimeout(2.0)
        assert sock_b.recv(1) == b"", "shutdown 后对端应读到 EOF"
    finally:
        sock_a.close()
        sock_b.close()


# ──────────────────────────── P1：空闲看门狗 ────────────────────────────


def _make_worker_stub(first: float, streaming: float):
    """最小 worker 桩：__new__ 构造，只装本次需要的状态（不跑 __init__ 的 Qt 初始化）。"""
    from plugins.conversation_engine.core.workers.chat_worker import OpenAIChatWorker

    w = OpenAIChatWorker.__new__(OpenAIChatWorker)
    w._is_cancelled = False
    w._stream_abort_pending = False
    w._stream_lock = threading.RLock()
    w._stream_in_read = False
    w._current_response = None
    # 压到亚秒级，测试才跑得快
    w._STREAM_IDLE_TIMEOUT_FIRST = first
    w._STREAM_IDLE_TIMEOUT_STREAMING = streaming
    w._STREAM_IDLE_POLL_S = 0.15
    return w


class _TypedEvent:
    """带 .type 的事件替身（worker 只读 type 判断是否已开始输出）。"""

    def __init__(self, etype):
        self.type = etype


class _StubSocketResponse:
    """让看门狗的 _shutdown_stream_socket 能拿到真实 socket。"""

    def __init__(self, sock):
        self._sock = sock
        self._sdk = _sdk_like_response(sock)

    def get_extra_info(self, info):
        return self._sock if info == "socket" else None

    def close(self):
        pass


def _install_socket_response(worker):
    """把 worker._current_response 换成可被挖到真实 socket 的替身。

    返回 (sock, peer)：watchdog 会 shutdown(sock)，peer 端 recv 立即返回，
    复刻生产里「shutdown 唤醒阻塞读」的完整链路。
    """
    sock, peer = _real_socketpair()
    worker._current_response = _StubSocketResponse(sock)
    return sock, peer


class _WakeOnPeer:
    """先吐完 events，然后阻塞读 peer；peer 被对端 shutdown 后返回（= 唤醒成功）。"""

    def __init__(self, events, peer):
        self._events = list(events)
        self._peer = peer

    def __iter__(self):
        yield from self._events
        self._peer.settimeout(8.0)  # 兜底上限，防测试自身挂死
        try:
            chunk = self._peer.recv(1)
        except OSError as exc:
            # 超时（看门狗未触发）也走异常路径，测试断言会因类型不符而失败
            raise
        if chunk == b"":
            # 复刻真实 SDK：底层 socket 被 shutdown 后 recv 返回空，
            # httpcore 转成 ProtocolError，openai 再包成 RemoteProtocolError。
            raise httpx.RemoteProtocolError("peer closed connection without sending complete message body")
        return


def _drive(worker, events, peer):
    """消费迭代器并捕获异常，返回 (事件数, 异常)。"""
    got = 0
    try:
        for _ in worker._guarded_stream_iter(_WakeOnPeer(events, peer)):
            got += 1
    except BaseException as exc:  # noqa: BLE001 - 测试需要区分具体异常类型
        return got, exc
    return got, None


def test_idle_watchdog_aborts_before_first_output():
    """首字前静默超阈值：抛可重试的 httpx 超时异常，而不是静默当流结束。"""
    worker = _make_worker_stub(first=0.6, streaming=0.6)
    sock, peer = _install_socket_response(worker)

    t0 = time.monotonic()
    try:
        got, exc = _drive(worker, [], peer)
    finally:
        sock.close()
        peer.close()
    elapsed = time.monotonic() - t0

    assert got == 0
    assert isinstance(exc, httpx.TimeoutException), (
        f"空闲超时须抛 httpx 超时族（重试判据依赖它），实际 {type(exc).__name__ if exc else None}"
    )
    assert elapsed < 5.0, f"应在阈值附近断开，实际 {elapsed:.1f}s"


def test_idle_watchdog_uses_streaming_threshold_after_output():
    """已输出过内容后走窄档阈值：首字前阈值给很大也不能拖住。"""
    worker = _make_worker_stub(first=300.0, streaming=0.6)
    sock, peer = _install_socket_response(worker)

    t0 = time.monotonic()
    try:
        got, exc = _drive(worker, [_TypedEvent("content_delta")], peer)
    finally:
        sock.close()
        peer.close()
    elapsed = time.monotonic() - t0

    assert got == 1, "首个内容事件应正常透传给 sink"
    assert isinstance(exc, httpx.TimeoutException)
    assert elapsed < 5.0, f"已输出后应走窄档阈值（0.6s），实际耗时 {elapsed:.1f}s"


def test_idle_watchdog_disabled_when_threshold_zero():
    """阈值设 0（显式关闭哨兵）时不得起看门狗，也不得改写流行为。"""
    worker = _make_worker_stub(first=0.0, streaming=0.0)
    sock, peer = _install_socket_response(worker)

    got = 0
    exc = None
    try:
        # 迭代器只吐事件且不等 socket：阈值 0 时应当自然结束
        try:
            for _ in worker._guarded_stream_iter([_TypedEvent("content_delta")]):
                got += 1
        except BaseException as e:  # noqa: BLE001
            exc = e
    finally:
        sock.close()
        peer.close()

    assert exc is None
    assert got == 1
    assert worker._stream_watchdog_thread is None, "阈值 0 时不应创建看门狗线程"


def test_idle_watchdog_does_not_fire_for_cancelled_stream():
    """用户取消优先：取消态下 watchdog 不得把中断误报成空闲超时。"""
    worker = _make_worker_stub(first=0.3, streaming=0.3)
    sock, peer = _install_socket_response(worker)

    def _cancel_soon():
        time.sleep(0.05)
        worker._is_cancelled = True
        worker._stream_abort_pending = True
        # 复刻取消路径：shutdown 而非 close —— close 只减引用计数，对端 recv 仍阻塞
        try:
            peer.shutdown(_socket.SHUT_RDWR)
        except OSError:
            pass

    threading.Thread(target=_cancel_soon, daemon=True).start()

    try:
        got, exc = _drive(worker, [], peer)
    finally:
        sock.close()
        peer.close()

    assert exc is None, f"取消路径应静默返回，实际抛出 {type(exc).__name__ if exc else None}"
    assert got == 0


def test_idle_timeout_message_mentions_limit():
    """异常文本要带阈值，便于用户/日志辨识这是空闲断开而非 SDK 读超时。"""
    from plugins.conversation_engine.core.workers.chat_worker import _make_stream_idle_timeout

    err = _make_stream_idle_timeout(90.0)
    assert "90" in str(err)
    assert isinstance(err, httpx.TimeoutException)


@pytest.mark.parametrize("saw_output,expected", [(False, 180.0), (True, 90.0)])
def test_stream_idle_seconds_picks_tier(saw_output, expected):
    """两档阈值选择：未输出用首字前档，已输出用流式档。"""
    from plugins.conversation_engine.core.workers.chat_worker import OpenAIChatWorker

    worker = OpenAIChatWorker.__new__(OpenAIChatWorker)
    worker._stream_saw_output = saw_output
    assert worker._stream_idle_seconds() == expected


# ──────────────────── P1 与重试循环的衔接：内容不重复 ────────────────────


class FakeEmptyIterable:
    """空事件流：让 transport 正常返回（无内容、无工具调用）。"""

    def __iter__(self):
        return iter(())

    def close(self):
        pass


def test_idle_timeout_retry_backs_up_partial_content(monkeypatch):
    """空闲超时重试前必须备份并清空半截内容。

    否则重试成功的新内容会拼到旧内容后面，用户看到重复段落。
    对齐协议错误路径的既有处理（is_retryable_protocol 分支）。
    """
    from plugins.conversation_engine.core.workers import chat_worker as cw

    monkeypatch.setattr(cw.time, "sleep", lambda s: None)

    worker = cw.OpenAIChatWorker(
        messages=[],
        session_messages=[],
        llm_config={
            "模型名称": "gpt-4",
            "API_KEY": "test-key",
            "API_URL": "https://api.openai.com/v1",
            "温度": 0,
            "思考模式": "off",
        },
    )
    worker._api_messages_cache = None
    # 预置半截内容，模拟「已吐出一些后连接死掉」
    worker._response_content_blocks = [{"type": "text", "text": "半截回复"}]
    worker._response_chunks = ["半截回复"]

    calls = {"n": 0}

    class IdleThenOkClient:
        def __init__(self):
            self.chat = type("Chat", (), {"completions": self})()

        def create(self, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise httpx.ReadTimeout("流式响应空闲超过 90s")
            raise StopIteration  # 第二次直接结束，不关心内容

    seen_backups = []

    class IdleThenOkClient:
        def __init__(self):
            self.chat = type("Chat", (), {"completions": self})()

        def create(self, **kwargs):
            # 第二次进入 create = 已经完成一次重试前处理，此刻拍下备份现场
            if calls["n"] >= 1:
                seen_backups.append(dict(getattr(worker, "_partial_content_backup", None) or {}))
            calls["n"] += 1
            if calls["n"] == 1:
                raise httpx.ReadTimeout("流式响应空闲超过 90s")
            return FakeEmptyIterable()

    client = IdleThenOkClient()
    worker._http_client = client
    guard = install_fake_chat_plugins(client, response_result=(False, False))
    try:
        try:
            worker._make_api_call([{"role": "user", "content": "hi"}], use_cache=False)
        except BaseException:
            pass
    finally:
        guard.restore()

    assert calls["n"] >= 2, f"空闲超时应触发重试，实际 create 调用 {calls['n']} 次"
    assert seen_backups, "重试发生时未观察到任何备份"
    assert seen_backups[0].get("response_chunks") == ["半截回复"], (
        f"空闲超时重试前必须把半截内容存进 _partial_content_backup，否则重试失败时内容丢失；实际 {seen_backups[0]!r}"
    )


def test_summary_deadline_wakes_blocked_socket_even_when_idle_watchdog_disabled():
    from types import SimpleNamespace

    from plugins.conversation_engine.core.context.request import collect_summary
    from plugins.conversation_engine.contracts.context_policy import SummaryRequest

    worker = _make_worker_stub(first=0, streaming=0)
    worker.MAX_WORKER_LIFETIME_S = 0.4
    sock, peer = _real_socketpair()
    with sock, peer:
        events = _WakeOnPeer([SimpleNamespace(type="content_delta", text="partial")], peer)
        stream = FakeEventStream(events, _sdk_like_response(sock))
        transport = SimpleNamespace(create_stream=lambda *a, **kw: stream)
        worker._run_started_at = time.monotonic()
        result = collect_summary(
            SummaryRequest([], 30), {}, transport, worker._lifetime_expired, stream_guard=worker._guard_summary_stream
        )
        assert result == "" and worker._lifetime_expired()
        assert time.monotonic() - worker._run_started_at < 5
        assert worker._current_response is None and worker._stream_watchdog_thread is None
