# -*- coding: utf-8 -*-
"""会话切走后（runner 无头路径）也必须把整轮 elapsed 落进消息。

回归背景：会话级 runner 解耦后，切走的会话由 ChatBackend._handle_runner_event
无头收尾。该路径不写 elapsed，且 merge_worker_messages 用 worker 快照（不带
elapsed）替换会话侧消息，把已写的值抹掉 → 历史会话加载后页脚运行时长
要么没有、要么停在切走时刻。
"""
from __future__ import annotations

import time as _time
from types import SimpleNamespace

import pytest

from plugins.conversation_engine.core.conversation.backend import ChatBackend
from plugins.conversation_engine.core.conversation.chat_session import ChatSession
from plugins.conversation_engine.core.conversation.message_merge import merge_worker_messages
from plugins.conversation_engine.core.conversation.runner import SessionRunner
from plugins.conversation_engine.core.conversation.service import ConversationService


@pytest.fixture(autouse=True)
def _fresh_service():
    ConversationService.reset_instance()
    yield
    ConversationService.reset_instance()


class _FakeEngine:
    def __init__(self, session_id):
        self.session_id = session_id
        self.callbacks = {}
        self.sent = []
        self._streaming = False

    @property
    def is_streaming(self):
        return self._streaming

    def set_callback(self, name, cb):
        self.callbacks[name] = cb

    def clear_callbacks(self):
        self.callbacks.clear()

    def send_message(self, text, **kwargs):
        self.sent.append(text)
        self._streaming = True
        return True


def _snapshot_without_elapsed(session):
    """模拟 worker 快照：结构与会话一致，但整轮 elapsed 由 UI 写、worker 不携带。"""
    return [{k: v for k, v in m.items() if k != "elapsed"} for m in session.messages if m.get("role") != "tool"]


def _runner_backend(session, *, started_ago: float):
    backend = ChatBackend(window_id="win-elapsed")
    engine = _FakeEngine(session.session_id)
    runner = SessionRunner(session.session_id, session, engine)
    runner._run_started_at = _time.time() - started_ago
    backend._session_runners[session.session_id] = runner
    backend._persist_runner_session = lambda *a, **k: None
    return backend, runner


def _assistant_session():
    session = ChatSession(name="后台会话")
    session.session_id = "sess-bg"
    session.set_messages(
        [
            {"role": "user", "content": "问题", "_turn_id": "t1"},
            {"role": "assistant", "content": "先查一下", "timestamp": "2026-12-23 10:00:00"},
            {"role": "assistant", "content": "最终回复", "timestamp": "2026-12-23 10:00:05"},
        ],
        preserve_compaction=False,
    )
    return session


def test_merge_keeps_session_elapsed_on_identical_assistant():
    base = {"role": "assistant", "content": "a", "timestamp": "t"}
    current = [dict(base, elapsed=12.5)]
    incoming = [dict(base)]

    merged = merge_worker_messages(incoming, current)

    assert merged[0].get("elapsed") == 12.5
    # 不就地改 worker 快照持有的 dict
    assert "elapsed" not in incoming[0]


def test_unattended_next_turn_keeps_history_elapsed_with_ui_identity(qapp):
    session = _assistant_session()
    session.messages[-1].update(elapsed=12.5, _identity={"name": "前一轮助手"})
    snapshot = [
        {k: v for k, v in msg.items() if k not in ("elapsed", "_identity")}
        for msg in session.messages
    ]
    snapshot.extend([
        {"role": "user", "content": "第二个问题", "_turn_id": "t2"},
        {"role": "assistant", "content": "第二轮回复"},
    ])
    backend, _runner = _runner_backend(session, started_ago=42.0)

    backend._handle_runner_event("sess-bg", "messages_updated", (snapshot,))

    from plugins.conversation_engine.core.conversation.message_content import group_messages_for_display

    replies = [batch[-1] for batch in group_messages_for_display(session.messages) if batch[0]["role"] == "assistant"]
    assert len(replies) == 2
    assert replies[0].get("elapsed") == 12.5
    assert replies[0]["_identity"] == {"name": "前一轮助手"}
    assert 40 <= replies[1]["elapsed"] <= 44
    assert "elapsed" not in snapshot[2]
    assert "_identity" not in snapshot[2]


