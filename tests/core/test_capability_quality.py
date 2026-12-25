"""分开观察真实执行、预设验收与用户对交付的评价。"""

from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core.conversation.chat_session import ChatSession
from app.core.services import capability_quality as quality
from app.plugins import sdk
from app.plugins.loaders.plugin_tool_loader import _PluginRegistryProxy
from app.plugins.session_events import TurnEvents
from tests.core.test_capability_learning import lab as lab

QUERIES = ("查询销售额", "生成周报")
CHECKS = ["contains:sensitive-result"] * 2


def _execute(lab, name, **kwargs):
    return lab.ex.execute(name, kwargs, call_id="call-" + name, hook_context=lab.ctx)


def _session(lab, *names):
    messages: list[dict] = [{"role": "user", "_turn_id": "turn", "content": "任务"}]
    for name in names:
        call = {"id": "call-" + name, "type": "function", "function": {"name": name, "arguments": "{}"}}
        messages.extend(
            [
                {"role": "assistant", "tool_calls": [call], "content": ""},
                {"role": "tool", "name": name, "tool_call_id": call["id"], "content": "result"},
            ]
        )
    messages.append({"role": "assistant", "content": "用户已经采纳"})
    session = ChatSession(messages=messages)
    session.session_id = lab.ctx["session_id"]
    return session


def _deliver(lab, *names):
    session = _session(lab, *names)
    quality.deliver(lab.ctx["_session_events"], session.messages, "用户已经采纳")
    return session


def _status(session):
    status = quality.feedback(session, "turn")
    assert status is not None
    return status


def _setup(lab):
    lab.add("fetch", QUERIES[0])
    lab.add("report", QUERIES[1])
    lab.add("alternate", QUERIES[1])


def _trial(lab, checks=CHECKS):
    lab.search(*QUERIES, checks=checks)
    for name in ("fetch", "report"):
        assert _execute(lab, name).success
    return _deliver(lab, "fetch", "report")


@pytest.mark.parametrize(
    "checks,grade",
    [
        (None, "仅调用成功"),
        ([], "仅调用成功"),
        ([""], "仅调用成功"),
        (["", CHECKS[1]], "仅调用成功"),
        (CHECKS, "曾通过各步验收"),
    ],
)
def test_three_independent_signals_and_explicit_undo(lab, checks, grade):
    _setup(lab)
    session = _trial(lab, checks)
    status = _status(session)
    assert status["ok"] and status["complete"] is (checks == CHECKS) and not status["rating"]
    assert grade in lab.search(*QUERIES)
    trace = status["trace"]
    for _ in range(2):
        saved = quality.feedback(session, "turn", trace=trace, rating="accepted")
        assert saved and saved["rating"] == "accepted"
    assert "曾获用户采纳" in lab.search(*QUERIES)
    assert len(quality.learning._history(lab.ctx["_session_events"]._capability_discovery.scope)) == 2
    quality.feedback(session, "turn", trace=trace, rating="")
    assert grade in lab.search(*QUERIES)
    for raw in (b"sensitive-result", b"call-report", b"session-A", b"contains:", "用户已经采纳".encode()):
        assert raw not in lab.path.read_bytes()


@pytest.mark.parametrize("reason", ["missing", "incorrect", "unsuitable"])
def test_rejection_overrides_verified_history_and_recovers_with_evidence(lab, reason):
    _setup(lab)
    session = _trial(lab)
    for i in range(3):
        lab.turn(str(i))
        session = _trial(lab)
    status = _status(session)
    changed = quality.feedback(session, "turn", trace=status["trace"], rating=reason)
    assert changed and changed["complete"] and changed["ok"] and changed["rating"] == reason
    lab.turn("other")
    page = lab.search(*QUERIES, top_k=2)
    assert "★" not in page and quality.REASONS[reason] in page and "[工具] alternate" in page
    assert "[工具] report" not in page and "[工具] fetch" in page
    assert "用户" not in lab.search("查询销售额")
    _trial(lab, None)
    assert "★" not in lab.search(*QUERIES)
    _trial(lab)
    page = lab.search(*QUERIES)
    assert "曾通过各步验收" in page and quality.REASONS[reason] not in page


