"""Stopping a runner reports the original member to the backend mail consumer."""

from contextlib import nullcontext
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock

from plugins.session_backend.core.conversation.backend import ChatBackend


def test_stop_releases_unanswered_mail_without_a_qt_window(fresh_tm):
    tm = fresh_tm
    for sid in ("leader", "build"):
        tm.join_team(sid, sid, run_id="run")
    mail = tm.send_task("leader", "leader", "build@build", "核对", from_run_id="run", to_run_id="run")
    assert tm.mark_mail_running(mail, "build")
    plugin = import_module("plugins.system-team.services.delivery")
    send = Mock()
    delivery = plugin.TeamDelivery(
        manager=lambda: tm, lookup=lambda sid: None, owned=lambda sid: True,
        register=Mock(), busy=lambda sid: False, send=send,
        responded=lambda session, mail: False, result=lambda session: "",
    )
    runner = SimpleNamespace(engine=object(), session=SimpleNamespace(messages=[]))
    service = SimpleNamespace(stopping_runner=lambda sid, runner: nullcontext("req"))
    backend = SimpleNamespace(
        _ui_session_id="build", owns_session=lambda sid: True, _session_runners={"build": runner},
        _service_instance=lambda: service, _end_approval=Mock(), _team_delivery=delivery,
    )
    stop = Mock()
    ChatBackend._stop_bound_engine(backend, stop)
    stop.assert_called_once_with(runner.engine)
    delivery.scan()
    assert tm.get_pending_tasks("build")[0]["id"] == mail
    assert not tm.get_running_tasks("build")
    send.assert_not_called()
