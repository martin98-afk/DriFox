# -*- coding: utf-8 -*-
"""标题能力池：事件常量 / catalog 登记 / commit provider 契约。"""


def test_title_event_constant():
    from plugins.foundation.infra.ui_event_bus import EV_TITLE_REQUEST

    assert EV_TITLE_REQUEST == "title.request"


def test_only_one_title_capability_registered():
    from drifox_zero.capabilities.catalog import CATALOG

    assert "session.title.commit" in CATALOG
    assert CATALOG["session.title.commit"].group == "session"
    assert "ui" in CATALOG["session.title.commit"].surfaces
    assert CATALOG["session.title.commit"].value_style == "factory"
    assert "session.title.snapshot" not in CATALOG
    assert "session.title.cancel" not in CATALOG


class _RecordingHistory:
    def __init__(self):
        self.saved = []
        self.updated = []

    def save_session(self, messages, **kw):
        self.saved.append(kw)

    def rename_session(self, sid, title, *, manual):
        assert manual is False
        self.updated.append((sid, title))
        return True


class _TitleEdit:
    def __init__(self):
        self.text = ""

    def setText(self, value):
        self.text = value


class _CommitSession:
    session_id = "s-1"
    messages = [{"role": "user", "content": "x"}]
    compaction_state = {}
    compaction_cache = {}

    def __init__(self, user_edited, is_temp):
        self.user_edited_title = user_edited
        self.is_temp = is_temp
        self.topic_summary = ""

    def set_topic_summary(self, value):
        self.topic_summary = value


class _CommitBackend:
    def __init__(self, user_edited, is_temp):
        self._session = _CommitSession(user_edited, is_temp)

    def get_current_session(self):
        return self._session


class _CommitHost:
    def __init__(self, *, user_edited=False, is_temp=False, session_id="s-1"):
        self.history_manager = _RecordingHistory()
        self._current_session_id = session_id
        self._current_project = "proj-a"
        self._team_run_id = "run-7"
        self._team_name = "组A"
        self._team_agent_name = "alice"
        self.title_edit = _TitleEdit()
        self._synced = []
        self.backend = _CommitBackend(user_edited, is_temp)

    def _get_current_worktree_path(self):
        return "/repo/.worktrees/wt-a"

    def _get_team_members_snapshot_json(self):
        return "[]"

    def _resolve_session_project_fallback(self, sid, project, session=None):
        return "proj-origin"

    def _api_usage_kwargs(self, session):
        return {"prompt_tokens": 10}

    def _sync_dialog_title(self):
        self._synced.append(True)


def _commit(host, title="新标题", monkeypatch=None):
    from plugins.qt_frontend.capabilities import title_core

    if monkeypatch is not None:
        monkeypatch.setattr(title_core, "_resolve_window_by_id", lambda wid: host)
    return title_core._session_title_commit(host)("w-1", title)


def test_commit_user_edited_skips(monkeypatch):
    host = _CommitHost(user_edited=True)
    assert _commit(host, monkeypatch=monkeypatch) is False
    assert host.title_edit.text == ""
    assert host.history_manager.saved == []


def test_commit_temp_session_ui_only(monkeypatch):
    host = _CommitHost(is_temp=True)
    assert _commit(host, monkeypatch=monkeypatch) is True
    assert host.backend._session.topic_summary == "新标题"
    assert host.title_edit.text == "新标题"
    assert host._synced == [True]
    assert host.history_manager.saved == []


def test_commit_over_50_chars_skips(monkeypatch):
    host = _CommitHost()
    assert _commit(host, "标" * 51, monkeypatch) is False
    assert host.title_edit.text == ""


def test_commit_new_session_saves_team_metadata(monkeypatch):
    host = _CommitHost(session_id=None)
    assert _commit(host, monkeypatch=monkeypatch) is True
    kw = host.history_manager.saved[0]
    assert kw["title"] == "新标题"
    assert kw["project"] == "proj-origin"
    assert kw["team_run_id"] == "run-7"
    assert kw["team_name"] == "组A"
    assert kw["agent_name"] == "alice"
    assert "team_members" not in kw
    assert kw["worktree_path"] == "/repo/.worktrees/wt-a"
    assert host.history_manager.updated == [("s-1", "新标题")]


