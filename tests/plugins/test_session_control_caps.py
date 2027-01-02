# -*- coding: utf-8 -*-
"""会话控制能力（session.interrupt / new / send）：入队语义与窗口精确匹配"""

from unittest.mock import MagicMock

import queue as _queue

from plugins.session_backend.core.conversation.action_queue import get_action_queue
from plugins.session_backend.capabilities.ui_core import _session_control


def _ui_window(wid: str):
    w = MagicMock()
    w._window_id = wid
    return w


def _busy_window(wid: str, busy: bool):
    """带 backend 的窗口 stub：chat_engine.is_streaming 控制忙闲，hook 队列用真 Queue"""
    engine = MagicMock()
    engine.is_streaming = busy
    backend = MagicMock()
    backend.chat_engine = engine
    backend._hook_message_queue = _queue.Queue()
    w = MagicMock()
    w._window_id = wid
    w.backend = backend
    return w, backend


def test_ui_provider_enqueues_in_order():
    q = get_action_queue()
    q.clear("w-test")
    api = _session_control(_ui_window("w-test"))
    assert api["interrupt"]() is True
    assert api["new"]() is True
    assert api["send"]("继续", ephemeral=True) is True
    assert [a["action"] for a in q.peek("w-test")] == ["interrupt", "new", "send"]
    q.clear("w-test")


def test_send_payload_keeps_ephemeral_flag():
    q = get_action_queue()
    q.clear("w-test2")
    api = _session_control(_ui_window("w-test2"))
    api["send"]("补写", ephemeral=False)
    payload = q.peek("w-test2")[0]["payload"]
    assert payload == {"text": "补写", "ephemeral": False, "hook_event": "SessionSend"}
    q.clear("w-test2")


def test_idle_enqueue_keeps_custom_hook_event():
    """空闲降级为普通发送时也必须带上 hook_event，否则注入消息被当成用户发言"""
    q = get_action_queue()
    q.clear("w-event-idle")
    win, backend = _busy_window("w-event-idle", busy=False)
    api = _session_control(win)
    assert api["send"]("子智能体结果", mode="hook", hook_event="SubAgentFinished") is True
    payload = q.peek("w-event-idle")[0]["payload"]
    assert payload["hook_event"] == "SubAgentFinished"
    q.clear("w-event-idle")


def test_ui_provider_rejects_without_window():
    api = _session_control(None)
    assert api["interrupt"]() is False


def test_dedup_interrupt_within_window():
    q = get_action_queue()
    q.clear("w-test3")
    api = _session_control(_ui_window("w-test3"))
    assert api["interrupt"]() is True
    assert api["interrupt"]() is False
    q.clear("w-test3")


# ──────────────── send 三模式（queue/skip/hook） ────────────────


def test_hook_mode_busy_injects_to_hook_queue():
    """hook：忙时消息进 _hook_message_queue（不建动作、不打断）"""
    q = get_action_queue()
    q.clear("w-hook-busy")
    win, backend = _busy_window("w-hook-busy", busy=True)
    api = _session_control(win)
    assert api["send"]("催收提醒", mode="hook") is True
    msgs = []
    while True:
        try:
            msgs.append(backend._hook_message_queue.get_nowait())
        except _queue.Empty:
            break
    assert len(msgs) == 1
    assert msgs[0]["role"] == "user"
    assert msgs[0]["_hook_event"] == "SessionSend"
    assert msgs[0]["_hook_injected"] is True
    assert "催收提醒" in msgs[0]["content"]
    assert q.peek("w-hook-busy") == [], "hook 注入不得同时入动作队列"


def test_hook_mode_custom_hook_event():
    """hook：hook_event 自定义事件标记透传（子智能体结果注入用 SubAgentFinished）"""
    q = get_action_queue()
    q.clear("w-hook-event")
    win, backend = _busy_window("w-hook-event", busy=True)
    api = _session_control(win)
    assert api["send"]("子智能体结果", mode="hook", hook_event="SubAgentFinished") is True
    msgs = []
    while True:
        try:
            msgs.append(backend._hook_message_queue.get_nowait())
        except _queue.Empty:
            break
    assert len(msgs) == 1
    assert msgs[0]["_hook_event"] == "SubAgentFinished"
    assert "_turn_id" not in msgs[0]
    assert msgs[0]["_hook_injected"] is True
    assert "sub-agent-finished-hook" in msgs[0]["content"]


