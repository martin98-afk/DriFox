"""跨会话动作、调度及请求生命周期回归。"""

import importlib.util


def test_action_queue():
    from app.core.conversation.action_queue import WindowActionQueue

    queue = WindowActionQueue()
    assert queue.enqueue("win", "send", {"expected_session_id": "B", "text": "B-only"})
    assert queue.enqueue("win", "new", {"expected_session_id": "A"})
    accepted = queue.enqueue("win", "new", {"expected_session_id": "B"})
    assert (accepted, len(queue.peek("win"))) == (True, 3), queue.peek("win")


def test_handoff_file(tmp_path, monkeypatch):
    from tests.plugins.test_handoff_plugin_hooks import _load_hook

    spec = importlib.util.spec_from_file_location("probe_handoff", "plugins/system-handoff/tools/update_handoff.py")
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
    from app.core.conversation import events
    from app.core.conversation.service import ConversationService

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
    from app.core.conversation import events
    from app.core.conversation.service import ConversationService

    service = ConversationService()
    service.send("A", "first")
    service.publish("A", events.QUESTION_REQUESTED, {"call_id": "Q1"})
    service.send("A", "second")
    assert service.drop_pending("A") == 1
    snapshot = service.snapshot("A")
    assert (snapshot["pending"] or {}).get("call_id") == "Q1", snapshot


def test_queue_order():
    from app.core.conversation import events
    from app.core.conversation.service import ConversationService

    service = ConversationService()
    service.policy.max_parallel_runs = 1
    service.send("old", "previous")
    service.publish("old", events.RUN_FINISHED)
    service.send("active", "running")
    service.send("first", "first")
    service.send("old", "second")
    service.publish("active", events.RUN_FINISHED)
    assert service.snapshot("first")["running"], service.snapshot("old")
