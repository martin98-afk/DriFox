"""团队邮件仅在展示时转为引用，保留问答轮次和稳定的会话身份。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.session_backend.core.conversation import message_content as messages
from plugins.session_backend.core.conversation.backend import _format_hook_output
from plugins.session_backend.core.conversation.projection import current_round

SENDER = "sender-membership-0001"
RECEIVER = "receiver-membership-0002"
MAIL = {
    "id": "letter-1",
    "from_agent": "plan",
    "from_window": SENDER,
    "from_run_id": "team-A",
    "to_window": RECEIVER,
    "to_run_id": "team-A",
}
TEXT = "📨 **来自 [plan@0001] 的任务邮件：**\n\n[团队任务 7]\n请核对 `report.py`。"


def message(injected=False, legacy=False):
    item = {"role": "user", "content": TEXT, "_hook_event": "TeamMail"}
    if not legacy:
        item["_team_mail"] = dict(MAIL)
    if injected:
        item["content"] = _format_hook_output(
            "TeamMail",
            TEXT + "\n\n（以上是系统自动注入的团队成员任务邮件，请根据上下文酌情处理）",
            wrap_system_reminder=False,
        )
        item.update(_hook_injected=True, _delivery_id="team-mail:letter-1")
    else:
        item["_turn_id"] = "turn-1"
    return item


@pytest.mark.parametrize("injected", [False, True])
@pytest.mark.parametrize("legacy", [False, True])
def test_mail_projection_preserves_identity_and_prompt(injected, legacy):
    original = message(injected, legacy)
    cooked = messages.normalize_message(original)
    meta = messages.extract_team_quote_meta(cooked)
    assert meta["label"] == "plan@0001"
    assert meta["body"] == "[团队任务 7]\n请核对 `report.py`。"
    assert cooked["content"] == original["content"]
    if not legacy:
        assert cooked["_team_mail"] == MAIL
        assert meta["from_window"] == SENDER and meta["to_window"] == RECEIVER
        assert meta["event_id"] == "team-mail:letter-1"
    reply = {"role": "assistant", "content": "复核完成"}
    batches = messages.group_messages_for_display([original, reply])
    if injected:
        assert len(batches) == 1
        assert batches[0][0]["_team_quote"] and batches[0][0]["_quote_meta"] == meta
        assert batches[0][1]["content"] == "复核完成"
        assert not messages.get_user_round_ranges([original, reply])
    else:
        assert len(batches) == 2 and batches[0][0]["role"] == "user"
        assert messages.get_user_round_ranges([original, reply]) == [(0, 2)]


def test_stream_mail_is_at_its_delivery_boundary_after_switch():
    first = message(True)
    second = message(True)
    second["_delivery_id"] = "team-mail:letter-2"
    second["_team_mail"]["id"] = "letter-2"
    first_reply = {"role": "assistant", "content": "第一次检查"}
    worker = SimpleNamespace(
        _current_session_messages=[first, first_reply, second],
        _response_content_blocks=[{"type": "text", "text": "第二次检查"}],
    )
    restored = current_round(worker)
    assert [m.get("_quote_delivery_id", m["content"]) for m in restored] == ["team-mail:letter-2", "第二次检查"]
    batch = messages.group_messages_for_display([first, second, first_reply])[-1]
    assert [m.get("_quote_delivery_id") for m in batch] == ["team-mail:letter-1", "team-mail:letter-2", None]
    from plugins.qt_frontend.widgets.ui_helpers import render_batch_to_assistant_card

    card = Mock()
    render_batch_to_assistant_card(card, batch)
    blocks = [call.args[0][0] for call in card.append_history_blocks.call_args_list]
    assert [b["custom_type"] for b in blocks[:2]] == ["team_mail", "team_mail"]


def test_normal_user_and_malformed_legacy_mail_are_untouched():
    assert not messages.extract_team_quote_meta({"role": "user", "content": TEXT})
    copied = messages.normalize_message({"role": "user", "content": TEXT, "_turn_id": "copied"})
    assert "_hook_event" not in copied and not messages.extract_team_quote_meta(copied)
    assert not messages.extract_team_quote_meta(dict(message(), role="assistant"))
    assert not messages.extract_team_quote_meta({"role": "user", "content": "普通输入", "_hook_event": "TeamMail"})
    assert not messages.extract_team_quote_meta(dict(message(), content="我引用了\n" + TEXT))


def test_envelope_excludes_body_and_local_fields():
    assert messages.team_mail_envelope({**MAIL, "body": "原文", "result": "内容", "other": 1}) == MAIL


def test_open_member_checks_active_recipient_run_and_ambiguous_historical_labels(monkeypatch):
    from plugins.session_backend import dependencies
    from plugins.qt_frontend.capabilities import history_core

    manager = Mock()
    manager.get_member_run_id.return_value = ""
    manager.get_members.return_value = [
        {"window_id": SENDER, "agent_name": "plan", "run_id": "team-A"},
        {"window_id": "other-team-0001", "agent_name": "plan", "run_id": "team-B"},
        {"window_id": RECEIVER, "agent_name": "leader", "run_id": "team-A"},
    ]
    history = Mock()
    history.get_team_sessions_by_run_id.return_value = [
        {"session_id": SENDER, "agent_name": "plan", "team_run_id": "team-A"},
        {"session_id": "historical-member-0001", "agent_name": "plan", "team_run_id": "team-A"},
        {"session_id": "historical-member-0003", "agent_name": "review", "team_run_id": "team-A"},
    ]
    monkeypatch.setattr(dependencies, "teams", lambda: manager)
    monkeypatch.setattr(history_core, "_history", lambda: history)
    host = Mock()
    host.session_manager.get_current_session.return_value = SimpleNamespace(
        session_id=RECEIVER, metadata={"team": {"run_id": "team-A"}}
    )
    select = host.window()._select_team_member
    navigate = history_core._team_member_open(host)
    assert navigate(SENDER, run_id="team-A", expected_session_id=RECEIVER)
    select.assert_called_once_with(SENDER)
    history.get_team_sessions_by_run_id.assert_not_called()
    select.reset_mock()
    assert not navigate(SENDER, expected_session_id="other-session")
    assert not navigate(SENDER, run_id="team-B")
    assert not navigate(RECEIVER)
    assert not navigate("", label="plan@0001")
    assert not navigate("", label="plan")
    assert not navigate("other-team-0001")
    assert not navigate("deleted-member", label="review@0003")
    select.assert_not_called()
    assert navigate("", label="review@0003")
    select.assert_called_once_with("historical-member-0003")
    select.reset_mock()
    assert navigate("historical-member-0001")
    select.assert_called_once_with("historical-member-0001")
    select.reset_mock()
    cross = dict(MAIL, id="cross-1", from_window="other-team-0001", from_run_id="team-B")
    host.session_manager.get_current_session.return_value.messages = [dict(message(), _team_mail=cross)]
    link = {"run_id": "team-B", "expected_session_id": RECEIVER}
    assert not navigate("other-team-0001", mail_id="made-up", **link)
    assert not navigate("other-team-0001", **link)
    assert not navigate(SENDER, mail_id="cross-1", **link)
    assert navigate("other-team-0001", mail_id="cross-1", **link)
    select.assert_called_once_with("other-team-0001")


@pytest.mark.parametrize("injected", [False, True])
def test_task_quote_shows_real_delivery_preview_after_restore(injected):
    from pathlib import Path
    import runpy

    module = runpy.run_path(str(Path(__file__).resolve().parents[2] / "plugins/system-team/ui/mail_quote.py"))
    for kind, title, lead in (
        ("assignment", "任务指派", ""),
        ("completion_report", "任务汇报", "任务已完成，进度 100%。\n"),
    ):
        mail = {**MAIL, kind: True, "team_task_id": "T-002", "body": lead + "核对汇总表 105\n" + "详情" * 100}
        item = message(injected)
        original = TEXT.partition("\n\n")[2]
        item["content"] = item["content"].replace(original, "[团队任务 T-002]\n" + mail["body"])
        item["_team_mail"] = messages.team_mail_envelope(mail)
        cooked = messages.normalize_message(item)
        meta = messages.extract_team_quote_meta(cooked)
        assert meta[kind] and "body" not in cooked["_team_mail"]
        rendered = module["render_team_mail_quote"](meta)
        assert f"{title} · T-002" in rendered and 'data-preview="核对汇总表 105"' in rendered
        assert 'data-expanded="false"' in rendered and "成员会话" in rendered
        assert cooked["content"] == item["content"]
        assert "[团队任务 T-002]" in meta["body"]


def test_retry_reuses_only_an_unanswered_standalone_letter_at_the_tail():
    item = message()
    original = messages.unanswered_team_mail
    assert original([item], MAIL) is item
    assert original([item, {"role": "user", "_hook_event": "PostUserMessage"}], MAIL) is item
    for replacement in ({}, dict(MAIL, id="other"), dict(MAIL, to_window="other"), dict(MAIL, from_run_id="other")):
        assert original([item], replacement) is None
    assert original([message(injected=True)], MAIL) is None
    assert original([message(legacy=True)], MAIL) is None
    for later in ({"role": "assistant", "tool_calls": [{}]}, {"role": "tool"}, {"role": "user"}, message(injected=True)):
        assert original([item, later], MAIL) is None


@pytest.mark.parametrize("injected", [False, True])
def test_open_after_leaving_requires_the_original_letter_and_both_history_records(monkeypatch, injected):
    from plugins.session_backend import dependencies
    from plugins.qt_frontend.capabilities import history_core

    manager, history, host = Mock(), Mock(), Mock()
    manager.get_member_run_id.return_value = ""
    manager.get_members.return_value = []
    history.get_team_sessions_by_run_id.return_value = []
    monkeypatch.setattr(dependencies, "teams", lambda: manager)
    monkeypatch.setattr(history_core, "_history", lambda: history)
    original = message(injected)
    from plugins.session_backend.services.session_actions import edit

    session = SimpleNamespace(session_id=RECEIVER, metadata={"team": {"run_id": "team-A", "agent": "build"}, "agent": "build"}, messages=[original])
    backend = SimpleNamespace(_session_by_id=lambda sid: session if sid == RECEIVER else None)
    # 分离后的真实权威命令而非给投影预存过去的团队身份；重复离队不制造新凭证。
    edit(backend, RECEIVER, "team", run_id="")
    edit(backend, RECEIVER, "team", run_id="")
    assert session.metadata == {"past_team_runs": ["team-A"]}
    host.session_manager.get_current_session.return_value = session
    target = {"session_id": SENDER, "metadata": {"past_team_runs": ["team-A"]}}
    history.peek_session_record.return_value = target
    navigate = history_core._team_member_open(host)
    params = dict(run_id="team-A", mail_id="letter-1", expected_session_id=RECEIVER)
    assert navigate(SENDER, **params)
    host._on_team_member_selected.assert_called_once_with(target)
    host.reset_mock()
    for change in ({"run_id": "team-B"}, {"mail_id": ""}, {"mail_id": "made-up"}, {"expected_session_id": "else"}):
        assert not navigate(SENDER, **{**params, **change})
    assert not navigate("", label="plan@0001", **params)
    assert not navigate("another-sender", **params)
    for record in (None, {**target, "metadata": {}}, {**target, "team_run_id": "team-B"}):
        history.peek_session_record.return_value = record
        assert not navigate(SENDER, **params)
    history.peek_session_record.return_value = target
    for changed in (dict(original, role="assistant"), message(legacy=True), dict(original, _hook_event="")):
        session.messages = [changed]
        assert not navigate(SENDER, **params)
    session.messages = [original]
    session.metadata = {}
    assert not navigate(SENDER, **params)
    host._on_team_member_selected.assert_not_called()
    host.window()._select_team_member.assert_not_called()


def test_team_quote_uses_shared_presentation_but_dispatches_to_member(monkeypatch):
    import html
    import json
    from pathlib import Path
    import re
    import runpy
    from drifox_zero import sdk

    root = Path(__file__).resolve().parents[2] / "plugins"
    team = runpy.run_path(str(root / "system-team/ui/mail_quote.py"))
    child = runpy.run_path(str(root / "system-subagent/ui/mail_quote.py"))
    meta = messages.extract_team_quote_meta(message())
    meta["body"] = "<script>no</script>\n" + meta["body"]
    rendered = team["render_team_mail_quote"](meta)
    assert rendered.partition("</style>")[0] == child["render_subagent_mail_quote"](meta).partition("</style>")[0]
    assert "成员来信" in rendered and "成员会话" in rendered and "子会话" not in rendered
    assert 'data-type="team-open-session"' in rendered and "subagent-open-session" not in rendered
    assert "&lt;script&gt;" in rendered and "<script>" not in rendered
    token = html.unescape(re.search(r'data-content="([^"]*)"', rendered)[1])
    assert "body" not in json.loads(token)
    view = object()
    navigate = Mock(return_value=True)
    warning = Mock()
    pool = Mock(return_value={"team.member.open": navigate, "ui.notify": warning})
    monkeypatch.setattr(sdk, "pool_for", pool)
    team["handle_open_session"](token, {"main_widget": view})
    pool.assert_called_once_with("system-team", surface="ui", host=view)
    navigate.assert_called_once_with(
        SENDER, label="", run_id="team-A", expected_session_id=RECEIVER, mail_id="letter-1"
    )
    warning.assert_not_called()
    navigate.reset_mock()
    malformed = {**json.loads(token), "from_run_id": "team-B"}
    malformed.pop("mail_id")
    team["handle_open_session"](json.dumps(malformed), {"main_widget": view})
    navigate.assert_not_called()
    warning.assert_called_once()
    external = team["render_team_mail_quote"](dict(meta, from_agent="user", label="user@1234"))
    assert "成员会话" not in external and "发起会话" in external
    crossing = team["render_team_mail_quote"](dict(meta, from_run_id="team-B"))
    assert "跨团队来信" in crossing
    cross_token = html.unescape(re.search(r'data-content="([^"]*)"', crossing)[1])
    team["handle_open_session"](cross_token, {"main_widget": view})
    navigate.assert_called_once_with(
        SENDER, label="", run_id="team-B", expected_session_id=RECEIVER, mail_id=MAIL["id"]
    )
    review = team["render_team_mail_quote"](
        dict(meta, review={"tool": "read", "arguments": {"path": "notes.txt"}, "workdir": "/project"})
    )
    assert "权限申请" in review and "notes.txt" in review and "成员会话" in review and 'data-expanded="false"' in review


@pytest.mark.parametrize("injected", [False, True])
def test_another_mail_from_same_sender_cannot_acknowledge_unanswered_task(injected):
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    session = SimpleNamespace(messages=[message(injected), {"role": "assistant", "content": "复核完成"}])
    check = OpenAIChatToolWindow._mail_was_responded
    assert check(None, session, MAIL)
    assert not check(None, session, {**MAIL, "id": "letter-2"})


def test_new_team_mail_gets_its_own_reply_before_first_token():
    """已有两份申请和一条回复时，切入正在预处理的第三份申请不能覆盖上轮卡片。"""
    first, second, third, fourth = (message(True) for _ in range(4))
    for i, item in enumerate((first, second, third, fourth), 1):
        item["_team_mail"]["id"] = f"letter-{i}"
        item["_delivery_id"] = f"team-mail:letter-{i}"
    prior = [
        {"role": "user", "content": "检查进展"},
        {"role": "assistant", "content": "已核对分工。"},
        first,
        second,
        {"role": "assistant", "content": "已完成两份审批。"},
    ]
    baseline = messages.group_messages_for_display(prior)
    assert len(baseline) == 3
    for incoming in ([third], [third, fourth]):
        snapshot = [*prior, *incoming]
        batches = messages.group_messages_for_display(snapshot)
        assert batches[:-1] == baseline
        assert [m["_quote_delivery_id"] for m in batches[-1]] == [m["_delivery_id"] for m in incoming]
        worker = SimpleNamespace(_current_session_messages=snapshot, _response_content_blocks=[])
        assert current_round(worker) == batches[-1]
        finished = messages.group_messages_for_display(
            [*snapshot, {"role": "assistant", "content": "已拒绝重复读取。"}]
        )
        assert finished[:-1] == baseline and finished[-1][:-1] == batches[-1]
        assert len(messages.get_user_round_ranges(snapshot)) == 1
