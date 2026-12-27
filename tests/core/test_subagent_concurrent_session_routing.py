# -*- coding: utf-8 -*-
"""并发子代理会话路由回归（单窗口多并发会话）

覆盖：
- manager._dispatch_result_injection 按任务锁定的 session_id 投递（窗口已切到别的会话不串台）；
- _on_executor_finished 在窗口当前会话 ≠ 任务所属会话时仍注入任务所属会话；
- backend.deliver_internal_message 支持后台（非当前）会话，忙判断按目标会话 runner；
- ui_core._live_session 能解析窗口内后台会话（不再只认当前会话）。
"""

from __future__ import annotations

import importlib.util
import queue
from pathlib import Path
from types import SimpleNamespace

_MANAGER_PATH = Path(__file__).resolve().parents[2] / "plugins" / "system-subagent" / "manager.py"
_spec = importlib.util.spec_from_file_location("test_conc_routing_manager", _MANAGER_PATH)
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
SubAgentManager = _mod.SubAgentManager


def _make_manager(current_session_id="sess-B"):
    mgr = SubAgentManager(agent_manager=None, tool_executor=None, get_llm_config=lambda: {})
    mgr._current_session_id = current_session_id
    mgr._current_session = lambda: SimpleNamespace(session_id=current_session_id)
    return mgr


def _injector(calls):
    def inject(send_result, task_id, result, success, agent_name, desc, mode="hook"):
        return send_result(result, event_id=f"ev-{task_id}", hook_event="SubAgentFinished")

    return inject


def test_dispatch_uses_task_session_not_current_session():
    mgr = _make_manager("sess-B")  # 窗口当前显示 B
    sent = []
    mgr.set_session_send(lambda text, **kw: (sent.append(kw), True)[1])
    mgr._resolve_result_injector = lambda: _injector(sent)

    mgr._dispatch_result_injection("t1", "结果", True, "explore", "任务", session_id="sess-A")

    assert sent, "应发送结果"
    assert sent[0]["expected_session_id"] == "sess-A", "并发会话下必须投给任务所属会话 A，不是窗口当前会话 B"


def test_dispatch_without_session_id_falls_back_to_current():
    mgr = _make_manager("sess-B")
    sent = []
    mgr.set_session_send(lambda text, **kw: (sent.append(kw), True)[1])
    mgr._resolve_result_injector = lambda: _injector(sent)

    mgr._dispatch_result_injection("t1", "结果", True, "explore", "任务")

    assert sent[0]["expected_session_id"] == "sess-B"


def test_executor_finished_injects_background_session_result():
    mgr = _make_manager("sess-B")
    mgr._active_session_id = lambda: "sess-B"  # 窗口当前是 B
    got = []
    mgr._dispatch_result_injection = lambda *a, **kw: got.append((a, kw))

    class _Ex:
        agent_name = "explore"
        task_description = "分析"
        _execution_error = None
        _task_session_id = "sess-A"

    mgr._running_tasks["t1"] = _Ex()
    mgr._batch_total = 1
    mgr._batch_completed = 0
    mgr._batch_task_ids = {"t1"}
    mgr._finished_tasks["t1"] = {
        "result": "r",
        "error": "",
        "agent_name": "explore",
        "task_description": "分析",
        "session_id": "sess-A",
    }

    mgr._on_executor_finished("t1", "r")

    assert len(got) == 1, "后台会话的子代理结果不得因窗口切走而丢弃"
    assert got[0][1].get("session_id") == "sess-A"


def _make_backend():
    from plugins.conversation_engine.core.conversation.backend import ChatBackend
    from plugins.conversation_engine.core.conversation.chat_session import SessionManager

    b = ChatBackend(window_id="w-conc")
    sm = SessionManager()
    b._session_manager = sm
    cur = sm.create_new_session()  # 当前会话
    bg = sm.create_new_session()
    sm.current_index = sm.sessions.index(cur)  # 当前是 cur，bg 是后台会话
    b._internal_delivery_persistor = lambda session: True
    return b, cur, bg