class _SwitchBackend:
    """异步生成期间用户已新建/切到 s-2：按 session_id 定向取原会话 s-1。"""

    def __init__(self):
        self._sessions = {"s-1": _CommitSession(False, False), "s-2": _CommitSession(False, False)}
        self._sessions["s-2"].session_id = "s-2"

    def session_by_id(self, sid):
        return self._sessions.get(sid)

    def get_current_session(self):
        return self._sessions["s-2"]


class _RecordingStore:
    def __init__(self):
        self.titles = []

    def update_session_title(self, sid, title):
        self.titles.append((sid, title))
        return True


def test_commit_targets_origin_session_after_user_switched(monkeypatch):
    """旧会话标题必须写到发起会话 s-1，不能写到用户新开的当前会话 s-2。"""
    from plugins.qt_frontend.capabilities import title_core

    host = _CommitHost(session_id="s-2")
    host.backend = _SwitchBackend()
    host.session_store = _RecordingStore()
    monkeypatch.setattr(title_core, "_resolve_window_by_id", lambda wid: host)

    ok = title_core._session_title_commit(host)("w-1", "旧会话新标题", session_id="s-1")

    assert ok is True
    assert host.history_manager.updated == [("s-1", "旧会话新标题")]
    assert host.session_store.titles == []  # 前端不再进行第二次写入
    assert host.title_edit.text == ""
    assert host._synced == []


def test_commit_dead_window_returns_false(monkeypatch):
    from plugins.qt_frontend.capabilities import title_core

    monkeypatch.setattr(title_core, "_resolve_window_by_id", lambda wid: None)
    assert title_core._session_title_commit(_CommitHost())("gone", "新标题") is False


def test_manual_title_rejection_keeps_session_and_team_title(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from plugins.qt_frontend.main_widget import InfoBar, OpenAIChatToolWindow

    session = _CommitSession(False, False)
    session.topic_summary = "之前的标题"
    warning = Mock()
    monkeypatch.setattr(InfoBar, "warning", warning)
    host = SimpleNamespace(
        title_edit=_TitleEdit(),
        session_manager=SimpleNamespace(get_current_session=lambda: session),
        _current_session_id=session.session_id,
        _get_session_display_title=lambda target: target.topic_summary,
        _rename_history_session_by_id=Mock(return_value=False),
        _publish_team_title=Mock(),
        window=lambda: None,
    )
    OpenAIChatToolWindow._save_edited_title(host, "写入失败")
    assert session.topic_summary == host.title_edit.text == "之前的标题"
    assert not session.user_edited_title
    host._publish_team_title.assert_not_called()
    warning.assert_called_once()


def test_deferred_title_commit_targets_worker_and_never_reads_other_session(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from plugins.qt_frontend.capabilities import title_core

    host = _CommitHost(session_id="s-2")
    backend = SimpleNamespace(commit_generated_title=Mock(), session_by_id=Mock(side_effect=AssertionError("read")))
    host.backend = backend
    host._notify_history_data_changed = Mock()
    monkeypatch.setattr(title_core, "_resolve_window_by_id", lambda wid: host)
    assert title_core._session_title_commit(host)("w-1", "旧标题", session_id="s-1", defer=True)
    sid, title, callback = backend.commit_generated_title.call_args.args
    assert (sid, title) == ("s-1", "旧标题")
    backend.session_by_id.assert_not_called()
    callback(True, None)
    assert host.title_edit.text == ""
    host._notify_history_data_changed.assert_called_once()


def test_generated_title_refuses_mismatched_target_unowned_and_failed_first_save():
    from plugins.qt_frontend.capabilities.title_core import _session_title_commit

    host = _CommitHost()
    host.backend.session_by_id = lambda sid: host.backend._session
    commit = _session_title_commit(host)
    assert not commit(title="错位", session_id="s-2")
    host.backend.owns_session = lambda sid: False
    assert not commit(title="其他窗口", session_id="s-1")
    host.backend.owns_session = lambda sid: True
    host._current_session_id = None
    host.history_manager.save_session = lambda *a, **kw: False
    assert not commit(title="保存失败")
    assert host._current_session_id is None and not host.history_manager.updated
    assert not host.backend._session.topic_summary