def test_merge_prefers_incoming_elapsed_when_present():
    base = {"role": "assistant", "content": "a"}
    merged = merge_worker_messages([dict(base, elapsed=3.0)], [dict(base, elapsed=12.5)])
    assert merged[0]["elapsed"] == 3.0


def test_session_runner_start_records_wall_start():
    engine = _FakeEngine("sess-bg")
    runner = SessionRunner("sess-bg", object(), engine)
    req = SimpleNamespace(request_id="r1", extra={}, content="hi")

    assert runner._run_started_at is None
    assert runner.start(req) is True
    assert isinstance(runner._run_started_at, float)


def test_unattended_messages_updated_writes_elapsed(qapp):
    session = _assistant_session()
    backend, _runner = _runner_backend(session, started_ago=42.0)

    backend._handle_runner_event("sess-bg", "messages_updated", (_snapshot_without_elapsed(session),))

    assists = [m for m in session.messages if m.get("role") == "assistant"]
    assert assists[0].get("elapsed") is None
    assert assists[-1].get("elapsed") is not None and 40 <= assists[-1]["elapsed"] <= 44


def test_unattended_repeated_update_keeps_previous_elapsed(qapp):
    session = _assistant_session()
    backend, _runner = _runner_backend(session, started_ago=10.0)
    backend._handle_runner_event("sess-bg", "messages_updated", (_snapshot_without_elapsed(session),))
    first = [m for m in session.messages if m.get("role") == "assistant"][-1]["elapsed"]
    assert first is not None

    # 下一次 worker 快照（不含 elapsed）又回来：会话侧已写的值不得被抹掉
    snapshot = _snapshot_without_elapsed(session)
    snapshot.append({"role": "assistant", "content": "又一轮", "timestamp": "2026-12-23 10:00:09"})
    backend._handle_runner_event("sess-bg", "messages_updated", (snapshot,))

    assists = [m for m in session.messages if m.get("role") == "assistant"]
    # 上一版已写到会话里的 elapsed 在新快照合并后仍然保留
    assert assists[-2].get("elapsed") == first
    assert assists[-1].get("elapsed") is not None


def test_unattended_stream_finished_stamps_elapsed_without_snapshot(qapp):
    session = _assistant_session()
    backend, runner = _runner_backend(session, started_ago=30.0)

    backend._handle_runner_event("sess-bg", "stream_finished", ("done",))

    target = [m for m in session.messages if m.get("role") == "assistant"][-1]
    assert target.get("elapsed") is not None and 28 <= target["elapsed"] <= 32
    assert runner._run_started_at is None


def test_latest_reply_message_survives_interjection():
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    msgs = [
        {"role": "user", "content": "q1"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "插话（新卡无 _turn_id，turn 对不上）"},
        {"role": "assistant", "content": "a2"},
    ]
    assert OpenAIChatToolWindow._latest_reply_message(msgs) is msgs[-1]
    # 新一轮只有 user、尚无 assistant：不得把上一轮回复当成本轮
    assert OpenAIChatToolWindow._latest_reply_message(msgs[:2] + [{"role": "user", "content": "q2"}]) is None


def test_stamp_final_reply_elapsed_marks_dirty():
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    session = SimpleNamespace(
        messages=[
            {"role": "user", "content": "q"},
            {"role": "assistant", "content": "a"},
        ]
    )
    fake = SimpleNamespace(
        session_manager=SimpleNamespace(get_current_session=lambda: session),
        _session_dirty=False,
        _latest_reply_message=OpenAIChatToolWindow._latest_reply_message,
    )
    OpenAIChatToolWindow._stamp_final_reply_elapsed(fake, 33.33)
    assert session.messages[-1]["elapsed"] == 33.3
    assert fake._session_dirty is True
