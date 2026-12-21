# -*- coding: utf-8 -*-
"""临时探针：统计各消息状态变化触发 _notify_if_inactive 的次数。"""
from __future__ import annotations

import pytest

pytestmark = pytest.mark.ui


class _DummyExecutor:
    def take_stopped_worker(self):
        return None

    def finalize_stopped_worker(self, worker, timeout_ms=None):
        return []


class _FakeEngine:
    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.callbacks: dict = {}
        self.sent: list = []
        self._streaming = False
        self.agent = ""

    @property
    def is_streaming(self) -> bool:
        return self._streaming

    def set_callback(self, name, cb):
        self.callbacks[name] = cb

    def clear_callbacks(self):
        self.callbacks.clear()

    def send_message(self, text, **kwargs):
        if self._streaming:
            return False
        self.sent.append((text, dict(kwargs)))
        self._streaming = True
        self.emit("stream_started")
        return True

    def stop(self, timeout_ms=None):
        self._streaming = False
        return []

    def cleanup(self):
        self._streaming = False

    def cleanup_worker(self):
        return None

    def get_current_worker(self):
        return None

    def cancel_streaming(self):
        self._streaming = False

    def finalize_stop(self, timeout_ms=None):
        self._streaming = False
        return []

    def get_last_cache_stats(self):
        return None

    def set_streaming(self, value):
        return None

    def _invalidate_session_system_prompt_cache(self):
        return None

    @property
    def conversation_executor(self):
        return _DummyExecutor()

    def set_current_agent(self, name):
        self.agent = name

    def switch_agent(self, name):
        self.agent = name

    def approve_tool_permission(self, *a, **k):
        return None

    def deny_tool_permission(self, *a, **k):
        return None

    def provide_question_answer(self, answer):
        return None

    def get_context_usage(self):
        return (0, 0)

    def get_context_usage_snapshot(self, *a, **k):
        return {}

    def emit(self, name, *args):
        if name in ("stream_finished", "error"):
            self._streaming = False
        cb = self.callbacks.get(name)
        if cb is not None:
            return cb(*args)
        return None


def test_probe_notification_counts(ui_app, qtbot):
    from app.core.conversation import events as ev
    from app.core.conversation.service import ConversationService

    mw = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    backend = mw.backend
    svc = ConversationService.get_instance()

    for sid in list(getattr(backend, "_session_runners", {})):
        try:
            svc.forget_session(sid)
        except Exception:
            pass
    backend._session_runners.clear()
    sub = getattr(backend, "_ui_subscription", None)
    if sub is not None:
        try:
            sub.unsubscribe()
        except Exception:
            pass
        backend._ui_subscription = None
    backend._ui_session_id = ""
    backend._chat_engine = None
    engines: dict[str, _FakeEngine] = {}

    def factory(session):
        eng = _FakeEngine(session.session_id)
        engines[session.session_id] = eng
        return eng

    backend._session_engine_factory = factory

    calls: list = []
    mw._notify_if_inactive = lambda title, message, **kw: calls.append((title, message, kw))

    sa = mw.session_manager.get_current_session()
    sid_a = sa.session_id
    sa.messages = [{"role": "user", "content": "问题 A"}, {"role": "assistant", "content": "回答 A"}]
    mw.history_manager.save_session(messages=sa.messages, title="探针A", session_id=sid_a, project="UI测试项目")
    mw.history_manager.flush()
    mw._display_current_session()
    qtbot.wait(80)
    assert backend._ui_session_id == sid_a

    def start_round(text):
        assert backend.send_message_to_engine(text) is True
        sa.messages.append({"role": "user", "content": text})
        return engines[sid_a]

    # 1) permission
    eng = start_round("hi-perm")
    calls.clear()
    eng.emit("permission_approval_requested", "call-1", "bash", {"cmd": "ls"})
    qtbot.wait(120)
    perm_calls = list(calls)
    print("PERMISSION NOTIFY COUNT:", len(perm_calls), perm_calls)
    svc.publish(sid_a, ev.PERMISSION_DECIDED, {"call_id": "call-1", "approved": True})
    qtbot.wait(80)

    # 2) question
    calls.clear()
    eng.emit("question_asked", "call-2", [{"question": "Q?"}], {})
    qtbot.wait(120)
    q_calls = list(calls)
    print("QUESTION NOTIFY COUNT:", len(q_calls), q_calls)
    svc.publish(sid_a, ev.QUESTION_ANSWERED, {"answer": "A"})
    qtbot.wait(80)

    # 3) stream_finished
    calls.clear()
    eng.emit("stream_finished", "done")
    qtbot.wait(200)
    fin_calls = list(calls)
    print("FINISHED NOTIFY COUNT:", len(fin_calls), fin_calls)

    # 4) error
    eng2 = start_round("hi-err")
    calls.clear()
    eng2.emit("error", "boom")
    qtbot.wait(200)
    err_calls = list(calls)
    print("ERROR NOTIFY COUNT:", len(err_calls), err_calls)

    # teardown 交给 ui_app，但清掉测试引擎
    backend._session_engine_factory = None
    assert False, (
        f"perm={len(perm_calls)} question={len(q_calls)} finished={len(fin_calls)} error={len(err_calls)}"
    )
