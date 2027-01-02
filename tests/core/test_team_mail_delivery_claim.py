"""Qt 目录回调和模型边界轮询竞争时，一封邮件只允许一个消费者。"""

from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.model_backend.inference.model_exchange import ModelExchange
from plugins.qt_frontend.main_widget import OpenAIChatToolWindow


@pytest.fixture
def members(fresh_tm):
    for mid in ("leader", "window", "background"):
        fresh_tm.join_team(mid, mid, run_id="run")
    return fresh_tm


def send(manager, member, text):
    return manager.send_task("leader", "leader", member + "@" + member, text, from_run_id="run", to_run_id="run")


def make_worker(session="background"):
    backend = SimpleNamespace(_window_id="window", _hook_message_queue=Queue())
    return ModelExchange(
        messages=[],
        session_messages=[],
        session_id=session,
        tool_resources=SimpleNamespace(_backend=backend),
        llm_config={"模型名称": "fake"},
    )


def test_mail_has_one_consumer_and_stale_observation_does_not_reopen_done(members):
    token = send(members, "background", "核对")
    barrier = Barrier(8)

    def attempt(_):
        barrier.wait(3)
        return members.mark_mail_running(token, "background")

    with ThreadPoolExecutor(8) as pool:
        assert list(pool.map(attempt, range(8))).count(True) == 1
    assert len(members.get_running_tasks("background")) == 1
    members.mark_mail_pending(token, "background")
    assert members.mark_mail_running(token, "background")
    members.mark_mail_done(token, "background", "完成")
    assert not members.mark_mail_running(token, "background")
    assert members.get_mailbox_mails("background")[0]["status"] == "done"


def test_worker_fallback_uses_own_session_and_same_bounded_body(members):
    send(members, "window", "前台的消息")
    token = send(members, "background", "长邮件" * 3000)
    target = []
    make_worker("unrelated")._inject_pending_hook_messages(target)
    assert not target
    worker = make_worker()
    worker._inject_pending_hook_messages(target)
    assert len(target) == 1
    msg = target[0]
    assert msg["_team_mail"]["id"] == token
    assert msg["_delivery_id"] == "team-mail:" + token
    assert "前台" not in msg["content"] and "read_mail" in msg["content"]
    assert len(msg["content"]) < 4500
    assert members.get_pending_tasks("window")
    assert members.get_running_tasks("background")[0]["id"] == token


def test_rejected_injection_releases_claim_for_retry(members, monkeypatch):
    token = send(members, "background", "核对")
    worker = make_worker()
    monkeypatch.setattr(worker, "_append_injected_messages_transactional", Mock(side_effect=RuntimeError("busy")))
    worker._inject_pending_hook_messages([])
    assert members.get_pending_tasks("background")[0]["id"] == token
    backend = SimpleNamespace(deliver_internal_message=Mock(return_value=False), queue_hook=Mock(return_value=False))
    ui = SimpleNamespace(_get_team_manager=lambda: members, backend=backend, _schedule_pending_recheck=Mock())
    stale = members.get_pending_tasks("background")[0]
    OpenAIChatToolWindow._inject_team_mail_as_hook(ui, stale, "background")
    assert members.get_pending_tasks("background")[0]["id"] == token
    assert members.mark_mail_running(token, "background")
    backend.deliver_internal_message.reset_mock()
    OpenAIChatToolWindow._inject_team_mail_as_hook(ui, stale, "background")
    backend.deliver_internal_message.assert_not_called()
    assert members.get_running_tasks("background")[0]["id"] == token


def test_legacy_marker_never_acknowledges_different_letter():
    legacy = {
        "role": "user",
        "_hook_event": "TeamMail",
        "content": "📨 **来自 [plan@0001] 的任务邮件：**\n\n上一次任务",
    }
    session = SimpleNamespace(messages=[legacy, {"role": "assistant", "content": "已完成"}])
    check = OpenAIChatToolWindow._mail_was_responded
    mail = {"id": "mail_new", "from_agent": "plan", "from_window": "0001", "body": "下一次任务"}
    assert not check(None, session, mail)
    assert check(None, session, dict(mail, body="上一次任务"))