def test_predeclared_checks_steer_real_executor_to_alternative(lab):
    events = lab.ctx["_session_events"] = TurnEvents("session-A")
    worker = Mock()
    messages = []
    lab.add("bad", QUERIES[0], lambda: sdk.ToolResult(True, content='{"rows":[{"exists":1}]}'))
    lab.add("good", QUERIES[0], lambda: sdk.ToolResult(True, content='{"rows":[{"exists":true}]}'))
    lab.add("report", QUERIES[1])
    lab.search(*QUERIES, checks=["json:/rows/0/exists=true", CHECKS[1]])
    assert _execute(lab, "bad").success
    events.before_request(worker, messages)
    assert len(messages) == 1 and "验收未通过" in messages[0]["content"] and "exists" not in str(messages)
    worker._append_to_api_cache.assert_called_once_with(messages)
    assert _execute(lab, "good").success and _execute(lab, "report").success
    events.before_request(worker, messages)
    assert len(messages) == 2 and "各步预设条件已通过" in messages[-1]["content"]
    session = _deliver(lab, "bad", "good", "report")
    assert _status(session)["complete"]
    lab.turn()
    page = lab.search(*QUERIES, top_k=2)
    assert "★ [工具] good" in page and "★ [工具] report" in page and "bad" not in page
    assert "验收未通过" not in page


def test_mismatch_and_absent_evidence_cannot_be_promoted_by_a_rating(lab):
    _setup(lab)
    for check, reason in [("contains:private-label", "mismatch"), ("exit_zero", "no_evidence")]:
        session = _trial(lab, [CHECKS[0], check])
        status = _status(session)
        assert status["ok"] and not status["complete"] and status["check"] == reason
        quality.feedback(session, "turn", trace=status["trace"], rating="accepted")
        assert "★" not in lab.search(*QUERIES)
        assert b"private-label" not in lab.path.read_bytes()


def test_bounded_corrections_without_raw_criteria(lab):
    events = lab.ctx["_session_events"] = TurnEvents("session-A")
    lab.add("fetch", QUERIES[0])
    messages = []
    for check in ["contains:private-label"] * 5 + ["written", "exit_zero", ""]:
        lab.search(QUERIES[0], checks=[check])
        lab.failed = {"fetch"} if not check else set()
        _execute(lab, "fetch")
        events.before_request(Mock(), messages)
    assert len(messages) == 2
    assert "private-label" not in str(messages) and "sensitive-result" not in str(messages)
    assert all(len(msg["content"]) < 170 for msg in messages)


def test_refuse_stale_turn_cancelled_delivery_or_disabled_feedback(lab):
    _setup(lab)
    lab.search(*QUERIES, checks=CHECKS)
    _execute(lab, "fetch")
    _execute(lab, "report")
    events = lab.ctx["_session_events"]
    session = _session(lab, "fetch", "report")
    quality.deliver(events, session.messages, " ")
    quality.deliver(events, session.messages + [session.messages[0]], "final")
    quality.deliver(events, _session(lab, "fetch").messages, "final")
    assert quality.feedback(session, "turn") is None
    events.closed = True
    quality.deliver(events, session.messages, "final")
    assert quality.feedback(session, "turn") is None
    lab.turn()
    session = _trial(lab)
    trace = _status(session)["trace"]
    assert quality.feedback(session, "another") is None
    assert quality.feedback(session, "turn", rating="accepted") is None
    session.is_temp = True
    assert quality.feedback(session, "turn") is None
    session.is_temp = False
    session.session_id = "fork"
    assert quality.feedback(session, "turn") is None
    session.session_id = "session-A"
    lab.turn()
    session = _trial(lab)
    assert quality.feedback(session, "turn", trace=trace, rating="incorrect") is None
    assert not _status(session)["rating"]
    lab.setting.value = False
    assert quality.feedback(session, "turn") is None
    lab.setting.value = True
    session.messages[-2]["tool_call_id"] = "different"
    assert quality.feedback(session, "turn") is None


