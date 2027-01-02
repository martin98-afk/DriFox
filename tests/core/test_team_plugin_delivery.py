from importlib import import_module
from types import SimpleNamespace


worker = import_module("plugins.system-team.services.delivery")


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
