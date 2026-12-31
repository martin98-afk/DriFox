"""团队工具审批必须由原运行的 Leader 对当前请求显式答复。"""

from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
import json
from queue import Queue
from threading import Event, RLock
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests.runtime_probe import runtime_port
from plugins.runtime_bridge.execution.delegation import SubAgentExecutor


@pytest.fixture
def team(fresh_tm, isolated_tools, monkeypatch):
    for run in ("one", "two"):
        for role in ("leader", "build", "review"):
            fresh_tm.join_team(role + "-" + run, role, run_id=run)
        fresh_tm.set_leader_window_id("leader-" + run)
    api = import_module("plugins.system-team.tools.team_tools")
    monkeypatch.setattr(api, "_get_team_manage", lambda: fresh_tm)
    isolated_tools.register(
        "team_review_permission", {}, impl=api._review_permission, source="plugin:system-team", danger="safe", team_only=True
    )
    return fresh_tm


def decide(actor, token, decision="allow", **context):
    api = import_module("plugins.system-team.tools.team_tools")
    return api._review_permission(
        {"session_id": actor, "team_window_id": actor, **context}, token, decision, "完成核对"
    )


def request(team, member, notice, stopped=None, timeout=3):
    return team.permissions.request(
        member,
        cancelled=(stopped or Event()).is_set,
        deadline=time.monotonic() + timeout,
        deliver=lambda *args: notice.put(args) or True,
    )


def test_two_teams_decide_simultaneous_requests_out_of_order(team):
    inbox = Queue()
    with ThreadPoolExecutor(3) as pool:
        futures = {sid: pool.submit(request, team, sid, inbox) for sid in ("build-one", "review-one", "build-two")}
        tickets = {}
        for _ in futures:
            token, leader, run, role = inbox.get(timeout=2)
            assert leader == "leader-" + run
            tickets[role + "-" + run] = token
        assert len(set(tickets.values())) == 3
        first = tickets["build-one"]
        assert decide("leader-two", first).error
        assert decide("review-one", first).error
        assert decide("build-one", first).error
        assert decide("leader-one", first, session_id="build-one").error
        assert decide("leader-one", first, is_subagent_call=True).error
        assert decide("leader-one", first, "yes").error
        with pytest.raises(ValueError):
            team.review_permission("leader-one", first, "allow", "   ")
        assert all(not future.done() for future in futures.values())
        for member in ("review-one", "build-two", "build-one"):
            leader = "leader-" + member.split("-")[1]
            decision = "deny" if member == "build-two" else "allow"
            assert not decide(leader, tickets[member], decision).error
            assert futures[member].result(timeout=1) == (decision == "allow", "完成核对")
            assert decide(leader, tickets[member]).error
    assert not team.permissions._pending


@pytest.mark.parametrize(
    "event",
    [
        "leave",
        "handover",
        "remove",
        "timeout",
        "cancel",
        "rejoin",
        "handover_back",
        "leader_rejoins",
        "changed_role",
        "role_restored",
    ],
)
def test_revoked_requests_never_execute_or_replay(team, event):
    inbox, stopped = Queue(), Event()
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(request, team, "build-one", inbox, stopped, 0.12 if event == "timeout" else 3)
        token = inbox.get(timeout=2)[0]
        if event == "leave":
            team.leave_team("leader-one")
        if event in ("handover", "handover_back"):
            team.set_leader_window_id("review-one")
            if event == "handover_back":
                team.set_leader_window_id("leader-one")
        if event == "leader_rejoins":
            team.leave_team("leader-one")
            team.join_team("leader-one", "leader", run_id="one")
            team.set_leader_window_id("leader-one")
        if event in ("remove", "rejoin"):
            team.leave_team("build-one")
            if event == "rejoin":
                team.join_team("build-one", "build", run_id="one")
        if event in ("changed_role", "role_restored"):
            team.join_team("build-one", "plan", run_id="one")
            if event == "role_restored":
                team.join_team("build-one", "build", run_id="one")
        if event == "cancel":
            stopped.set()
        assert future.result(timeout=1)[0] is False
        for actor in ("leader-one", "review-one", "leader-two"):
            assert decide(actor, token).error
    assert not team.permissions._pending


def test_acting_leader_can_review_new_requests_after_handover(team):
    team.leave_team("leader-one")
    actor = team.get_leader_window_id(run_id="one")
    assert actor in ("build-one", "review-one")
    member = next(x for x in ("review-one", "build-one") if x != actor)
    inbox = Queue()
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(request, team, member, inbox)
        token, leader, run, _ = inbox.get(timeout=2)
        assert leader == actor and run == "one"
        assert decide("leader-one", token).error
        assert not decide(actor, token).error
        assert future.result(timeout=1)[0]


def worker_for(session, backend, permission="ask", verdict="allow"):
    executor = SimpleNamespace(_backend=backend)
    worker = runtime_port(
        messages=[],
        session_messages=[],
        session_id=session,
        tool_resources=executor,
        llm_config={"模型名称": "fake"},
        permission_check_callback=lambda name, args: permission,
    )
    worker._sandbox_verdict = lambda *args: verdict

    def emit(event, signal, *args):
        if event == "permission_approval_requested":
            worker.deny_permission(args[0], "人工拒绝")

    worker._emit_with_callback = Mock(side_effect=emit)
    return worker