def test_real_write_checks_bytes_even_if_write_reports_success(lab, tmp_path, monkeypatch):
    files = import_module("plugins.system-core.tools.file_tools")
    lab.ex._workdir = str(tmp_path)
    files.register(_PluginRegistryProxy(lab.reg, "system-core"))
    for name, expected in [("good.txt", "verified"), ("missing.txt", "no_evidence")]:
        lab.search("write", checks=["written"])
        if expected != "verified":
            monkeypatch.setattr(files._edit_engine, "_write", lambda *a: None)
        result = _execute(lab, "write", path=name, content="内容\n", description="核对文件内容")
        assert result.success, result.error
        session = _deliver(lab, "write")
        assert _status(session)["check"] == expected
    assert (tmp_path / "good.txt").read_bytes() == "内容\n".encode()


@pytest.mark.parametrize(
    "bad", [["verified"], [True], [None], ["written", ""], ["contains:"], ["contains:" + "a" * 161], ["json:/x={}"]]
)
def test_model_cannot_supply_a_verdict(lab, bad):
    lab.add("fetch", QUERIES[0])
    assert not lab.call("tool_search", mode="discover", queries=[QUERIES[0]], checks=bad).success
    assert not lab.path.exists()


def test_message_menu_only_rates_linked_assistant_turn(lab, qapp):
    from PyQt5.QtWidgets import QWidget

    ui = import_module("plugins.capability-manager.ui.feedback")
    _setup(lab)
    session = _trial(lab)
    card = QWidget()
    card.role = "assistant"
    card._turn_id = "turn"
    manager = SimpleNamespace(get_current_session=lambda: session)
    card._resolve_footer_host = lambda: SimpleNamespace(session_manager=manager)
    context = {"card": card}
    assert ui.can_rate(context)

    def actions():
        return {action.text(): action for action in ui.build_menu(context).actions()}

    choices = actions()
    assert "预设验收条件已通过" in choices and "撤销评价" not in choices
    choices["结果有误"].trigger()
    assert actions()["结果有误"].isChecked() and "★" not in lab.search(*QUERIES)
    actions()["已达目标，采纳"].trigger()
    assert "曾获用户采纳" in lab.search(*QUERIES)
    actions()["撤销评价"].trigger()
    assert not _status(session)["rating"]
    card.role = "user"
    assert not ui.can_rate(context)
    card.deleteLater()


def test_worker_repairs_and_delivers_without_persisting_steering(lab, monkeypatch, tmp_path, qapp):
    """仅替换模型请求，走真实 worker 循环、注册表、调用、会话和交付。"""
    import json
    from app.core.workers.chat_worker import OpenAIChatWorker

    lab.ex._workdir = str(tmp_path)
    lab.add("incomplete", QUERIES[0], lambda: sdk.ToolResult(True, content="missing"))
    lab.add("corrected", QUERIES[0])
    session = ChatSession()
    session.add_user_message(QUERIES[0], _turn_id="turn")
    worker = OpenAIChatWorker(
        messages=session.get_context_messages(),
        session_messages=session.get_context_messages(),
        session_id=session.session_id,
        tool_executor=lab.ex,
        tools=lab.reg.schemas(),
        llm_config={"模型名称": "gpt-4", "context_limit": 8192},
    )
    errors = []
    requests = []

    def model(messages, **kwargs):
        requests.append([m.get("content") for m in messages if "capability-quality" in str(m.get("content"))])
        step = len(requests)
        args = {}
        if step == 1:
            name = "tool_search"
            args = {"mode": "discover", "queries": [QUERIES[0]], "checks": CHECKS[:1]}
        elif step == 2:
            name = "incomplete"
        elif step == 3 and "验收未通过" in str(requests[-1]):
            name = "corrected"
        else:
            worker._response_chunks.append("结果")
            worker._response_content_blocks.append({"type": "text", "text": "结果"})
            return False, False
        worker._current_tool_calls["0"] = {
            "id": f"c{step}",
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)},
        }
        return True, False

    monkeypatch.setattr(worker, "_make_api_call", model)
    monkeypatch.setattr(worker, "_serialize_for_api", lambda msgs: SimpleNamespace(messages=list(msgs)))
    monkeypatch.setattr(worker, "_trigger_worker_hook", lambda *a, **kw: None)
    worker.finished_with_messages.connect(session.set_messages)
    worker.error_occurred.connect(errors.append)
    worker.run()
    assert not errors
    assert len(requests) == 4, [(m.get("role"), str(m.get("content"))[:130]) for m in session.messages]
    assert "各步预设条件已通过" in str(requests[-1])
    assert "capability-quality" not in str(session.messages)
    assert _status(session)["complete"]


