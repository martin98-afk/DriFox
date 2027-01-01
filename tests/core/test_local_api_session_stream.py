# -*- coding: utf-8 -*-
"""本地 API 会话处理器改经 session.command/subscribe 驱动 ChatBackend 的回归。

覆盖：
1. SSE 编码为合法 JSON（orjson bytes 不再以 b'...' 形式拼进 data 行）
2. 会话服务事件 → 原有 SSE 事件名映射
3. chat_stream 完整链路：attach → initialize → 订阅 → submit_api_turn（owner 侧绑定并发送） → 出行 → detach
4. 权限事件仍按 gateway_auto_approve / 沙箱结论裁决
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest

from plugins.integrations.local_service import session_handler as sh


class _FakeCfg(dict):
    load_error = False


class _FakeStream:
    """只带映射所需字段的 _APIStream 替身。"""

    def __init__(self, stream_id="s1", session_id="sid-1", loop=None):
        self.stream_id = stream_id
        self.session_id = session_id
        self.loop = loop or asyncio.new_event_loop()
        self.token = ""
        self.queue: asyncio.Queue = asyncio.Queue()
        self.pieces = []
        self.pushed = []
        self.finished = False

    content = property(lambda self: "".join(self.pieces))
    closed = property(lambda self: self.finished)

    def append_content(self, piece):
        self.pieces.append(piece)

    def push(self, payload):
        self.pushed.append(payload)

    def finish(self):
        self.finished = True

    close = finish


def _collect(loop, stream):
    async def drain():
        await asyncio.sleep(0)
        items = []
        while not stream.queue.empty():
            items.append(stream.queue.get_nowait())
        return items

    return loop.run_until_complete(drain())


# ── 1. SSE 编码 ──


def test_sse_frame_is_valid_json():
    frame = sh._sse({"stream_id": "abc", "event": "content", "data": {"piece": "你好"}})
    assert frame.startswith("data: ")
    assert frame.endswith("\n\n")
    import orjson

    payload = orjson.loads(frame[len("data: ") : -2].encode("utf-8"))
    assert payload["data"]["piece"] == "你好"


# ── 2. 事件映射 ──


def test_stream_event_mapping_content_and_finish():
    loop = asyncio.new_event_loop()
    try:
        stream = sh._APIStream("s1", "sid-1", loop)
        handler = sh.APISessionHandler(lambda: None)
        handler._on_stream_event(stream, {"type": "stream_chunk", "text": "你"})
        handler._on_stream_event(stream, {"type": "stream_chunk", "text": "好"})
        handler._on_stream_event(stream, {"type": "reasoning", "text": "思考"})
        handler._on_stream_event(
            stream, {"type": "tool_started", "call_id": "c1", "name": "read", "arguments": {"path": "a"}}
        )
        handler._on_stream_event(stream, {"type": "tool_finished", "call_id": "c1", "name": "read"})
        handler._on_stream_event(stream, {"type": "run_finished", "ok": True})
        # 终态后再来的事件不得投递
        handler._on_stream_event(stream, {"type": "stream_chunk", "text": "late"})
        items = _collect(loop, stream)
        events = [e for e in items if e is not None]
        assert events[0] == {"stream_id": "s1", "event": "content", "data": {"piece": "你"}}
        assert events[1]["event"] == "content"
        assert events[2]["event"] == "reasoning"
        assert events[3]["event"] == "tool_call_started"
        assert events[3]["data"]["tool_call_id"] == "c1"
        assert events[3]["data"]["tool_name"] == "read"
        assert events[4]["event"] == "tool_result"
        assert events[5]["event"] == "stream_finished"
        assert events[5]["data"] == {"content": "你好", "finished": True}
        assert len(events) == 6
        assert items[-1] is None
        assert stream.content() == "你好"
    finally:
        loop.close()


def test_stream_event_error_finishes_with_error_frame():
    loop = asyncio.new_event_loop()
    try:
        stream = sh._APIStream("s1", "sid-1", loop)
        handler = sh.APISessionHandler(lambda: None)
        handler._on_stream_event(stream, {"type": "error", "message": "boom"})
        items = [e for e in _collect(loop, stream) if e is not None]
        assert items == [{"stream_id": "s1", "event": "error", "data": {"error": "boom"}}]
    finally:
        loop.close()


def test_stream_event_permission_uses_gateway_auto_approve(monkeypatch):
    handler = sh.APISessionHandler(lambda: None)
    calls = []
    monkeypatch.setattr(sh, "session_command", lambda *a, **k: calls.append((a, k)) or True)
    monkeypatch.setattr(sh, "sandbox_config", lambda: _FakeCfg(gateway_auto_approve=True))
    stream = _FakeStream()
    stream.token = "tok"
    handler._on_stream_event(
        stream,
        {"type": "permission_requested", "call_id": "c9", "name": "write", "arguments": {"path": "x"}},
    )
    assert calls and calls[0][0][:4] == ("tok", "decide_tool_permission", "c9", "allow")
    assert calls[0][1]["session_id"] == "sid-1"


def test_stream_event_permission_sandbox_confirm_denies(monkeypatch):
    handler = sh.APISessionHandler(lambda: None)
    calls = []
    monkeypatch.setattr(sh, "session_command", lambda *a, **k: calls.append((a, k)) or True)
    monkeypatch.setattr(sh, "sandbox_config", lambda: _FakeCfg(gateway_auto_approve=False))

    class _Sandbox:
        @staticmethod
        def sandbox_check_tool(tool_name, arguments):
            return "confirm"

    monkeypatch.setattr(sh, "sandbox", _Sandbox)
    stream = _FakeStream()
    stream.token = "tok"
    handler._on_stream_event(
        stream,
        {"type": "permission_requested", "call_id": "c9", "name": "bash", "arguments": {"command": "rm x"}},
    )
    assert calls and calls[0][0][:4] == ("tok", "decide_tool_permission", "c9", "deny")


# ── 3. chat_stream 全链路（桩替换会话服务通道） ──


class _FakeHistory:
    def __init__(self, record):
        self._record = record

    def get_session_by_session_id(self, session_id):
        return dict(self._record) if session_id == self._record["session_id"] else None

    def _load_from_sqlite(self):
        return None


def test_chat_stream_drives_session_service(monkeypatch):
    calls = []
    subscribed = {}
    record = {
        "session_id": "sid-1",
        "title": "API 对话",
        "messages": [{"role": "user", "content": "旧问题"}],
        "created_at": "2026-12-31 10:00:00",
        "last_time": "2026-12-31 10:00:00",
    }
    handler = sh.APISessionHandler(lambda: None)
    handler._api_history_manager = _FakeHistory(record)
    handler._api_history_manager_widget_id = None
    handler._session_record = lambda session_id: dict(record) if session_id == "sid-1" else None

    def fake_command(token, name, *args, **kwargs):
        calls.append((name, args, kwargs))
        if name == "attach":
            return "tok-1"
        if name == "submit_api_turn":
            on_event = subscribed["ui_session_event"]
            sid, rid, _ = args
            # 其它来源的片段、终态和审批均不能污染本轮。
            on_event(sid, {"type": "stream_chunk", "text": "foreign", "request_id": "other"})
            on_event(sid, {"type": "run_finished", "ok": True, "request_id": "other"})
            on_event(sid, {"type": "stream_chunk", "text": "答", "request_id": rid})
            on_event(sid, {"type": "stream_chunk", "text": "案", "request_id": rid})
            on_event(sid, {"type": "run_finished", "ok": True, "request_id": rid})
            return True
        return None

    monkeypatch.setattr(sh, "session_command", fake_command)
    monkeypatch.setattr(sh, "session_subscribe", lambda token, channel, cbs: subscribed.update(cbs) or cbs)

    class _Dispatch:
        @staticmethod
        def is_owner_thread():
            return True

        @staticmethod
        def post(fn):
            fn()
            return True

    monkeypatch.setattr(sh, "dispatch", _Dispatch)

    async def run():
        frames = []
        async for frame in handler.chat_stream("sid-1", "你好"):
            frames.append(frame)
        return frames

    frames = asyncio.run(run())
    import orjson

    events = [orjson.loads(f[len("data: ") : -2].encode("utf-8")) for f in frames]
    assert events[0]["event"] == "started"
    assert [e["event"] for e in events].count("content") == 2
    assert events[-2]["event"] == "stream_finished"
    assert events[-2]["data"]["content"] == "答案"
    assert events[-1]["event"] == "complete"
    assert events[-1]["content"] == "答案"
    assert events[-1]["ok"] and events[-1]["outcome"] == "success"

    names = [c[0] for c in calls]
    assert names.index("attach") < names.index("initialize") < names.index("ensure_deferred_components")
    assert names.index("ensure_deferred_components") < names.index("submit_api_turn")
    assert names.count("detach") == 1
    send = next(c for c in calls if c[0] == "submit_api_turn")
    assert send[1] == ("sid-1", events[0]["stream_id"], "你好")


def test_chat_stream_rejects_missing_session():
    handler = sh.APISessionHandler(lambda: None)
    handler._session_record = lambda session_id: None

    async def run():
        return [f async for f in handler.chat_stream("missing", "hi")]

    import orjson

    frames = asyncio.run(run())
    payload = orjson.loads(frames[0][len("data: ") : -2].encode("utf-8"))
    assert "不存在" in payload["error"]


def test_queued_main_timeout_never_executes_late(monkeypatch):
    pending, executed = [], []
    monkeypatch.setattr(
        sh, "dispatch", SimpleNamespace(is_owner_thread=lambda: False, post=lambda fn: pending.append(fn) or True)
    )
    monkeypatch.setattr(sh, "_MAIN_TIMEOUT", 0.01)
    with pytest.raises(TimeoutError):
        sh.APISessionHandler._on_main(lambda: executed.append("side effect"))
    assert len(pending) == 1
    pending[0]()
    assert not executed


@pytest.mark.parametrize("stop", ["disconnect", "stop", "close"])
async def test_cancel_during_attach_does_not_send_or_orphan_client(monkeypatch, stop):
    handler = sh.APISessionHandler(lambda: None)
    handler._session_record = lambda _: {"session_id": "sid-1", "messages": []}
    entered, leave = threading.Event(), threading.Event()
    calls = []

    def command(token, name, *args, **kwargs):
        calls.append(name)
        if name == "attach":
            entered.set()
            assert leave.wait(5)
            return "token"
        return True

    monkeypatch.setattr(sh, "session_command", command)
    monkeypatch.setattr(sh, "session_subscribe", lambda *args: None)
    monkeypatch.setattr(sh, "dispatch", SimpleNamespace(is_owner_thread=lambda: True, post=lambda fn: fn() or True))
    gen = handler.chat_stream("sid-1", "hello")
    first = asyncio.create_task(anext(gen))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        (stream,) = handler._active_streams.values()
        if stop == "disconnect":
            first.cancel()
            # 生成器进入 finally 后才允许 owner 继续 attach。
            for _ in range(100):
                if stream.aborted:
                    break
                await asyncio.sleep(0.005)
        elif stop == "stop":
            assert handler.stop_stream(stream.stream_id)
        else:
            handler.close()
        assert stream.aborted
        leave.set()
        if stop == "disconnect":
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(first, 3)
        else:
            assert "error" in await asyncio.wait_for(first, 3)
        await gen.aclose()
        assert "submit_api_turn" not in calls
        assert calls.count("detach") == 1
        assert not handler._active_streams and not handler._session_streams
    finally:
        leave.set()
        if not first.done():
            await asyncio.gather(first, return_exceptions=True)
        await gen.aclose()


async def test_rejected_stream_does_not_hold_lock_during_yield():
    handler = sh.APISessionHandler(lambda: None)
    handler._session_record = lambda _: {"session_id": "sid-1"}
    handler.close()
    gen = handler.chat_stream("sid-1", "hello")
    try:
        assert "error" in await anext(gen)
        acquired = handler._lock.acquire(blocking=False)
        if acquired:
            handler._lock.release()
        assert acquired
    finally:
        await gen.aclose()


def test_run_finished_failure_is_not_success():
    loop = asyncio.new_event_loop()
    try:
        stream = sh._APIStream("s1", "sid-1", loop)
        handler = sh.APISessionHandler(lambda: None)
        handler._on_stream_event(stream, {"type": "run_finished", "ok": False, "error": "boom"})
        items = _collect(loop, stream)
        assert items == [{"stream_id": "s1", "event": "error", "data": {"error": "boom"}}, None]
    finally:
        loop.close()


def test_delete_reports_backend_rejection_without_index_lookup(monkeypatch):
    handler = sh.APISessionHandler(lambda: None)
    deleted = []
    monkeypatch.setattr(
        handler,
        "_get_api_history_manager",
        lambda: SimpleNamespace(delete_history_by_id=lambda sid: deleted.append(sid) or False),
    )
    assert not handler.delete_session("target")
    assert deleted == ["target"]


def _http_client(app):
    import httpx

    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


async def test_http_stop_and_delete_do_not_claim_success_after_rejection(monkeypatch):
    from plugins.integrations.local_service.api_server import LLMAPIService

    handler = SimpleNamespace(stop_stream=lambda _: False, delete_session=lambda _: False)
    monkeypatch.setattr(LLMAPIService, "_session_handler", handler)
    async with _http_client(LLMAPIService(host="127.0.0.1").app) as client:
        assert (await client.post("/chat/stop", json={"stream_id": "missing"})).status_code == 409
        assert (await client.delete("/sessions/missing")).status_code == 500


def test_stop_after_terminal_does_not_cancel_other_turn(monkeypatch):
    loop = asyncio.new_event_loop()
    try:
        handler = sh.APISessionHandler(lambda: None)
        stream = sh._APIStream("rid", "sid", loop)
        stream.token = "tok"
        handler._active_streams[stream.stream_id] = stream
        handler._on_stream_event(stream, {"type": "run_finished", "ok": True})
        called = []
        monkeypatch.setattr(sh, "session_command", lambda *args: called.append(args))
        stream.abort()
        assert not handler.stop_stream(stream.stream_id)
        handler._release_stream(stream)
        assert called == [("tok", "detach")]
    finally:
        loop.close()


async def test_http_config_uses_current_window_and_returns_only_public_settings(monkeypatch):
    from plugins.integrations.local_service.api_server import LLMAPIService

    config = {"provider": "example", "模型名称": "first", "API_KEY": "dummy-key", "headers": {"X-Private": "private"}}
    window = SimpleNamespace(_get_current_model_config=lambda: config)
    handler = sh.APISessionHandler(lambda: window)
    dispatched = []

    def dispatch_read(fn):
        dispatched.append(fn)
        return fn()

    monkeypatch.setattr(handler, "_on_main", dispatch_read)
    monkeypatch.setattr(LLMAPIService, "_session_handler", None)
    async with _http_client(LLMAPIService(host="127.0.0.1").app) as client:
        assert (await client.get("/config")).status_code == 503
        monkeypatch.setattr(LLMAPIService, "_session_handler", handler)
        response = await client.get("/config")
        assert response.status_code == 200
        assert response.json() == {"config": {"provider": "example", "模型名称": "first", "API_KEY": "***-key"}}
        assert config["API_KEY"] == "dummy-key"
        window = SimpleNamespace(_get_current_model_config=lambda: {"模型名称": "second", "API_KEY": "ab"})
        assert (await client.get("/config")).json() == {"config": {"模型名称": "second", "API_KEY": "***"}}
        window._is_destroyed = True
        assert (await client.get("/config")).status_code == 503
        assert len(dispatched) == 3


async def test_http_stream_exception_is_a_json_event(monkeypatch):
    import orjson
    from plugins.integrations.local_service.api_server import LLMAPIService

    async def stream(**kwargs):
        yield sh._sse({"event": "start"})
        raise RuntimeError("中断")

    monkeypatch.setattr(LLMAPIService, "_session_handler", SimpleNamespace(chat_stream=stream))
    async with _http_client(LLMAPIService(host="127.0.0.1").app) as client:
        response = await client.post("/sessions/sid/chat/stream", json={"message": "hello"})
    assert response.status_code == 200
    events = [orjson.loads(line.removeprefix("data: ")) for line in response.text.splitlines() if line]
    assert events == [{"event": "start"}, {"error": "中断"}]
