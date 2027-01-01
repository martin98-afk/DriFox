"""后台流式会话的活动表与轮次隔离，无需绑定前台窗口。"""

import pytest

from plugins.session_backend.core.conversation.runtime import RuntimePolicy
from plugins.session_backend.core.conversation.service import ConversationService
from plugins.session_events import events as ev
from plugins.session_events.activity import ActivityState


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setattr(ConversationService, "_instance", None)
    return ConversationService.get_instance()


def test_singleton(service):
    assert ConversationService.get_instance() is service


def test_empty_activity(service):
    assert service.list_active() == []


def test_unknown_session_has_no_stream_or_runner(service):
    assert service.activity("missing") is None
    assert service.runner_of("missing") is None
    snapshot = service.snapshot("missing")
    assert snapshot["running"] is False
    assert snapshot["request_id"] == ""
    assert snapshot["seq"] == 0
    assert service.list_active() == []


def test_background_streams_finish_independently():
    started = []
    service = ConversationService(
        policy=RuntimePolicy(max_parallel_runs=2),
        dispatcher=lambda sid, req: started.append((sid, req.request_id)),
    )
    first = service.send("a", "问题一")
    second = service.send("b", "问题二")
    assert started == [("a", first), ("b", second)]
    for sid, request_id in started:
        service.publish(sid, ev.STREAM_STARTED, {"request_id": request_id})
        service.publish(sid, ev.STREAM_CHUNK, {"request_id": request_id, "text": sid})
    rows = {row.session_id: row.request_id for row in service.list_active() if row.state is ActivityState.RUNNING}
    assert rows == {"a": first, "b": second}

    service.publish("a", ev.RUN_FINISHED, {"request_id": first, "ok": True})
    assert service.activity("a") is None
    assert [row.session_id for row in service.list_active()] == ["b"]
    before = service.snapshot("b")
    assert before["running"] and before["request_id"] == second
    stale = service.publish("b", ev.RUN_FINISHED, {"request_id": first, "ok": True})
    assert stale["stale"] and service.snapshot("b") == before
    service.publish("b", ev.RUN_STOPPED, {"request_id": second})
    assert service.list_active() == []
    assert not service.snapshot("b")["running"]
