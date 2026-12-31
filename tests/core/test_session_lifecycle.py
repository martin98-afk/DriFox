"""跨会话动作、调度及请求生命周期回归。"""

import importlib.util


def test_action_queue():
    from plugins.session_backend.core.conversation.action_queue import WindowActionQueue

    queue = WindowActionQueue()
    assert queue.enqueue("win", "send", {"expected_session_id": "B", "text": "B-only"})
    assert queue.enqueue("win", "new", {"expected_session_id": "A"})
    accepted = queue.enqueue("win", "new", {"expected_session_id": "B"})
    assert (accepted, len(queue.peek("win"))) == (True, 3), queue.peek("win")


def test_handoff_file(tmp_path, monkeypatch):
    from tests.plugins.test_handoff_plugin_hooks import _load_hook

    spec = importlib.util.spec_from_file_location("probe_handoff", "plugins/system-handoff/tools/update_handoff.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    inject = _load_hook("inject_handoff.py")
    monkeypatch.setattr(inject, "_data_dir", lambda: tmp_path)
    monkeypatch.setattr(inject, "_clear_active", lambda sid: None)
    ctx = {
        "session_id": "A",
        "env": {"app_data_dir": str(tmp_path)},
        "capabilities": {"state.kv": None, "session.read": None, "session.interrupt": lambda: False},
    }
    assert mod._arm_handoff(ctx, tmp_path / "test.md", "A-HANDOFF-ONLY")
    result = inject.hook("SessionStart", {"session_id": "unrelated", "project": "other"})
    assert "A-HANDOFF-ONLY" not in result, result[-50:]


def test_queued_runner():
    from types import SimpleNamespace
    from plugins.session_events import events
    from plugins.session_backend.core.conversation.service import ConversationService

    service = ConversationService()
    started = []
    limit = service.policy.max_parallel_runs
    for i in range(limit + 2):
        service.attach_runner(str(i), SimpleNamespace(start=lambda req: started.append(req.session_id)))
        service.send(str(i), "test")
    sid = str(limit)
    assert service.pending_count(sid) == 1
    service.publish("0", events.RUN_FINISHED, {"ok": True})
    assert sid in started, (service.snapshot(sid), service.runner_of(sid))


def test_pending_interaction():
    from plugins.session_events import events
    from plugins.session_backend.core.conversation.service import ConversationService

    service = ConversationService()
    service.send("A", "first")
    service.publish("A", events.QUESTION_REQUESTED, {"call_id": "Q1"})
    service.send("A", "second")
    assert service.drop_pending("A") == 1
    snapshot = service.snapshot("A")
    assert (snapshot["pending"] or {}).get("call_id") == "Q1", snapshot


def test_queue_order():
    from plugins.session_events import events
    from plugins.session_backend.core.conversation.service import ConversationService

    service = ConversationService()
    service.policy.max_parallel_runs = 1
    service.send("old", "previous")
    service.publish("old", events.RUN_FINISHED)
    service.send("active", "running")
    service.send("first", "first")
    service.send("old", "second")
    service.publish("active", events.RUN_FINISHED)
    assert service.snapshot("first")["running"], service.snapshot("old")


def test_failed_action_preserves_other_sessions():
    from plugins.session_backend.core.conversation.action_queue import WindowActionQueue

    q = WindowActionQueue()
    q.enqueue("w", "new", {"expected_session_id": "a"})
    for sid in ("a", "b"):
        q.enqueue("w", "send", {"expected_session_id": sid})

    def fail(_):
        raise RuntimeError("failed")

    delivered = []
    q.drain("w", {"new": fail, "send": delivered.append})
    assert delivered == [{"expected_session_id": "b"}]


def test_empty_queue_reclaimed_and_seq_survives_until_removal():
    from plugins.session_events import events
    from plugins.session_backend.core.conversation.service import ConversationService

    service = ConversationService()
    for i in range(100):
        sid = str(i)
        service.send(sid, "hello")
        service.publish(sid, events.RUN_FINISHED)
        assert sid not in service._queues
        assert service.snapshot(sid)["seq"] > 0
        service.forget_session(sid)
        assert service.snapshot(sid)["seq"] == 0


def test_duplicate_active_request_does_not_leave_empty_queue():
    from plugins.session_events import events
    from plugins.session_backend.core.conversation.service import ConversationService

    service = ConversationService()
    rid = service.send("a", "once")
    service.send("a", "again", request_id=rid)
    service.publish("a", events.RUN_FINISHED, {"request_id": rid})
    assert not service.snapshot("a")["running"] and "a" not in service._queues


def test_removal_revokes_subscriptions_and_owned_messages(qapp):
    from plugins.session_backend.core.conversation.backend import ChatBackend
    from plugins.session_backend.core.conversation.service import ConversationService

    service = ConversationService()
    backend = ChatBackend(window_id="forget")
    backend.bind_service(service)
    sub = service.subscribe("a", lambda *_: None)
    for q in (backend._hook_message_queue, backend._pre_tool_message_queue):
        for sid in ("a", "b"):
            q.put({"_delivery_session_id": sid})
    backend.forget_session("a")
    assert not sub.active and not service.runtime_alive("a")
    for q in (backend._hook_message_queue, backend._pre_tool_message_queue):
        assert q.get_nowait() == {"_delivery_session_id": "b"}
        q.task_done()
        assert q.unfinished_tasks == 0
    backend.cleanup()


def test_backend_submission_requires_live_runner():
    from plugins.session_backend.core.conversation.service import ConversationService

    service = ConversationService()
    service.send("missing", "must fail", require_runner=True)
    assert not service.snapshot("missing")["running"]
    row = service.activity("missing")
    assert row and row.state.value == "error"


def test_handoff_waits_for_matching_success_and_drops_cancelled_content(monkeypatch):
    from plugins.session_backend.core.conversation import action_queue
    from plugins.session_backend.core.conversation.service import ConversationService, ev

    q = action_queue.WindowActionQueue()
    monkeypatch.setattr(action_queue, "_QUEUE", q)
    service = ConversationService()
    for sid in ("a", "b", "c"):
        rid = service.send(sid, "start")
        args = dict(title="test", content=sid, text="continue")
        assert not service.stage_handoff(sid, "old", "w", **args)
        assert service.stage_handoff(sid, rid, "w", **args)
        assert not service.stage_handoff(sid, rid, "w", **args)
        service.publish(sid, ev.RUN_FINISHED, {"request_id": "old"})
        assert not q.peek("w")
        if sid == "a":
            service.stop(sid)
        elif sid == "b":
            service.forget_session(sid)
        service.publish(sid, ev.RUN_FINISHED, {"request_id": rid})
    assert q.peek("w") == [{"action": "handoff", "payload": {"expected_session_id": "c"}}]
    delivered = []
    assert q.drain("w", {"handoff": delivered.append}) == 1
    assert delivered == [dict(expected_session_id="c", title="test", content="c", text="continue")]
    assert not q.peek("w")


def test_handoff_cancellation_wins_over_synchronous_finish(monkeypatch):
    from plugins.session_backend.core.conversation import action_queue
    from plugins.session_backend.core.conversation.service import ConversationService, ev

    queue = action_queue.WindowActionQueue()
    monkeypatch.setattr(action_queue, "_QUEUE", queue)
    args = dict(title="test", content="pending", text="continue")
    results = []

    def finish(sid, rid):
        results.append(service.stage_handoff(sid, rid, "w", **args))
        results.append(service.publish(sid, ev.RUN_FINISHED, dict(request_id=rid, ok=True))["type"])

    service = ConversationService(stopper=finish)
    for sid in ("stop", "cancel"):
        rid = service.send(sid, "start")
        assert service.stage_handoff(sid, rid, "w", **args)
        if sid == "stop":
            assert service.stop(sid)
        else:
            assert service.cancel_request(sid, rid)
        assert not queue.peek("w")
        assert service.publish(sid, ev.RUN_FINISHED, dict(request_id=rid))["stale"]
    assert results == [False, ev.RUN_STOPPED] * 2


def test_handoff_terminal_observer_clears_target_generation(monkeypatch):
    from plugins.session_backend.core.conversation import action_queue
    from plugins.session_backend.core.conversation.service import ConversationService, ev

    q = action_queue.WindowActionQueue()
    monkeypatch.setattr(action_queue, "_QUEUE", q)
    service = ConversationService()
    args = dict(title="test", content="not for a closed window", text="continue")
    other = service.send("other", "start")
    assert service.stage_handoff("other", other, "w2", **args)
    for mode in ("window", "session"):
        sid = f"sid-{mode}"
        rid = service.send(sid, "start")
        assert service.stage_handoff(sid, rid, "w", **args)

        def close_target(_, event):
            if event["type"] != ev.RUN_FINISHED:
                return
            if mode == "window":
                q.clear("w")
            else:
                q.clear_for_session("w", sid)
            assert not q.peek("w")

        sub = service.subscribe(sid, close_target)
        service.publish(sid, ev.RUN_FINISHED, {"request_id": rid, "ok": True})
        assert not q.take_pending("w")
        sub.unsubscribe()
    service.publish("other", ev.RUN_FINISHED, {"request_id": other, "ok": True})
    assert q.take_pending("w2") == [{"action": "handoff", "payload": dict(expected_session_id="other", **args)}]

    # 窗口 ID 重用时，新阶段仍能交接，旧代际不能恢复。
    rid = service.send("last", "start")
    assert service.stage_handoff("last", rid, "w", **args)
    service.publish("last", ev.RUN_FINISHED, {"request_id": rid, "ok": True})
    assert len(q.take_pending("w")) == 1
    assert not q._handoff_guards


def test_handoff_source_forgotten_during_terminal_or_after_queue(monkeypatch):
    from plugins.session_backend.core.conversation import action_queue
    from plugins.session_backend.core.conversation.service import ConversationService, ev

    q = action_queue.WindowActionQueue()
    monkeypatch.setattr(action_queue, "_QUEUE", q)
    service = ConversationService()
    args = dict(title="test", content="removed session contents", text="continue")
    sid = "forgotten"
    rid = service.send(sid, "start")
    assert service.stage_handoff(sid, rid, "w", **args)
    sub = service.subscribe(sid, lambda sid, e: service.forget_session(sid) if e["type"] == ev.RUN_FINISHED else None)
    service.publish(sid, ev.RUN_FINISHED, {"request_id": rid, "ok": True})
    assert not q.take_pending("w")
    assert not sub.active

    rid = service.send(sid, "reopen")
    assert service.stage_handoff(sid, rid, "w", **args)
    service.publish(sid, ev.RUN_FINISHED, {"request_id": rid, "ok": True})
    assert q.peek("w")
    assert q.enqueue("w", "send", {"expected_session_id": "other", "text": "keep"})
    service.forget_session(sid)
    assert q.take_pending("w") == [{"action": "send", "payload": {"expected_session_id": "other", "text": "keep"}}]