def test_mail_reuses_bound_ui_session_channel():
    from plugins.conversation_engine.core.conversation.service import ConversationService

    backend, current, other = _make_backend()
    sid = current.session_id
    service = backend.bind_service(ConversationService())
    received, remote, unrelated = [], [], []
    backend.ui_session_event.connect(lambda sid, event: received.append((sid, event)))
    backend._bind_ui_subscription(sid)
    try:
        with service.subscribe(sid, lambda *args: remote.append(args)), service.subscribe(
            other.session_id, lambda *args: unrelated.append(args)
        ):
            for _ in range(2):
                assert backend.deliver_internal_message(
                    "仅供模型读取的指令和收到",
                    event_id="m1",
                    hook_event="SubAgentMessage",
                    expected_session_id=sid,
                    subagent_mail={"kind": "report", "event_id": "m1", "body": "收到"},
                )
        assert len(received) == 1 and received[0][0] == sid
        assert received == remote and unrelated == []
        event = received[0][1]
        assert event["type"] == "subagent_mail_delivered" and event["seq"] > 0
        assert event["payload"]["delivery_id"] == "m1"
        assert event["payload"]["mail"]["body"] == "收到"
        assert "仅供模型读取的指令" not in str(event)
    finally:
        backend._bind_ui_subscription("")
        backend.cleanup()


def test_deliver_internal_message_to_background_session_idle():
    b, cur, bg = _make_backend()
    ok = b.deliver_internal_message(
        "子代理结果", event_id="e1", hook_event="SubAgentFinished", expected_session_id=bg.session_id
    )
    assert ok, "后台会话（非当前）必须能收内部投递"
    assert any(m.get("_delivery_id") == "e1" for m in bg.messages)
    assert not any(m.get("_delivery_id") == "e1" for m in cur.messages), "不得串投到当前会话"


def test_background_internal_delivery_uses_history_fallback_when_ui_persistor_only_saves_current():
    b, cur, bg = _make_backend()
    b._ui_session_id = cur.session_id
    saved = []

    class _History:
        def get_session_by_session_id(self, session_id, **kwargs):
            return {"session_id": session_id}

        def update_session_by_id(self, session_id, messages):
            saved.append((session_id, list(messages)))
            return True

    b._history_manager = _History()
    b._internal_delivery_persistor = lambda session: False

    ok = b.deliver_internal_message(
        "后台子代理结果", event_id="e-bg", hook_event="SubAgentMessage", expected_session_id=bg.session_id
    )

    assert ok, "后台父会话不能受限于只保存当前 UI 会话的 callback"
    assert saved and saved[0][0] == bg.session_id
    assert any(m.get("_delivery_id") == "e-bg" for m in saved[0][1])


def test_deliver_internal_message_background_busy_uses_its_own_runner():
    b, cur, bg = _make_backend()
    b._hook_message_queue = queue.Queue(maxsize=8)
    b._session_runners[bg.session_id] = SimpleNamespace(engine=SimpleNamespace(is_streaming=True))
    ok = b.deliver_internal_message(
        "忙会话结果", event_id="e2", hook_event="SubAgentFinished", expected_session_id=bg.session_id
    )
    assert ok
    assert not any(m.get("_delivery_id") == "e2" for m in bg.messages), "忙态应入该会话 hook 队列而非直接写消息"
    item = b._hook_message_queue.get_nowait()
    assert item.get("_delivery_id") == "e2"
    assert item.get("_delivery_session_id") == bg.session_id


def test_live_session_resolves_background_session(monkeypatch):
    from plugins.qt_frontend.capabilities import ui_core

    bg = SimpleNamespace(session_id="sid-bg")
    cur = SimpleNamespace(session_id="sid-cur")

    class _SM:
        def get_current_session(self):
            return cur

        def get_all_sessions(self):
            return [cur, bg]

    win = SimpleNamespace(_window_id="w1", _is_destroyed=False, session_manager=_SM())
    monkeypatch.setattr(ui_core, "_resolve_window_by_id", lambda wid: win if wid == "w1" else None)

    assert ui_core._live_session("w1", "sid-bg") is win, "后台会话也应可解析到窗口"
    assert ui_core._live_session("w1", "sid-cur") is win
    assert ui_core._live_session("w1", "missing") is None