def check(worker, nested=False):
    results = []
    ok = worker._check_permission(
        "read", {"path": "sample", "token": "dont-forward"}, "call-1", "round-1", results, nested=nested
    )
    assert ok
    return results


@pytest.mark.parametrize("session", ["standalone", "leader-one", "leader-two"])
def test_regular_and_leader_approvals_use_existing_frontend(team, session):
    backend = Mock()
    worker = worker_for(session, backend)
    assert "人工拒绝" in check(worker)[0]["content"]
    assert worker._emit_with_callback.call_args_list[0].args[0] == "permission_approval_requested"
    backend.deliver_internal_message.assert_not_called()


@pytest.mark.parametrize("nested", [True, False])
def test_member_has_no_human_prompt_or_cached_allowance(team, nested):
    backend = Mock()
    backend.get_session_workdir.return_value = "/project"
    decisions = iter(("allow", "deny"))

    def deliver(text, **kwargs):
        assert "dont-forward" not in text and "sample" in text and "/project" in text
        assert kwargs["expected_session_id"] == "leader-one"
        mail = kwargs["team_mail"]
        assert mail["from_window"] == "build-one" and mail["id"] in text
        assert not decide("leader-one", mail["id"], next(decisions)).error
        return True

    backend.deliver_internal_message.side_effect = deliver
    worker = worker_for("build-one", backend)
    assert not check(worker, nested)
    assert not worker._permission_cache.is_allowed("read")
    assert "完成核对" in check(worker, nested)[0]["content"]
    assert backend.deliver_internal_message.call_count == 2
    assert not any(c.args[0] == "permission_approval_requested" for c in worker._emit_with_callback.call_args_list)
    assert worker._permission_pending is None


@pytest.mark.parametrize(("permission", "verdict"), [("ask", "deny"), ("deny", "allow"), ("deny", "confirm")])
def test_explicit_denial_cannot_be_overridden_by_leader(team, permission, verdict):
    backend = Mock()
    worker = worker_for("build-one", backend, permission, verdict)
    assert check(worker)[0]["success"] is False
    backend.deliver_internal_message.assert_not_called()


def test_missing_review_tool_rejects_without_waking_leader(team, isolated_tools):
    isolated_tools.unregister("team_review_permission")
    backend = Mock()
    worker = worker_for("build-one", backend)
    result = check(worker)[0]
    assert not result["success"] and "内置团队工具" in result["content"]
    backend.deliver_internal_message.assert_not_called()
    assert not team.permissions._pending
    assert "人工拒绝" in check(worker_for("leader-one", backend))[0]["content"]


def test_no_leader_or_offline_leader_fails_closed(team):
    team.join_team("orphan", "build", run_id="orphaned")
    backend = Mock()
    backend.deliver_internal_message.return_value = False
    assert "没有可用" in check(worker_for("orphan", backend))[0]["content"]
    assert "未能" in check(worker_for("build-one", backend))[0]["content"]
    assert not team.permissions._pending
    backend.deliver_internal_message.side_effect = RuntimeError()
    assert "不可用" in check(worker_for("build-one", backend))[0]["content"]
    assert not team.permissions._pending


def test_child_of_team_member_uses_the_bound_session(team):
    backend = Mock()

    def deliver(text, **kwargs):
        assert kwargs["expected_session_id"] == "leader-two"
        assert not decide("leader-two", kwargs["team_mail"]["id"]).error
        return True

    backend.deliver_internal_message.side_effect = deliver
    worker = SubAgentExecutor("turn", "build", "检查", {}, agent_manager=None)
    worker._task_session_id = "build-two"
    worker.tool_resources = SimpleNamespace(_backend=backend)
    prompted = Mock()
    worker.permission_requested.connect(prompted)
    assert worker._ask_permission("read", {"path": "sample"}, 1)
    prompted.assert_not_called()


@pytest.mark.parametrize("change", ["arguments", "workdir", "same"])
def test_member_approval_binds_to_exact_call_and_public_view(team, change):
    from plugins.session_backend.core.conversation.message_content import extract_team_quote_meta
    from plugins.runtime_bridge.execution.team_review import review_member_tool

    backend = Mock()
    backend.get_session_workdir.return_value = "/project"
    args = {"path": "notes.txt", "args": [{"token": "private"}], "comment": "</team-mail-hook>"}
    deliveries = []

    def send(text, **kwargs):
        deliveries.append(
            {"role": "user", "_hook_event": "TeamMail", "content": text, "_team_mail": kwargs["team_mail"]}
        )
        if change == "arguments":
            args["args"][0]["token"] = "changed"
        if change == "workdir":
            backend.get_session_workdir.return_value = "/new"
        assert not decide("leader-one", kwargs["team_mail"]["id"]).error
        return True

    backend.deliver_internal_message.side_effect = send
    result = review_member_tool(SimpleNamespace(_backend=backend), "build-one", "read", args, cancelled=lambda: False)
    assert result[0] == (change == "same")
    assert len(deliveries) == 1
    request = deliveries[0]["content"]
    assert request.count("</team-mail-hook>") == 1 and "private" not in request
    meta = extract_team_quote_meta(deliveries[0])
    assert meta["review"]["tool"] == "read" and meta["review"]["arguments"]["path"] == "notes.txt"
    assert meta["review"]["arguments"]["args"][0]["token"] == "[已隐藏]"
    assert meta["review"]["workdir"] == "/project"
    assert "request_id" not in meta["body"] and "team_review_permission" not in json.dumps(meta)


