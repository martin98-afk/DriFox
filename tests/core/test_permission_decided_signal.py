# -*- coding: utf-8 -*-
"""结构化审批决策回传：decide_tool_permission 映射 + deny reason 回填

背景：审批原走 question 卡的文本标签反解析（`if "【允许】" in answer`），
标签文案一旦改字 → 4 个 `in` 全不命中 → 落入 else → **静默 deny**（无异常无日志）。
本链路改为结构化回传，彻底摆脱文本反解析。

覆盖：
1. allow / allow+round / allow+session 三种 remember 语义映射到 worker 对应参数
2. deny 携带 reason → worker 拒绝文案拼上理由
3. 不传 reason → 文案与改造前逐字一致（向后兼容）
4. 非法 decision → 按 deny 处理（安全默认）
"""

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


class _FakeWorker:
    """记录 approve/deny 调用的假 worker（替代真实 QThread）"""

    def __init__(self):
        self.calls = []

    def approve_permission(self, tool_call_id, auto_allow=False, session_allow=False):
        self.calls.append(("approve", tool_call_id, auto_allow, session_allow))

    def deny_permission(self, tool_call_id, reason=""):
        self.calls.append(("deny", tool_call_id, reason))


class _FakeExecutor:
    """只暴露 _current_worker 的最小 executor 替身"""

    def __init__(self, worker):
        self._current_worker = worker


def _make_engine(worker):
    """构造带假 executor 的 UIEngine（绕过 __init__ 的重依赖）"""
    from plugins.conversation_engine.core.engines.ui.engine import UIEngine

    engine = UIEngine.__new__(UIEngine)
    engine._conversation_executor = _FakeExecutor(worker)
    return engine


def _make_backend(engine):
    """构造只带 _chat_engine 的 backend 替身（验证门面转发）"""
    from plugins.conversation_engine.core.conversation.backend import ChatBackend

    backend = ChatBackend()
    backend._chat_engine = engine
    return backend


# ── 一、engine.decide_tool_permission 的四条映射 ──


def test_decide_allow_maps_to_approve():
    """allow + remember="" → approve_permission，auto/session 均 False"""
    worker = _FakeWorker()
    _make_engine(worker).decide_tool_permission("call_1", "allow")
    assert worker.calls == [("approve", "call_1", False, False)]


def test_decide_allow_tool_maps_to_single_approve():
    """allow + remember="tool" → 仅本次调用放行，不写任何缓存"""
    worker = _FakeWorker()
    _make_engine(worker).decide_tool_permission("call_2t", "allow", "tool")
    assert worker.calls == [("approve", "call_2t", False, False)]


def test_decide_allow_round_maps_to_auto_allow():
    """allow + remember="round" → auto_allow=True"""
    worker = _FakeWorker()
    _make_engine(worker).decide_tool_permission("call_2", "allow", "round")
    assert worker.calls == [("approve", "call_2", True, False)]


def test_decide_allow_session_maps_to_session_allow():
    """allow + remember="session" → session_allow=True"""
    worker = _FakeWorker()
    _make_engine(worker).decide_tool_permission("call_3", "allow", "session")
    assert worker.calls == [("approve", "call_3", False, True)]


def test_decide_deny_carries_reason():
    """deny + reason → deny_permission 收到 reason"""
    worker = _FakeWorker()
    _make_engine(worker).decide_tool_permission("call_4", "deny", "", "别删这个目录")
    assert worker.calls == [("deny", "call_4", "别删这个目录")]


def test_unknown_decision_falls_back_to_deny():
    """非法 decision → deny（安全默认：不因参数异常而放行）"""
    worker = _FakeWorker()
    _make_engine(worker).decide_tool_permission("call_5", "maybe", "round")
    assert worker.calls[0][0] == "deny"


# ── 二、backend 门面转发 ──


def test_backend_facade_forwards_decide():
    worker = _FakeWorker()
    backend = _make_backend(_make_engine(worker))
    backend.decide_tool_permission("call_6", "allow", "session")
    assert worker.calls == [("approve", "call_6", False, True)]


def test_backend_facade_deny_passes_reason():
    worker = _FakeWorker()
    backend = _make_backend(_make_engine(worker))
    backend.deny_tool_permission("call_7", "换个路径")
    assert worker.calls == [("deny", "call_7", "换个路径")]


def test_backend_facade_no_engine_is_noop():
    """engine 未就绪（None）时门面静默返回，不抛异常"""
    from plugins.conversation_engine.core.conversation.backend import ChatBackend

    backend = ChatBackend()
    backend._chat_engine = None
    backend.decide_tool_permission("call_8", "allow")
    backend.deny_tool_permission("call_9", "x")


# ── 三、worker 侧：deny reason 写入与拒绝文案拼接 ──


def _wait_for_reply(decide):
    """同步回调模拟前端在请求通知到达时立即回答，必须先完成 broker 登记。"""
    import time

    from plugins.conversation_engine.core.workers.model_exchange import ModelExchange

    w = ModelExchange(
        messages=[],
        session_messages=[],
        llm_config={"模型名称": "gpt-4", "API_KEY": "k", "API_URL": "https://x/v1", "温度": 0},
    )
    w._emit_with_callback = lambda *_: decide(w)
    result = w._wait_frontend_permission("call_p", "bash", {}, time.monotonic() + 2)
    assert w._permission_pending is None
    assert not w.deny_permission("call_p", "过期")
    return w, result


def test_deny_permission_stores_reason():
    _, result = _wait_for_reply(lambda w: w.deny_permission("call_p", "命令写错了"))
    assert result == (False, "命令写错了")


def test_deny_without_reason_backward_compatible():
    _, result = _wait_for_reply(lambda w: w.deny_permission("call_p"))
    assert result == (False, "")


def test_approve_ignores_reason_field():
    w, result = _wait_for_reply(lambda w: w.approve_permission("call_p", auto_allow=True))
    assert result == (True, "")
    assert w._permission_cache.is_allowed("bash") is True


def test_repeated_and_wrong_call_cannot_override_first_approval():
    def respond(w):
        assert not w.approve_permission("other")
        assert w.deny_permission("call_p", "已处理")
        assert not w.approve_permission("call_p", session_allow=True)

    w, result = _wait_for_reply(respond)
    assert result == (False, "已处理")
    assert not w._permission_cache.is_allowed("bash")


def test_cancel_pending_approval():
    _, result = _wait_for_reply(lambda w: w.cancel())
    assert result is None


def test_deny_reason_produces_feedback_text():
    """拒绝理由写进 tool 结果文案（模型可见）——直测生产实现"""
    from plugins.conversation_engine.core.workers.model_exchange import _build_deny_message

    assert _build_deny_message("别删这个目录") == "Error: Permission denied by user. User feedback: 别删这个目录"


def test_deny_without_reason_text_unchanged():
    """无 reason → 结果文案与改造前逐字一致（向后兼容）"""
    from plugins.conversation_engine.core.workers.model_exchange import _build_deny_message

    assert _build_deny_message("") == "Error: Permission denied by user"


def test_deny_reason_is_scoped_to_one_request():
    import time

    w, first = _wait_for_reply(lambda w: w.deny_permission("call_p", "不再需要"))
    assert first == (False, "不再需要")
    w._emit_with_callback = lambda *_: w.deny_permission("call_p")
    assert w._wait_frontend_permission("call_p", "bash", {}, time.monotonic() + 2) == (False, "")
    w.cleanup()
    assert not w._approval_broker.pending()
