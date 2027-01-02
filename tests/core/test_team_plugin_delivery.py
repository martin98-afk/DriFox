from importlib import import_module
from types import SimpleNamespace


worker = import_module("plugins.tool_backend.team.delivery")


def test_original_queue_is_claimed_serially_without_window(fresh_tm):
    tm = fresh_tm
    for sid in ("leader", "build", "review"):
        tm.join_team(sid, sid, run_id="run")
    queued = [tm.send_task("leader", "leader", f"{sid}@{sid}", "test", from_run_id="run", to_run_id="run")
              for sid in ("build", "review", "build")]
    submitted = []
    owned = set()
    busy = set()
    records = {sid: {"session_id": sid, "team_run_id": "run", "agent_name": sid}
               for sid in ("build", "review")}

    def send(sid, mail):
        assert sid in owned and tm.get_running_tasks(sid)[0]["id"] == mail["id"]
        busy.add(sid)
        submitted.append(mail["id"])
        return True

    delivery = worker.TeamDelivery(
        manager=lambda: tm, lookup=lambda sid: records.get(sid), owned=owned.__contains__,
        register=lambda rec: owned.add(rec["session_id"]), busy=busy.__contains__, send=send,
        responded=lambda session, mail: mail["id"] in session.messages,
        result=lambda session: "done",
    )
    delivery.scan()
    assert submitted == queued[:2]
    delivery.scan()
    assert submitted == queued[:2]
    busy.remove("build")
    delivery._settle("build", "stream_finished", SimpleNamespace(messages=[queued[0]]))
    delivery.scan()
    assert submitted == queued
    assert tm.get_mailbox_mails("build")[0]["status"] == "done"
    busy.remove("build")
    delivery._settle("build", "error", SimpleNamespace(messages=[]))
    delivery.scan()
    assert submitted == queued
    assert tm.get_pending_tasks("build")[0]["id"] == queued[-1]
    delivery.retry("build")
    delivery.scan()
    assert submitted == [*queued, queued[-1]]


def test_management_view_does_not_read_synchronously_or_show_a_stale_dialog():
    from plugins.qt_frontend.capabilities.team_controls import team_controls

    pending = []
    received = []
    host = SimpleNamespace(_current_session_id="first", _attachments=[], input_area=SimpleNamespace(toPlainText=lambda: "draft"))
    host.window = lambda: SimpleNamespace(get_current_window=lambda: host)
    host.backend = SimpleNamespace(query_team_management=lambda sid, callback: pending.append((sid, callback)))
    # No session manager or synchronous backend method is available in this test.
    describe = team_controls(host)["describe"]
    describe("first", lambda state, error: received.append((state, error)))
    assert pending[0][0] == "first" and not received
    host._current_session_id = "second"
    pending.pop()[1]({"run_id": "old"}, None)
    assert received[0][0] is None and isinstance(received[0][1], ValueError)
    describe("second", lambda state, error: received.append((state, error)))
    pending.pop()[1]({"run_id": "new"}, None)
    assert received[1] == ({"run_id": "new", "has_draft": True}, None)


def test_backend_delivery_lease_owns_single_registry_and_last_client_closes(fresh_tm, monkeypatch):
    from plugins.session_backend.dependencies import team_delivery

    registry = worker.DeliveryRegistry()
    monkeypatch.setattr(worker, "_registry", registry)
    ticks = []
    callbacks = dict(manager=lambda: fresh_tm, lookup=lambda sid: None, owned=lambda sid: False,
                     register=lambda record: None, busy=lambda sid: False, send=lambda sid, mail: False,
                     responded=lambda session, mail: False, result=lambda session: "", schedule=lambda _, cb: ticks.append(cb))
    one = team_delivery.attach(object(), **callbacks)
    two = team_delivery.attach(object(), **callbacks)
    backend_worker = registry._worker
    assert backend_worker and len(registry._clients) == 2 and len(ticks) == 1
    assert not hasattr(one, "attach") and not hasattr(one, "scan")
    one.close()
    one.close()
    assert len(registry._clients) == 1 and registry._worker is backend_worker and not backend_worker._closed.is_set()
    two.close()
    assert registry._worker is None and backend_worker._closed.is_set()
    ticks.pop()()
    assert not ticks


def test_delivery_runtime_roles_not_exposed_to_ui_or_wrong_backend():
    import pytest
    from drifox_zero.application import _Link
    from plugins.model_backend.dependencies import team_mail_inject
    from plugins.session_backend.dependencies import team_delivery

    registry_port = "service.tool_service:team_delivery"
    injection_port = "service.tool_service:team_mail_inject"
    for plugin in ("qt_frontend", "system-team", "model_backend"):
        with pytest.raises(PermissionError):
            _Link(registry_port, plugin)("attach")
    for plugin in ("qt_frontend", "system-team", "session_backend"):
        with pytest.raises(PermissionError):
            _Link(injection_port, plugin)(None, "", "")
    with pytest.raises(AttributeError):
        getattr(team_delivery, "registry")
    assert team_mail_inject(None, "", "", content=None, envelope=None, wrap=None, append=None) is None


def test_release_team_delivery_preserves_old_live_backend_generation():
    from unittest.mock import Mock
    from plugins.session_backend.core.conversation.backend import ChatBackend

    old_worker, old_registry = Mock(), Mock()
    old = SimpleNamespace(_team_delivery=old_worker, _team_delivery_registry=old_registry)
    ChatBackend._release_team_delivery(old)
    ChatBackend._release_team_delivery(old)
    old_registry.detach.assert_called_once_with(old)
    old_worker.close.assert_not_called()
    new_lease = Mock()
    new = SimpleNamespace(_team_delivery=new_lease)
    ChatBackend._release_team_delivery(new)
    ChatBackend._release_team_delivery(new)
    new_lease.close.assert_called_once_with()