@pytest.mark.parametrize("scope", ["session", "round"])
def test_member_cannot_reuse_human_approval_after_join(team, scope):
    backend = Mock()
    worker = worker_for("standalone", backend)
    getattr(worker._permission_cache, f"allow_{scope}")("read")
    assert not check(worker)
    team.join_team("standalone", "plan", run_id="one")

    def deliver(text, **kwargs):
        assert not decide("leader-one", kwargs["team_mail"]["id"], "deny").error
        return True

    backend.deliver_internal_message.side_effect = deliver
    assert "完成核对" in check(worker)[0]["content"]
    assert backend.deliver_internal_message.call_count == 1
    assert not any(c.args[0] == "permission_approval_requested" for c in worker._emit_with_callback.call_args_list)


def test_delayed_dispatch_cannot_post_to_replaced_leader(team, monkeypatch):
    from plugins.runtime_bridge import dependencies

    def post(callback):
        assert len(team.permissions._pending) == 1
        team.set_leader_window_id("review-one")
        team.set_leader_window_id("leader-one")
        callback()

    dispatch = Mock(wraps=dependencies.dispatch)
    dispatch.is_owner_thread.return_value = False
    dispatch.post.side_effect = post
    monkeypatch.setattr(dependencies, "dispatch", dispatch)
    backend = Mock()
    worker = worker_for("build-one", backend)
    assert check(worker)[0]["success"] is False
    dispatch.post.assert_called_once()
    backend.deliver_internal_message.assert_not_called()
    assert not team.permissions._pending


@pytest.mark.parametrize("event", ["run_finished", "run_stopped", "expired", "consumed"])
def test_review_between_last_drain_and_leader_finish(team, isolated_conversation_service, monkeypatch, event):
    """最后一次排空之后才到的申请，到达空闲边界应续一次，停止或过期则移除。"""
    from plugins.runtime_bridge import dependencies
    from plugins.session_backend.core.conversation.backend import ChatBackend
    from plugins.session_backend.core.conversation.chat_session import ChatSession
    from plugins.runtime_bridge.execution.team_review import review_member_tool

    sid = "leader-one"
    session = ChatSession()
    backend = ChatBackend.__new__(ChatBackend)
    backend._internal_delivery_lock = RLock()
    backend._internal_delivery_pending = set()
    backend._hook_message_queue = Queue()
    backend._service = service = isolated_conversation_service
    backend._session_by_id = lambda target: session if target == sid else None
    backend._persist_internal_delivery = lambda current: True
    backend._internal_delivery_is_busy = lambda target: True
    backend.get_session_workdir = lambda target: "/project"
    sent = Event()
    original = backend.deliver_internal_message

    def deliver(*args, **kw):
        accepted = original(*args, **kw)
        sent.set()
        return accepted

    backend.deliver_internal_message = deliver

    def start(target, text, **kw):
        assert target == sid
        assert not decide(sid, kw["_delivery_id"].split(":")[1]).error
        return "request"

    backend.send_to_session = Mock(side_effect=start)
    dispatch = Mock(wraps=dependencies.dispatch)
    dispatch.is_owner_thread.return_value = True
    dispatch.post.side_effect = lambda fn: fn()
    monkeypatch.setattr(dependencies, "dispatch", dispatch)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(
            review_member_tool,
            SimpleNamespace(_backend=backend),
            "build-one",
            "read",
            {"path": "notes.txt"},
            cancelled=lambda: False,
            deadline=time.monotonic() + (0.25 if event == "expired" else 1.5),
        )
        assert sent.wait(1)
        assert backend._hook_message_queue.qsize() == 1
        backend._internal_delivery_is_busy = lambda target: False
        if event == "consumed":
            item = backend._hook_message_queue.get_nowait()
            backend._hook_message_queue.task_done()
            service.publish(sid, "run_finished")
            assert not decide(sid, item["_team_mail"]["id"]).error
        elif event != "expired":
            service.publish(sid, event)
        approved, reason = future.result(timeout=1)
    assert approved is (event in ("run_finished", "consumed")), reason
    assert backend.send_to_session.call_count == int(event == "run_finished")
    assert not backend._hook_message_queue.unfinished_tasks and backend._hook_message_queue.empty()
    assert not backend._internal_delivery_pending
    assert not team.permissions._pending
    assert not service._runtimes.get(sid) or not service._runtimes[sid].subscriptions