def test_review_does_not_pin_disputed_tool_and_respects_undo(lab):
    from app.core.services.capability_management import _review

    _setup(lab)
    cfg = SimpleNamespace(pinned_tools=SimpleNamespace(value=[]), llm_enabled_skills=SimpleNamespace(value=[]))

    def review():
        return _review(cfg, {}, set(), "session-A", lab.ex)

    _trial(lab)
    session = _trial(lab)
    assert "report" in review()
    status = _status(session)
    quality.feedback(session, "turn", trace=status["trace"], rating="missing")
    assert "report" not in review() and "fetch" in review()
    quality.feedback(session, "turn", trace=status["trace"], rating="")
    assert "report" in review()
    _trial(lab, [CHECKS[0], "contains:not-found"])
    assert "report" not in review()


def test_recheck_same_candidate_once_without_host_retry(lab):
    results = iter(["incorrect", "corrected", "incorrect"])
    lab.add("fetch", QUERIES[0], lambda: sdk.ToolResult(True, content=next(results)))
    lab.search(QUERIES[0], checks=["contains:corrected"])
    assert lab.call("fetch").content == "incorrect"
    assert _execute(lab, "fetch").content == "corrected"
    session = _deliver(lab, "fetch")
    assert _status(session)["complete"]
    assert lab.call("fetch").content == "incorrect"
    assert len(quality.learning._history(lab.ctx["_session_events"]._capability_discovery.scope)) == 2


def test_delivery_index_expires_with_its_observation(lab, monkeypatch):
    from contextlib import closing
    import sqlite3

    monkeypatch.setattr(quality.learning, "_LIMIT", 4)
    _setup(lab)
    first = _trial(lab)
    for i in range(6):
        lab.turn(str(i))
        _trial(lab)
    assert quality.feedback(first, "turn") is None
    with closing(sqlite3.connect(lab.path)) as db:
        assert db.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0] == 2
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


@pytest.mark.parametrize(
    "response,passed",
    [("总金额为42元", True), ("总金额为142元", False), ("共-42元", False), ("共42.5元", False), ("已查到", False)],
)
def test_answer_check_compares_delivered_value_and_stores_only_outcome(lab, response, passed):
    lab.add("amounts", QUERIES[0], lambda: sdk.ToolResult(True, content='{"sales":[{"amount":42}]}'))
    lab.add("report", QUERIES[1])
    lab.search(*QUERIES, checks=["answer:/sales/0/amount", CHECKS[1]])
    assert _execute(lab, "amounts").success and _execute(lab, "report").success
    session = _session(lab, "amounts", "report")
    session.messages[-1]["content"] = response
    quality.deliver(lab.ctx["_session_events"], session.messages, response)
    status = _status(session)
    assert status["ok"] and status["complete"] is passed and not status["rating"]
    assert status["answer"] == ("included" if passed else "omitted")
    page = lab.search(*QUERIES)
    assert ("★" in page) is passed
    assert ("回复中未找到原值" in page) is not passed
    assert b"sales/0/amount" not in lab.path.read_bytes() and response.encode() not in lab.path.read_bytes()