def test_switch_while_handling_mail_never_reuses_previous_members_lock_or_context(members, qapp):
    ui = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    ui._team_processing_sessions = set()
    ui._team_mail_ctx = {}
    ui._get_team_manager = lambda: members
    ui._is_streaming = False
    ui._current_session_id = "background"
    ui._finalize_single_team_mail = Mock(return_value=True)
    ui._finalize_injected_team_mails = Mock()
    first = send(members, "background", "后台核对")
    second = send(members, "window", "前台核对")

    def process(mail, mid):
        assert members.mark_mail_running(mail["id"], mid)
        ctx = {"mail": mail}
        ui._team_mail_ctx[mid] = ctx
        ui._current_team_mail = ctx

    ui._process_team_task = process
    ui._check_and_process_pending()
    assert ui._team_processing and ui._current_team_mail["mail"]["id"] == first
    ui._current_session_id = "window"
    assert not ui._team_processing and ui._current_team_mail is None
    ui._on_task_stream_finished()
    ui._finalize_single_team_mail.assert_not_called()
    ui._check_and_process_pending()
    assert ui._team_processing and ui._current_team_mail["mail"]["id"] == second
    ui._on_team_session_terminal("background")
    assert ui._team_processing and ui._current_team_mail["mail"]["id"] == second
    assert ui._team_processing_sessions == {"window"}
    ui._current_session_id = "background"
    assert not ui._team_processing and ui._current_team_mail is None


def test_finish_does_not_finalize_next_queued_mail_in_the_previous_turn(members, qapp):
    ui = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    ui._current_session_id = "window"
    ui._team_processing_sessions = set()
    ui._team_mail_ctx = {}
    ui._is_streaming = False
    ui._get_team_manager = lambda: members
    ui._mail_was_responded = lambda session, mail: mail["id"] == first
    ui._last_non_hook_assistant_text = lambda session: "已完成"
    ui.backend = SimpleNamespace(get_current_session=lambda mid: object())

    def start(mail, mid):
        assert members.mark_mail_running(mail["id"], mid)
        ui._current_team_mail = {"mail": mail}

    ui._process_team_task = start
    first = send(members, "window", "第一封")
    ui._check_and_process_pending()
    previous = ui._current_team_mail
    second = send(members, "window", "第二封")
    ui._on_task_stream_finished()
    ui._finalize_injected_team_mails()
    ui._is_destroyed = False
    ui._delayed_team_mail_lock_guard("window", previous)
    assert [m["id"] for m in members.get_running_tasks("window")] == [second]
    assert not members.get_pending_tasks("window")
    assert ui._current_team_mail["mail"]["id"] == second
    assert ui._team_processing


