from types import SimpleNamespace

from plugins.qt_frontend.widgets import tab_manager_window as shell


def test_nonempty_chat_never_checks_team_to_decide_new_chat_noop(monkeypatch):
    def no_team_check(*args):
        raise AssertionError('nonempty chat is already known not to be a reusable draft')

    monkeypatch.setattr(shell, '_session_is_team_context', no_team_check)
    session = SimpleNamespace(messages=[{'role': 'user', 'content': 'history'}])
    view = SimpleNamespace(session_manager=SimpleNamespace(get_current_session=lambda: session))
    checks = []
    from plugins.qt_frontend.widgets import ui_helpers
    monkeypatch.setattr(ui_helpers, 'is_session_empty', lambda value: checks.append(value) or False)
    assert shell.TabManagerWindow._new_chat_is_noop(None, view, project=None, worktree_path=None, temp_scope=False) is False
    assert checks == [session]


def test_model_projection_does_not_send_before_async_new_session_binding():
    from plugins.qt_frontend.widgets.conversation.team_mixin import TeamConversationMixin

    def no_send(*args):
        raise AssertionError('the authoritative model write belongs to async select')

    session = SimpleNamespace(session_id='new', metadata={})
    view = SimpleNamespace(_current_provider_name='conf', _current_model_name='model',
                           _valid_configs={'conf': {'provider_name': 'openai'}},
                           backend=SimpleNamespace(set_session_model=no_send),
                           session_manager=SimpleNamespace(get_current_session=lambda: session))
    TeamConversationMixin._store_window_model_for_session(view, session, persist=False)
    assert session.metadata['model'] == {'config_id': 'conf', 'model_name': 'model', 'provider_name': 'openai'}


def test_ordinary_model_projection_uses_existing_default_policy_without_write():
    from plugins.qt_frontend.widgets.conversation.history_sessions_mixin import HistorySessionMixin

    calls = []
    view = SimpleNamespace(
        _select_new_session_model=lambda: calls.append("default"),
        _store_window_model_for_session=lambda s, *, persist: calls.append((s.session_id, persist)),
    )
    session = SimpleNamespace(session_id="new")
    HistorySessionMixin._prepare_new_session_model(view, session, False, None, persist=False)
    assert calls == ["default", ("new", False)]
