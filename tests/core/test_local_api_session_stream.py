# -*- coding: utf-8 -*-
"""本地 API 会话处理器改经 session.command/subscribe 驱动 ChatBackend 的回归。

覆盖：
1. SSE 编码为合法 JSON（orjson bytes 不再以 b'...' 形式拼进 data 行）
2. 会话服务事件 → 原有 SSE 事件名映射
3. chat_stream 完整链路：attach → initialize → 订阅 → set_current_session → 发送 → 出行 → detach
4. 权限事件仍按 gateway_auto_approve / 沙箱结论裁决
"""
from __future__ import annotations

import asyncio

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
        if name == "send_message_to_engine":
            on_event = subscribed["ui_session_event"]
            on_event("sid-1", {"type": "stream_chunk", "text": "答"})
            on_event("sid-1", {"type": "stream_chunk", "text": "案"})
            on_event("sid-1", {"type": "run_finished", "ok": True})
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

    names = [c[0] for c in calls]
    assert names.index("attach") < names.index("initialize") < names.index("ensure_deferred_components")
    assert names.index("set_current_session") < names.index("send_message_to_engine")
    assert names.count("detach") == 1
    # 发送参数：保留交互权限（在回调里自动裁决）、排除提问工具
    send = next(c for c in calls if c[0] == "send_message_to_engine")
    assert send[1] == ("你好",)
    assert send[2]["_target_session_id"] == "sid-1"
    assert send[2]["_excluded_tools"] == ("question",)


def test_chat_stream_rejects_missing_session():
    handler = sh.APISessionHandler(lambda: None)
    handler._session_record = lambda session_id: None

    async def run():
        return [f async for f in handler.chat_stream("missing", "hi")]

    import orjson

    frames = asyncio.run(run())
    payload = orjson.loads(frames[0][len("data: ") : -2].encode("utf-8"))
    assert "不存在" in payload["error"]
