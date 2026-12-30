"""团队运行标题共享与成员切换回归测试。"""

from types import SimpleNamespace

import pytest

from plugins.tool_backend.team.team_manager import TeamManager
from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow


@pytest.fixture
def fresh_tm(tmp_path, monkeypatch):
    monkeypatch.setattr(TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
    TeamManager._instance = None
    manager = TeamManager.get_instance()
    yield manager
    TeamManager._instance = None


class _TitleEdit:
    def __init__(self):
        self.value = ""

    def text(self):
        return self.value

    def setText(self, value: str):
        self.value = value


class _SessionManager:
    def __init__(self, title: str, created_at: str):
        self.session = SimpleNamespace(topic_summary=title, created_at=created_at)

    def get_current_session(self):
        return self.session


def _team_window(run_id: str, role: str, title: str, created_at: str):
    return SimpleNamespace(
        _team_agent_name=role,
        _team_run_id=run_id,
        _team_name="模板组",
        session_manager=_SessionManager(title, created_at),
        title_edit=_TitleEdit(),
        windowTitle=lambda: "成员标题",
    )


def _manager(current_window, windows):
    manager = SimpleNamespace(
        _windows=windows,
        _team_title_hist_cache={},
        _window_title="",
        get_current_window=lambda: current_window,
        setWindowTitle=lambda title: setattr(manager, "_window_title", title),
    )
    manager._resolve_team_title = lambda window: TabManagerWindow._resolve_team_title(manager, window)
    return manager


def test_team_title_is_shared_and_survives_member_switch(fresh_tm, monkeypatch):
    """切到空白成员会话后，团队标题仍取 run 级共享任务名。"""
    monkeypatch.setattr(TeamManager, "get_instance", classmethod(lambda cls: fresh_tm))
    current = _team_window("run-1", "build", "对话 12-19 09:00", "2026-12-19 09:00:00")
    other = _team_window("run-1", "plan", "整理发布范围", "2026-12-19 08:00:00")
    manager = _manager(current, [current, other])
    monkeypatch.setattr(TabManagerWindow, "get_instance", classmethod(lambda cls: manager))

    TabManagerWindow._sync_team_title_to_view(manager, current)
    assert current.title_edit.text() == "整理发布范围"
    TabManagerWindow._sync_window_title(manager)
    assert manager._window_title == "整理发布范围"
    assert fresh_tm.get_team_title_for_run_id("run-1") == "整理发布范围"

    current.session_manager.session = SimpleNamespace(
        topic_summary="对话 12-19 10:00",
        created_at="2026-12-19 10:00:00",
    )
    TabManagerWindow._sync_team_title_to_view(manager, current)
    TabManagerWindow._sync_window_title(manager)
    assert current.title_edit.text() == "整理发布范围"
    assert manager._window_title == "整理发布范围"


def test_chat_view_reads_shared_title_for_team_session(fresh_tm):
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    run_id = "run-1"
    fresh_tm.set_team_title_for_run_id("共同任务", run_id)
    session = SimpleNamespace(topic_summary="对话 12-19 10:00", name="对话 12-19 10:00")
    window = SimpleNamespace(_team_run_id=run_id)

    assert OpenAIChatToolWindow._get_session_display_title(window, session) == "共同任务"


def test_explicit_team_title_edit_updates_shared_value(fresh_tm):
    run_id = fresh_tm.start_team_run()
    assert fresh_tm.set_team_title_for_run_id("初始任务", run_id)
    assert not fresh_tm.set_team_title_for_run_id("成员新会话", run_id)
    assert fresh_tm.get_team_title_for_run_id(run_id) == "初始任务"

    assert fresh_tm.set_team_title_for_run_id("修订后的任务", run_id, overwrite=True)
    assert fresh_tm.get_team_title_for_run_id(run_id) == "修订后的任务"


def test_new_team_run_does_not_inherit_previous_title(fresh_tm):
    previous_run = fresh_tm.start_team_run()
    fresh_tm.set_active_window_ids({"win_01"})
    fresh_tm.join_team("win_01", "build", run_id=previous_run)
    fresh_tm.set_team_title_for_run_id("旧任务", previous_run)

    new_run = fresh_tm.advance_run(previous_run, ["win_01"])
    assert new_run
    assert new_run != previous_run
    assert fresh_tm.get_team_title_for_run_id(previous_run) == "旧任务"
    assert fresh_tm.get_team_title_for_run_id(new_run) == ""
