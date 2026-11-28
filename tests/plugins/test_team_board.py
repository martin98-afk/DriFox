"""真实注册入口、邮箱增量刷新与任务/泳道联动。"""

import json
from importlib import import_module
from pathlib import Path

import pytest
from types import SimpleNamespace

from PyQt5.QtWidgets import QStackedWidget, QWidget

from app.widgets.workspace_page_host import WorkspacePageHost

from app.core.team.team_manager import TeamManager
from app.plugins.registries.ui_plugin_registry import UIPluginRegistry


def test_board_tracks_transfers_and_retries(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
    tm = TeamManager()
    monkeypatch.setattr(TeamManager, "get_instance", classmethod(lambda cls: tm))
    tm.join_team("a1", "leader", run_id="a", team_label="甲")
    tm.join_team("a2", "build", run_id="a", team_label="甲")
    tm.join_team("b1", "leader", run_id="b", team_label="乙")
    private = tm.send_task("b1", "leader", "leader", "乙队私有任务")
    shared = tm.save_team_task("a1", title="验证发布包", assignee="build")
    task = tm.send_task("a1", "leader", "build", "验证发布包", task_id=shared["id"])
    greeting = tm.send_task("a1", "leader", "build", "团队问候 · 无需行动")
    tm.mark_mail_done(greeting, "a2", "收到")
    tm.mark_mail_running(task, "a2")
    tm.mark_mail_pending(task, "a2")
    tm.mark_mail_running(task, "a2")
    old = tm.get_task_board_snapshot({})
    tm.mark_mail_done(task, "a2", "发布包验证通过")
    delta = tm.get_task_board_snapshot(old["versions"])
    assert set(delta["mailboxes"]) == {"a2"}
    assert tm.get_task_board_snapshot(delta["versions"])["mailboxes"] == {}
    tm.send_reply(task, "a2", "build", "a1", "leader", "已确认")

    registry = UIPluginRegistry()
    plugin = Path(__file__).resolve().parents[2] / "plugins" / "team-board"
    assert registry.load_plugin("team-board", plugin)
    try:
        monkeypatch.setattr(UIPluginRegistry, "get_instance", classmethod(lambda cls: registry))
        current = QWidget()
        current._window_id = "external"
        area = QStackedWidget()
        area.addWidget(current)
        qtbot.addWidget(area)
        area.show()
        host = WorkspacePageHost()
        host.attach_to(
            SimpleNamespace(
                _content_area=area,
                get_current_window=lambda: current,
                _build_ui_context=lambda: {"window_id": current._window_id},
                _show_conversation_view=lambda: None,
                titleBar=SimpleNamespace(set_active_tab=lambda tid: None),
            )
        )
        (tab,) = registry.get_titlebar_tabs()
        assert tab.metadata["team_only"] and not registry.get_window_infos()
        tab.on_click()
        assert not host.get_loaded_page_ids()
        current._window_id = "a2"
        tab.on_click()
        board = area.currentWidget()
        qtbot.waitUntil(lambda: board.table.rowCount() == 1, timeout=7000)
        assert private not in board._tasks
        board.tabs.setCurrentIndex(1)
        qtbot.waitUntil(lambda: len(board.flow_model.mails) == 3, timeout=7000)
        events = [e for e in board.flow_model.events if e.mail_id != greeting]
        assert [e.label for e in events] == ["发送", "开始处理", "重新排队", "开始处理", "已处理", "回复"]
        assert (events[0].source, events[0].target) == ("a1", "a2")
        assert (events[-1].source, events[-1].target) == ("a2", "a1")
        assert board._tasks[shared["id"]]["status"] == "pending"
        board.flow.selectRow(board.flow_model.rowCount() - 1)
        assert "已确认" in board.detail.toPlainText()
        assert shared["id"] in board.detail.toPlainText()
        board.set_state("completed")
        assert board.table.rowCount() == 0 and board.flow_model.events
        tm.save_team_task("a2", task_id=shared["id"], status="completed")
        qtbot.waitUntil(lambda: board.table.rowCount() == 1, timeout=7000)

        current._window_id = "b1"
        tab.on_click()
        board = area.currentWidget()
        board.tabs.setCurrentIndex(1)
        qtbot.waitUntil(lambda: set(board.flow_model.mails) == {private}, timeout=7000)
        cross = tm.send_task("a2", "build", "leader@b1", "跨团队确认")
        qtbot.waitUntil(lambda: cross in board.flow_model.mails, timeout=7000)
        assert task not in board.flow_model.mails and not board._tasks
        board.hide()
        assert not board._timer.isActive()
        tm.leave_team("b1")
        host.sync_team_pages(host.team_scope())
        assert area.currentWidget() is current and not host.get_loaded_page_ids()
    finally:
        registry.unload_plugin("team-board")


def test_legacy_mail_uses_known_events_only(tmp_path, monkeypatch):
    flow = import_module("plugins.team-board.ui.flow")
    monkeypatch.setattr(TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
    tm = TeamManager()
    tm.join_team("old", "build")
    tm._write_mail(
        "default",
        "old",
        {
            "id": "mail_legacy",
            "type": "task",
            "to_window": "old",
            "status": "done",
            "subject": "旧任务",
            "created_at": 1,
        },
    )
    model = flow.FlowModel()
    reader = flow.TimelineReader(tm, "")
    model.apply(*reader.poll()[:4])
    assert [e.label for e in model.events] == ["发送"]
    assert tm.get_team_tasks("old")["items"] == []


def test_shared_task_tool_and_incremental_mail(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    api = import_module("plugins.system-team.tools.team_tools")
    monkeypatch.setattr(TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
    tm = TeamManager()
    monkeypatch.setattr(api, "_get_team_manage", lambda: tm)
    monkeypatch.setattr(api, "_get_team_manager", lambda: tm)
    monkeypatch.setattr(api, "_get_team_sender", lambda: tm)
    for wid, name, run in (("a", "leader", "one"), ("b", "build", "one"), ("c", "leader", "two")):
        tm.join_team(wid, name, run_id=run)
    ctx = {"team_window_id": "a", "team_agent_name": "leader"}
    item = json.loads(api._team_task_impl(ctx, action="create", title="交付物").content)
    assert tm.get_team_tasks("b")["items"] == [item] and tm.get_team_tasks("c")["items"] == []
    assert api._team_send_impl(ctx, to_agent="b", message="无效", task_id="missing").error
    assert not api._team_send_impl(ctx, to_agent="build", message="请验证", task_id=item["id"]).error
    task = tm.get_mailbox_mails("b")[0]
    assert task["team_task_id"] == item["id"]
    snapshot = tm.get_task_board_snapshot({})
    new = tm.send_task("a", "leader", "build", "普通消息")
    monkeypatch.setattr(tm, "get_mailbox_mails", lambda *args: pytest.fail("增量不应遍历邮箱"))
    diff = tm.get_task_board_snapshot(snapshot["versions"], incremental=True)
    assert diff["replace"] == [] and [m["id"] for m in diff["mailboxes"]["b"]] == [new]
    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(tm.save_team_task, "a", task_id=item["id"], assignee="build")
        b = pool.submit(tm.save_team_task, "b", task_id=item["id"], status="in_progress")
        a.result()
        b.result()
    tm.leave_team("b")
    recovered = TeamManager().get_team_tasks("a")["items"][0]
    assert recovered["owner"] == "build" and recovered["status"] == "in_progress"
    with pytest.raises(ValueError):
        tm.save_team_task("c", task_id=item["id"], status="completed")
    with pytest.raises(ValueError):
        tm.save_team_task("a", task_id=item["id"], assignee="leader@c")
    with pytest.raises(ValueError):
        tm.get_team_tasks("outside")


def test_titlebar_tracks_active_member_and_leaving(qtbot, tmp_path, monkeypatch):
    from app.widgets.tab_manager_window import CHAT_TAB_ID, TabManagerWindow

    monkeypatch.setattr(TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
    team = TeamManager()
    monkeypatch.setattr(TeamManager, "get_instance", classmethod(lambda cls: team))
    registry = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "get_instance", classmethod(lambda cls: registry))
    monkeypatch.setattr(TabManagerWindow, "_instance", None)
    plugin = Path(__file__).resolve().parents[2] / "plugins" / "team-board"
    assert registry.load_plugin("team-board", plugin)
    tm = TabManagerWindow.create_instance()
    qtbot.addWidget(tm)
    tm.complete_construction()
    chat = QWidget()
    chat._window_id = "member"
    tm._content_area.addWidget(chat)
    monkeypatch.setattr(tm, "get_current_window", lambda: chat)
    monkeypatch.setattr(tm, "_build_ui_context", lambda: {"window_id": chat._window_id})
    tid = "wp-tab:team-board"
    assert tid not in tm.titleBar._tabs
    team.set_template_for_run_id({"name": "发布审查组"}, "active")
    team.join_team("member", "build", run_id="active", team_label="active")
    assert tid in tm.titleBar._tabs
    registry.invoke_titlebar_tab(tid)
    assert tm._content_area.currentWidget()._run_id == "active"
    assert tm._content_area.currentWidget().team.text() == "发布审查组"
    tm._show_conversation_view()
    assert tm._content_area.currentWidget() is chat
    registry.invoke_titlebar_tab(tid)
    board = tm._content_area.currentWidget()
    other = QWidget()
    other._window_id = "outside"
    tm._content_area.addWidget(other)
    tm._windows = [chat, other]
    active = [0]
    monkeypatch.setattr(tm, "get_current_window", lambda: tm._windows[active[0]])
    task = team.save_team_task("member", title="切页时保留的任务")["id"]
    board._tasks = {task: team.get_team_tasks("member")["items"][0]}
    board._render_tasks()
    board.tabs.setCurrentIndex(1)
    board.set_state("pending")

    def switch(index):
        active[0] = index
        tm._on_tab_selected(index)

    switch(1)
    assert tid not in tm.titleBar._tabs and tm._content_area.currentWidget() is other
    switch(0)
    restored = tm._content_area.currentWidget()
    assert tm.titleBar._active_id == tid and restored.tabs.currentIndex() == 1
    assert restored is board
    assert restored._state == "pending" and restored._selected == task
    # 普通页切成同队成员后，两位成员仍然各自记忆。
    team.join_team("outside", "review", run_id="active")
    switch(1)
    assert tm._content_area.currentWidget() is other
    registry.invoke_titlebar_tab(tid)
    assert tm._content_area.currentWidget().tabs.currentIndex() == 0
    switch(0)
    assert tm._content_area.currentWidget().tabs.currentIndex() == 1
    tm._show_conversation_view()
    switch(1)
    assert tm._content_area.currentWidget().tabs.currentIndex() == 0
    switch(0)
    assert tm._content_area.currentWidget() is chat
    registry.invoke_titlebar_tab(tid)
    team.leave_team("member")
    assert tid not in tm.titleBar._tabs
    assert tm._content_area.currentWidget() is chat
    assert tm.titleBar._active_id == CHAT_TAB_ID
    registry.invoke_titlebar_tab(tid)
    assert tm._content_area.currentWidget() is chat
    registry.unload_plugin("team-board")


def test_timeline_pages_older_mail_and_tracks_new_mail(tmp_path, monkeypatch):
    flow = import_module("plugins.team-board.ui.flow")
    monkeypatch.setattr(TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
    tm = TeamManager()
    tm.join_team("w", "leader", run_id="one")
    for idx in range(80):
        tm._write_mail("default", "w", {"id": f"mail_{idx:04d}", "type": "task", "to_window": "w"})
    reader = flow.TimelineReader(tm, "one")
    model = flow.FlowModel()
    update = reader.poll()
    model.apply(*update[:4])
    assert update[-1] and len(model.mails) == 64 and "mail_0079" in model.mails
    update = reader.poll()
    assert not model.apply(*update[:4]) and update[-1]
    update = reader.poll(load_more=True)
    model.apply(*update[:4])
    assert not update[-1] and len(model.mails) == 80