def test_hook_mode_idle_falls_back_to_enqueue():
    """hook：空闲时降级普通 send（开新轮，比滞留 hook 队列到下轮开头更及时）"""
    q = get_action_queue()
    q.clear("w-hook-idle")
    win, backend = _busy_window("w-hook-idle", busy=False)
    api = _session_control(win)
    assert api["send"]("到点提醒", mode="hook") is True
    assert backend._hook_message_queue.empty()
    assert [a["action"] for a in q.peek("w-hook-idle")] == ["send"]
    q.clear("w-hook-idle")


def test_skip_mode_busy_rejects():
    """skip：忙时拒绝（返回 False），两队列都干净"""
    q = get_action_queue()
    q.clear("w-skip-busy")
    win, backend = _busy_window("w-skip-busy", busy=True)
    api = _session_control(win)
    assert api["send"]("可丢通知", mode="skip") is False
    assert backend._hook_message_queue.empty()
    assert q.peek("w-skip-busy") == []


def test_skip_mode_idle_enqueues():
    q = get_action_queue()
    q.clear("w-skip-idle")
    win, _backend = _busy_window("w-skip-idle", busy=False)
    api = _session_control(win)
    assert api["send"]("空闲期通知", mode="skip") is True
    assert [a["action"] for a in q.peek("w-skip-idle")] == ["send"]
    q.clear("w-skip-idle")


def test_invalid_mode_falls_back_to_queue():
    """未知 mode 回落 queue（默认语义），busy 下也照常入队"""
    q = get_action_queue()
    q.clear("w-bad-mode")
    win, _backend = _busy_window("w-bad-mode", busy=True)
    api = _session_control(win)
    assert api["send"]("普通排队", mode="bogus") is True
    assert [a["action"] for a in q.peek("w-bad-mode")] == ["send"]
    q.clear("w-bad-mode")


def test_missing_backend_safe_fallback():
    """backend 拿不到（None）：hook/skip 均安全回落普通入队"""
    q = get_action_queue()
    q.clear("w-no-backend")
    w = MagicMock()
    w._window_id = "w-no-backend"
    w.backend = None
    api = _session_control(w)
    assert api["send"]("x", mode="hook") is True
    assert api["send"]("y", mode="skip") is True
    assert [a["action"] for a in q.peek("w-no-backend")] == ["send", "send"]
    q.clear("w-no-backend")


def test_session_metadata_and_runtime_do_not_read_history(monkeypatch):
    from types import SimpleNamespace

    from plugins.session_backend.capabilities import ui_core

    class Session:
        session_id = "a"
        name = "会话标题"
        metadata = {"model": {"model_name": "demo", "config_id": "p"}}

        @property
        def messages(self):
            raise AssertionError("只查状态不能唤醒历史消息")

    w, backend = _busy_window("w", True)
    session = Session()
    w.session_manager.sessions = [session, SimpleNamespace(session_id="foreign")]
    backend.owns_session.side_effect = lambda sid: sid == "a"
    backend._session_by_id.side_effect = lambda sid: session if sid == "a" else SimpleNamespace(session_id=sid)
    backend.bind_service.return_value.frontend_snapshot.return_value = {
        "running": True,
        "request_id": "r",
        "queued": 1,
        "stream": {"text": "正文", "reasoning": "私有"},
        "pending": {"type": "permission_requested", "call_id": "c", "args": "私有"},
    }
    monkeypatch.setattr(ui_core, "_resolve_window_by_id", lambda wid: w)
    rows = ui_core._session_list(w)(window_id="w", metadata_only=True)
    assert [(s["session_id"], s["title"], s["model"]) for s in rows] == [("a", "会话标题", "demo")]
    read = ui_core._session_read(w)
    assert read("w", "foreign", runtime_only=True) == {}
    service = backend.bind_service.return_value
    worker = SimpleNamespace(pending_delivery_chars=37, _response_chunks=["私有草稿"])
    service.runner_of.return_value.engine.get_current_worker.return_value = worker
    data = read("w", "a", runtime_only=True)
    service.runner_of.assert_called_once_with("a")
    assert data["pending_chars"] == 37
    service.frontend_snapshot.return_value["running"] = False
    assert read("w", "a", runtime_only=True)["pending_chars"] == 0
    assert data["text"] == "正文" and data["queued"] == 1 and "私有" not in str(data)
    assert data["pending"] == {"type": "permission_requested", "call_id": "c"}


