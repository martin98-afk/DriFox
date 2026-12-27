# -*- coding: utf-8 -*-
"""SessionManager 32 并发容量 + 运行中会话 pin 保护 单测。

覆盖：
- 默认缓存会话数对齐最大并发 32（32 个会话同时驻留不淘汰）；
- pin 谓词为 True 的会话不被 _evict_if_needed 淘汰；
- pin 谓词为 True 的会话不被 _release_stale_messages 释放消息体；
- ChatBackend._is_session_pinned 按 runner.busy 判定。
"""
from __future__ import annotations

from plugins.conversation_engine.core.conversation.chat_session import (
    DEFAULT_MAX_CACHED_SESSIONS,
    SessionManager,
)


def _loader(_sid):
    return []


def test_default_max_cached_matches_32_concurrency():
    assert DEFAULT_MAX_CACHED_SESSIONS == 32
    sm = SessionManager()
    assert sm.max_cached_sessions == 32
    for _ in range(32):
        sm.create_new_session()
    assert len(sm.sessions) == 32


def test_pinned_session_is_not_evicted():
    sm = SessionManager(max_cached=2)
    s1 = sm.create_new_session()
    sm.set_pin_predicate(lambda sid: sid == s1.session_id)
    s2 = sm.create_new_session()
    sm.create_new_session()  # len=3 > max_cached=2 → 只可淘汰非 pin 的 s2
    ids = [s.session_id for s in sm.sessions]
    assert s1.session_id in ids, "运行中会话被淘汰会导致并发对话丢上下文"
    assert s2.session_id not in ids


def test_pinned_session_messages_not_released():
    sm = SessionManager(max_cached=10, keep_messages=0)
    sm.set_messages_loader(_loader)
    s1 = sm.create_new_session()
    sm.set_pin_predicate(lambda sid: sid == s1.session_id)
    s1.messages = [{"role": "user", "content": "hi"}]
    s2 = sm.create_new_session()
    s2.messages = [{"role": "user", "content": "hi2"}]
    sm.create_new_session()  # current=s3，candidates=[s1,s2]，s1 pinned
    assert not s1.messages_released, "运行中会话的消息体不得被释放（否则丢刚发的上下文）"
    assert s2.messages_released


def test_backend_is_session_pinned_follows_runner_busy():
    from plugins.conversation_engine.core.conversation.backend import ChatBackend

    b = ChatBackend(window_id="pin-test")

    class _Runner:
        def __init__(self, busy):
            self.busy = busy

    assert b._is_session_pinned("missing") is False
    b._session_runners["a"] = _Runner(True)
    b._session_runners["b"] = _Runner(False)
    assert b._is_session_pinned("a") is True
    assert b._is_session_pinned("b") is False