@pytest.mark.parametrize("mid", ["window", "background"])
def test_previous_terminal_preserves_accepted_mail_followup_until_its_own_completion(members, qapp, mid):
    from plugins.session_backend.core.conversation.service import ConversationService
    from plugins.session_events import events as ev

    started = []
    svc = ConversationService()
    svc.attach_runner(mid, SimpleNamespace(start=lambda req: started.append(req) or True))
    first = svc.send(mid, "此前独立的用户请求")
    token = send(members, mid, "待处理任务")
    (mail,) = members.get_pending_tasks(mid)
    assert members.mark_mail_running(token, mid)
    svc.send(mid, "队列任务", request_id="queued-mail", followup=True, _team_mail={"id": token}, _hook_event="TeamMail")

    ui = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    ui._current_session_id = "window"
    ui._team_processing_sessions = {mid}
    ctx = {"mail": mail}
    ui._team_mail_ctx = {mid: ctx}
    ui._pending_message_queue = [{
        "id": "queued-mail", "session_id": mid, "state": "queued", "input_meta": {"_team_mail": {"id": token}},
    }]
    ui._is_streaming = False
    ui._get_team_manager = lambda: members
    session = SimpleNamespace(messages=[])
    ui.backend = SimpleNamespace(get_current_session=lambda _mid: session, session_snapshot=svc.snapshot)

    def restart(task, member):
        # 旧行为会将已受理的邮件错误退回 pending，随即被再次领取并生成第二条续发。
        assert members.mark_mail_running(task["id"], member)
        svc.send(member, "重复的队列任务", followup=True, _team_mail={"id": task["id"]}, _hook_event="TeamMail")

    ui._process_team_task = restart
    ui._on_task_stream_finished(mid)
    ui._finalize_injected_team_mails(mid)
    assert [m["id"] for m in members.get_running_tasks(mid)] == [token]
    assert not members.get_pending_tasks(mid)
    assert svc.snapshot(mid)["pending_turn_ids"] == ["queued-mail"]
    assert ui._team_mail_ctx[mid] is ctx and mid in ui._team_processing_sessions

    # 后端真实续发。即便后台开始事件没到达窗口、旧本地队列卡尚未刷新，
    # 已出队邮件的自身终态也必须按真实响应结算，不得继续被当成等待续发。
    svc.publish(mid, ev.RUN_FINISHED, {"request_id": first, "ok": True})
    assert [req.request_id for req in started] == [first, "queued-mail"]
    # 上一轮后台落盘完成的通知可能在新邮件已经出队后才到达前端。
    # 即使旧队列卡已消失，不能将这封新邮件误结算或重入队。
    ui._pending_message_queue.clear()
    ui._on_team_session_terminal(mid, "stream_finished", first)
    assert [m["id"] for m in members.get_running_tasks(mid)] == [token]
    assert not members.get_pending_tasks(mid)
    assert not svc.snapshot(mid)["pending_turn_ids"]
    assert ui._team_mail_ctx[mid] is ctx
    session.messages = [
        {"role": "user", "content": "队列任务", "_hook_event": "TeamMail", "_team_mail": mail},
        {"role": "assistant", "content": "任务完成"},
    ]
    assert ui._mail_was_responded(session, mail)
    ui._on_team_session_terminal(mid, "stream_finished", "queued-mail")
    assert not members.get_running_tasks(mid) and not members.get_pending_tasks(mid)
    assert members.get_mailbox_mails(mid)[0]["status"] == "done"
    assert mid not in ui._team_mail_ctx and mid not in ui._team_processing_sessions
    svc.publish(mid, ev.RUN_FINISHED, {"request_id": "queued-mail", "ok": True})
    assert [req.request_id for req in started] == [first, "queued-mail"]


@pytest.mark.parametrize("mid", ["window", "background"])
def test_failed_model_pauses_unanswered_mail_and_releases_member(members, qapp, mid):
    ui = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    ui._current_session_id = "window"
    ui._team_processing_sessions = {mid}
    ui._is_streaming = False
    ui._get_team_manager = lambda: members
    ui._session_is_running = lambda _: False
    ui.backend = SimpleNamespace(
        get_current_session=lambda mid: SimpleNamespace(messages=[])
    )
    ui._check_and_process_pending = Mock()
    token = send(members, mid, "未收到回复")
    (mail,) = members.get_pending_tasks(mid)
    assert members.mark_mail_running(token, mid)
    members.set_member_runtime_status(mid, "busy")
    ui._team_mail_ctx = {mid: {"mail": mail}}
    ui._on_team_session_terminal(mid, "error")
    ui._on_team_session_terminal(mid, "error")
    assert not ui._team_processing_sessions and not ui._team_mail_ctx
    assert not members.get_running_tasks(mid)
    assert [m["id"] for m in members.get_pending_tasks(mid)] == [token]
    assert members.get_member_runtime_status(mid) == "idle"
    assert mid in ui._team_mail_errors
    ui._check_and_process_pending.assert_not_called()
    ui._current_session_id = mid
    ui._is_destroyed = False
    ui.backend.team_delivery_failures = lambda: [mid]
    ui.backend.retry_team_delivery = Mock()
    ui._on_error_retry_requested()
    ui.backend.retry_team_delivery.assert_called_once_with(mid)
    ui._check_and_process_pending.assert_not_called()