def test_session_interjection_requires_live_request(monkeypatch):
    from plugins.session_backend.capabilities import ui_core

    w, backend = _busy_window("w", True)
    monkeypatch.setattr(ui_core, "_resolve_window_by_id", lambda wid: w)
    send = _session_control(w)["send"]
    from plugins.session_backend.core.conversation.interjection import InterjectionGate

    backend.session_runner.return_value.interjections = InterjectionGate("run")
    state = {"running": True, "request_id": "run"}
    backend.session_snapshot.return_value = state
    args = dict(window_id="w", expected_session_id="a", mode="hook", event_id="e")
    assert not send("旧", request_id="other", **args)
    state["pending"] = {"type": "question_requested"}
    assert not send("待答", request_id="run", **args)
    state.pop("pending")
    assert send("本轮", request_id="run", **args)
    entry = backend._hook_message_queue.get_nowait()
    assert entry["_delivery_session_id"] == "a" and entry["_interject_text"] == "本轮"
    assert backend._hook_message_queue.empty()


def test_session_interaction_without_window_or_card(monkeypatch):
    from types import SimpleNamespace
    import time

    from plugins.session_backend import dependencies
    from plugins.session_backend.capabilities import ui_core

    policy = {"mode": "manual", "timeout_sec": 30}
    monkeypatch.setattr(dependencies, "sandbox", SimpleNamespace(read_approval_policy=lambda: policy))
    backend = MagicMock()
    backend.owns_session.side_effect = lambda sid: sid == "s"
    backend.get_session_workdir.return_value = "/work/s"
    client = SimpleNamespace(backend=backend)
    monkeypatch.setattr(ui_core, "_resolve_window_by_id", lambda wid: client if wid == "scope" else None)
    pending = dict(
        type="permission_requested",
        name="read",
        arguments={"path": "demo", "token": "private"},
        call_id="same",
        since=time.monotonic() - 2,
    )
    state = dict(session_id="s", request_id="r", running=True, pending=pending)
    backend.session_snapshot.return_value = state
    control = ui_core._session_interaction(None)
    target = dict(window_id="scope", session_id="s", request_id="r", call_id="same")
    card = control("pending", **target)
    assert card["workdir"] == "/work/s" and card["arguments"] == {"path": "demo"}
    card["arguments"]["path"] = "modified"
    assert pending["arguments"]["path"] == "demo"
    for field in target:
        assert not control("respond", **dict(target, **{field: "expired"}), decision="allow").get("accepted")
    policy["mode"] = "ai"
    assert control("pending", **target) == {"handled_by": "host"}
    assert not control("respond", **target, decision="allow").get("accepted")
    policy["mode"] = "manual"
    pending["since"] = time.monotonic() - 31
    assert not control("respond", **target, decision="allow").get("accepted")
    pending["since"] = time.monotonic()
    assert not control("respond", **target, decision="allow").get("accepted")
    assert not control("respond", **target, decision="always").get("accepted")
    assert not control("respond", **target, decision="answer", text="yes").get("accepted")
    backend.decide_tool_permission.assert_not_called()
    assert control("respond", **target, decision="deny", text="不需要")["accepted"]
    backend.decide_tool_permission.assert_called_once_with("same", "deny", reason="不需要", session_id="s", request_id="r")
    state["pending"] = dict(type="question_requested", call_id="same", question="继续吗")
    assert control("pending", **target)["question"] == "继续吗"
    assert not control("respond", **target, decision="allow").get("accepted")
    assert control("respond", **target, decision="answer", text="继续")["accepted"]
    backend.provide_question_answer.assert_called_once_with("继续", session_id="s", call_id="same", request_id="r")
    state["pending"] = None
    assert not control("respond", **target, decision="answer", text="重复").get("accepted")
