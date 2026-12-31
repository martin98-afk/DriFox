# -*- coding: utf-8 -*-
"""团队 SessionStart hook 注入回归：创建成员会话落库顺序 + 旧会话补注入。"""

from types import MethodType, SimpleNamespace

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow


def test_member_session_saves_hook_messages_after_session_start():
    """成员会话应先触发 SessionStart hook 再落库，避免 hook 消息丢失。"""
    from plugins.session_backend.core.conversation.team_member import create_team_member

    events = []
    session = SimpleNamespace(
        session_id="sess-1",
        metadata={},
        messages=[],
        topic_summary="",
        name="",
        originating_project="",
    )

    def _join(**kwargs):
        events.append("join")

    def _trigger_hook(target):
        events.append("hook")
        target.messages.append(
            {
                "role": "user",
                "content": "<system-reminder>\n团队协作启动指引:\n<session-start-hook>\n## 团队协作\n</session-start-hook>\n</system-reminder>",
                "_hook_event": "SessionStart",
            }
        )

    class _FakeTM:
        def join_team(self, **kwargs):
            _join(**kwargs)

        def set_leader_window_id(self, sid):
            events.append("leader")

        def get_team_workdir(self, run_id):
            return ""

        def get_project_for_run_id(self, run_id):
            return "proj"

        def get_team_member_snapshot(self, run_id=None):
            return "[]"

    saved = {}

    class _History:
        def save_session(self, messages, **kwargs):
            events.append("save")
            saved["messages"] = list(messages)
            saved["kwargs"] = kwargs

    backend = SimpleNamespace(
        create_detached_session=lambda: session,
        trigger_session_start_hook=_trigger_hook,
    )
    win = SimpleNamespace(
        backend=backend,
        history_manager=_History(),
        _get_team_manager=lambda: _FakeTM(),
        _persistable_session_metadata=lambda s: {},
        _store_team_member_model_selection=lambda *a, **k: None,
        _is_destroyed=False,
    )
    backend.create_team_member = lambda *args, **kwargs: create_team_member(
        backend, *args, manager=win._get_team_manager(), history=win.history_manager, **kwargs
    )
    win._create_team_member_session = MethodType(OpenAIChatToolWindow._create_team_member_session, win)

    got = win._create_team_member_session("build", run_id="run-1", team_label="tpl")

    assert got is session
    assert events.index("hook") < events.index("save"), "SessionStart hook 必须先于落库执行"
    assert saved["messages"] and saved["messages"][0]["_hook_event"] == "SessionStart"
    assert "团队协作启动指引" in saved["messages"][0]["content"]
    assert saved["kwargs"]["team_run_id"] == "run-1"


def test_ensure_team_session_start_hooks_injects_once(fresh_tm):
    """团队会话缺 SessionStart 团队 hook 时补注入并落库；已有则跳过（幂等）。"""
    fresh_tm.join_team(window_id="sess-fix", agent_name="build", run_id="run-fix", team_label="tpl")
    session = SimpleNamespace(
        session_id="sess-fix",
        messages=[{"role": "user", "content": "hi"}],
        bump_messages_version=lambda: None,
        _update_timestamp=lambda: None,
    )
    calls = []
    saved = []

    def trigger_event(event, context=None, current_message="", trigger_async=True, only_matchers=None):
        calls.append((event, only_matchers))
        return [
            SimpleNamespace(
                success=True,
                output="## 团队协作\n用 team_manage 确认角色",
                status_message="团队协作启动指引:",
            )
        ]

    backend = SimpleNamespace(
        get_current_session=lambda: session,
        hook_manager=SimpleNamespace(trigger_event=trigger_event),
        build_session_context=lambda state, sid: {"is_team_member": True},
    )
    win = SimpleNamespace(
        backend=backend,
        history_manager=object(),
        session_manager=SimpleNamespace(get_current_session=lambda: session),
        _is_destroyed=False,
        _team_run_id="run-fix",
    )
    win._write_session_history = lambda s: saved.append(list(s.messages))
    win._ensure_team_session_start_hooks = MethodType(OpenAIChatToolWindow._ensure_team_session_start_hooks, win)
    win._has_team_session_start_hooks = lambda msgs: OpenAIChatToolWindow._has_team_session_start_hooks(msgs)

    assert win._ensure_team_session_start_hooks(session) is True
    assert calls == [("SessionStart", {"#team_member"})]
    assert any(
        m.get("_hook_event") == "SessionStart" and "团队协作启动指引" in str(m.get("content"))
        for m in session.messages
    )
    assert len(saved) == 1 and len(saved[0]) == 2

    assert win._ensure_team_session_start_hooks(session) is False
    assert len(calls) == 1, "已有团队 hook 注入时不得重复触发"
    assert len(saved) == 1
