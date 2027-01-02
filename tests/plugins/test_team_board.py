"""真实注册入口、邮箱增量刷新与任务/泳道联动。"""

import json
from importlib import import_module
from pathlib import Path

import pytest
from types import SimpleNamespace

from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QStackedWidget, QWidget

from plugins.qt_frontend.widgets.workspace_page_host import WorkspacePageHost

from plugins.tool_backend.team.team_manager import TeamManager
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry


def _scope_client(manager):
    def query(sid, done):
        def reply():
            scope = manager.get_member_run_id(sid) or "" if manager.is_team_member(sid) else None
            done(scope, None)

        QTimer.singleShot(0, reply)

    return SimpleNamespace(query_workspace_team_scope=query)


def test_board_tracks_transfers_and_retries(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
    tm = TeamManager()
    monkeypatch.setattr(TeamManager, "get_instance", classmethod(lambda cls: tm))
    tm.join_team("a1", "leader", run_id="a", team_label="甲")
    tm.join_team("a2", "build", run_id="a", team_label="甲")
    tm.join_team("b1", "leader", run_id="b", team_label="乙")
    private = tm.send_task("b1", "leader", "leader", "乙队私有任务")
    shared = tm.save_team_task("a1", title="验证发布包", description="校验 <dist> 路径和输出", assignee="build")
    task = tm.get_pending_tasks("a2")[0]["id"]
    assert task == shared["assignment_mail_id"]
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
        current.backend = _scope_client(tm)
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
                _sync_plugin_titlebar_tabs=lambda: host.sync_team_pages(host.team_scope()),
                titleBar=SimpleNamespace(set_active_tab=lambda tid: None),
            )
        )
        (tab,) = registry.get_titlebar_tabs()
        assert tab.metadata["team_only"] and not registry.get_window_infos()
        tab.on_click()
        assert not host.get_loaded_page_ids()
        current._window_id = "a2"
        qtbot.waitUntil(lambda: host.team_scope() == "a")
        tab.on_click()
        board = area.currentWidget()
        qtbot.waitUntil(lambda: board.table.rowCount() == 1, timeout=7000)
        assert private not in board._tasks
        board.table.selectRow(0)
        assert "校验 <dist> 路径和输出" in board.detail.toPlainText()
        assert board.return_button.text() == "回到对话"
        board.splitter.moveSplitter(board.splitter.height() // 2, 1)
        sizes = board.splitter.sizes()
        assert board.view_state()["task_sizes"] == sizes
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
        tm.save_team_task("a2", task_id=shared["id"], progress=60)
        qtbot.waitUntil(lambda: board.table.item(0, 2).text() == "60%", timeout=7000)
        board.set_state("completed")
        assert board.table.rowCount() == 0 and board.flow_model.events
        tm.save_team_task("a2", task_id=shared["id"], status="completed", report="已验证 <dist> 目录")
        qtbot.waitUntil(lambda: board.table.rowCount() == 1, timeout=7000)
        board.tabs.setCurrentIndex(0)
        assert board.view_state()["task_sizes"] == sizes
        text = board.detail.toPlainText()
        assert text.index("交付结果") < text.index("已验证 <dist> 目录") < text.index("校验 <dist> 路径和输出")

        current._window_id = "b1"
        qtbot.waitUntil(lambda: host.team_scope() == "b")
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
        host.invalidate_team_scope("b1")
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
    assert item.pop("changed") and item.pop("outcome") == "created"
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
    from plugins.qt_frontend.widgets.tab_manager_window import CHAT_TAB_ID, TabManagerWindow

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
    chat.backend = _scope_client(team)
    chat._workbench_visible_memory = False
    tm._content_area.addWidget(chat)
    monkeypatch.setattr(tm, "get_current_window", lambda: chat)
    monkeypatch.setattr(tm, "_build_ui_context", lambda: {"window_id": chat._window_id})
    tid = "wp-tab:team-board"
    assert tid not in tm.titleBar._tabs
    team.set_template_for_run_id({"name": "发布审查组"}, "active")
    team.join_team("member", "build", run_id="active", team_label="active")
    qtbot.waitUntil(lambda: tid in tm.titleBar._tabs)
    registry.invoke_titlebar_tab(tid)
    assert tm._content_area.currentWidget()._run_id == "active"
    assert tm._content_area.currentWidget().team.text() == "发布审查组"
    tm._show_conversation_view()
    assert tm._content_area.currentWidget() is chat
    registry.invoke_titlebar_tab(tid)
    board = tm._content_area.currentWidget()
    other = QWidget()
    other._window_id = "outside"
    other.backend = chat.backend
    other._workbench_visible_memory = False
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
        # 活动条使用会话 ID；这里模拟绑定完成后的窗口切换。
        tm._apply_active_window_switch(tm._windows[index], index)
        qtbot.waitUntil(lambda: (tid in tm.titleBar._tabs) == team.is_team_member(tm._windows[index]._window_id))

    switch(1)
    assert tid not in tm.titleBar._tabs and tm._content_area.currentWidget() is other
    switch(0)
    qtbot.waitUntil(lambda: tm._content_area.currentWidget() is board)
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
    qtbot.waitUntil(lambda: tm._content_area.currentWidget() is board)
    assert tm._content_area.currentWidget().tabs.currentIndex() == 1
    tm._show_conversation_view()
    switch(1)
    qtbot.waitUntil(lambda: getattr(tm._content_area.currentWidget(), "tabs", None) is not None)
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


def test_mail_lane_keeps_a_single_task_number_and_the_subject():
    flow = import_module("plugins.team-board.ui.flow")
    for kind in ("任务指派", "交付汇报"):
        mail = {"id": "m", "team_task_id": "T-001", "subject": f"{kind} · T-001 · 核对订单"}
        assert next(flow.mail_events(mail)).subject == f"T-001  {kind} · 核对订单"
        mail["subject"] = "整理 T-0012 的后续"
        assert next(flow.mail_events(mail)).subject == "T-001  整理 T-0012 的后续"
        mail["subject"] = "T-001  更正金额"
        assert next(flow.mail_events(mail)).subject == "T-001 更正金额"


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


def test_lane_spans_cover_processing_rows():
    """时段条按「开始处理 → 结束」的行区间计算，重排后行号同步更新。"""
    flow = import_module("plugins.team-board.ui.flow")

    def mail(mid, created, history):
        return {"id": mid, "type": "task", "to_window": "w2", "created_at": created, "status_history": history}

    model = flow.FlowModel()
    lanes = {"w1": "leader", "w2": "build"}
    mails = [
        mail("m1", 1.0, [{"status": "running", "at": 2.0}, {"status": "done", "at": 9.0}]),
        mail("m2", 3.0, [{"status": "running", "at": 4.0}]),
    ]
    model.apply(lanes, True, [], {"w2": mails})
    assert [model.headerData(col, flow.Qt.Orientation.Horizontal) for col in (2, 3)] == ["leader", "build"]
    assert [e.label for e in model.events] == ["发送", "开始处理", "发送", "开始处理", "已处理"]
    ended, ongoing = model.spans
    assert (ended.first, ended.last, ended.rows, ended.ended) == (1, 4, 4, 9.0)
    assert (ongoing.first, ongoing.rows, ongoing.ended) == (3, 2, 0)
    assert model.span_at(2, "w2") is ended and model.span_at(2, "w1") is None
    assert model.span_at(3, "w2") is ongoing

    # 新事件插到最前面后，已结束时段的行号必须跟着下移
    model.apply(lanes, False, [], {"w2": [mail("m0", 0.0, [{"status": "running", "at": 0.5}])]})
    moved = next(s for s in model.spans if s.ended)
    assert (moved.first, moved.last, moved.rows) == (3, 6, 4)

    # 末尾新增一条无状态邮件：已结束时段区间不变，未结束时段延伸到末行
    model.apply(lanes, False, [], {"w2": [mail("m9", 20.0, [])]})
    assert next(s for s in model.spans if s.ended).rows == 4
    tail = next(s for s in model.spans if not s.ended and s.started == 0.5)
    assert tail.last == model.rowCount() - 1


def test_shared_task_lifecycle_through_tool(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    api = import_module("plugins.system-team.tools.team_tools")
    monkeypatch.setattr(TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
    tm = TeamManager()
    monkeypatch.setattr(api, "_get_team_manage", lambda: tm)
    monkeypatch.setattr(api, "_get_team_manager", lambda: tm)
    for wid in ("leader", "build", "review"):
        tm.join_team(wid, wid, run_id="release")

    def call(wid, action, **kwargs):
        return api._team_task_impl({"team_window_id": wid}, action=action, **kwargs)

    tid = json.loads(call("leader", "create", title="验证发布包").content)["id"]
    barrier = Barrier(2)

    def claim(wid):
        barrier.wait(timeout=5)
        return call(wid, "claim", task_id=tid)

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(claim, ("build", "review")))
    assert sum(not r.error for r in results) == 1
    task = json.loads(next(r.content for r in results if not r.error))
    owner = task["window"]
    assert task["status"] == "in_progress"
    assert json.loads(call(owner, "claim", task_id=tid).content) == {**task, "changed": False, "outcome": "unchanged"}
    assert not tm.get_mailbox_mails(owner)
    for bad in (-1, 101, True, 1.5, "60", 100):
        assert call(owner, "update", task_id=tid, progress=bad).error
    assert json.loads(call(owner, "update", task_id=tid, progress=60).content)["progress"] == 60
    done = json.loads(call(owner, "update", task_id=tid, status="completed").content)
    assert done["progress"] == 100 and done["completed_by_window"] == owner and done["completed_at"]
    for fields in ({"title": "改名"}, {"status": "pending"}, {"assignee": "leader"}, {"progress": 90}):
        assert call("leader", "update", task_id=tid, **fields).error
    assert json.loads(call(owner, "update", task_id=tid, status="completed").content) == {
        **done,
        "changed": False,
        "outcome": "already_completed",
    }
    assert json.loads(call("leader", "delete", task_id=tid).content)["deleted"]
    assert call(owner, "list").content.splitlines() == ["v=5 n=0 f=0 m=false"]
    assert TeamManager().save_team_task(owner, title="下一项")["id"] == "T-002"


def test_team_task_list_is_compact_and_paginated(tmp_path, monkeypatch):
    api = import_module("plugins.system-team.tools.team_tools")
    monkeypatch.setattr(TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
    tm = TeamManager()
    tm.join_team("lead", "lead", run_id="one")
    tm.join_team("build", "build", run_id="one")
    monkeypatch.setattr(api, "_get_team_manager", lambda: tm)
    monkeypatch.setattr(api, "_get_team_manage", lambda: tm)

    tasks = [tm.save_team_task("lead", title=f"Task {index:03d}") for index in range(25)]
    long_title = "详细任务说明" * 40
    history_task = tm.save_team_task("lead", title=long_title, assignee="build")
    _, _, board = tm._task_list("lead", "default")
    board["items"][tasks[0]["id"]]["updated_at"] = history_task["updated_at"] + 1

    first = api._team_task_impl({"team_window_id": "lead"}, action="list").content.splitlines()
    assert first[0] == "v=26 n=26 f=0 m=true"
    assert first[1].startswith(f"- {tasks[0]['id']} Task 000")
    assert first[2].startswith(f"- {history_task['id']} {long_title[:160]}")
    assert len(first[2].split(" ", 2)[2].split(" · ", 1)[0]) <= 161
    assert "改派" not in first[2]

    second = api._team_task_impl({"team_window_id": "lead"}, action="list", offset=20, limit=20).content.splitlines()
    assert second[0] == "v=26 n=26 f=20 m=false" and len(second) == 7

    detail = api._team_task_impl(
        {"team_window_id": "lead"}, action="list", task_id=history_task["id"]
    ).content.splitlines()
    assert detail[0] == "v=26 n=1 f=0 m=false"
    assert detail[1].startswith(f"- {history_task['id']} {long_title} ·") and "· 改派 " in detail[1]

    filtered = api._team_task_impl({"team_window_id": "lead"}, action="list", assignee="build").content.splitlines()
    assert filtered[0] == "v=26 n=1 f=0 m=false" and filtered[1].startswith(f"- {history_task['id']} ")


def test_team_task_markdown_escapes_table_cells_and_shows_optional_columns(tmp_path, monkeypatch):
    api = import_module("plugins.system-team.tools.team_tools")
    monkeypatch.setattr(TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
    tm = TeamManager()
    tm.join_team("lead", "lead", run_id="one")
    monkeypatch.setattr(api, "_get_team_manager", lambda: tm)
    monkeypatch.setattr(api, "_get_team_manage", lambda: tm)

    first = tm.save_team_task("lead", title="协议 | 验收")
    task = tm.save_team_task("lead", title="实现\n接口", depends_on=[first["id"]], blocked_reason="等待 | 输入")
    table = api._team_task_impl({"team_window_id": "lead"}, action="list").content
    assert r"协议 \| 验收" in table
    assert r"实现<br>接口" in table
    assert r"等待 \| 输入" in table
    lines = table.splitlines()
    dependent = next(line for line in lines if line.startswith(f"- {task['id']} "))
    assert f"· 前置 {first['id']} 未就绪" in dependent
    independent = next(line for line in lines if line.startswith(f"- {first['id']} "))
    assert "· 前置" not in independent


def test_team_task_changes_since_version(tmp_path, monkeypatch):
    api = import_module("plugins.system-team.tools.team_tools")
    monkeypatch.setattr(TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
    tm = TeamManager()
    tm.join_team("lead", "lead", run_id="one")
    monkeypatch.setattr(api, "_get_team_manager", lambda: tm)
    monkeypatch.setattr(api, "_get_team_manage", lambda: tm)

    initial_content = api._team_task_impl({"team_window_id": "lead"}, action="list").content
    initial_version = int(initial_content.splitlines()[0].split()[0].split("=")[1])
    created = json.loads(api._team_task_impl({"team_window_id": "lead"}, action="create", title="Delta").content)
    updated = api._team_task_impl({"team_window_id": "lead"}, action="update", task_id=created["id"], progress=25)
    assert not updated.error
    changes = api._team_task_impl(
        {"team_window_id": "lead"}, action="list", since_version=initial_version, limit=1
    ).content
    change_lines = changes.splitlines()
    assert change_lines[0] == "v=2 since=0 f=0 m=true r=false"
    assert change_lines[1].startswith(f"- v1 {created['id']} 更新 · Delta")
    page_two = api._team_task_impl(
        {"team_window_id": "lead"}, action="list", since_version=initial_version, limit=1, offset=1
    ).content
    page_two_lines = page_two.splitlines()
    assert page_two_lines[0] == "v=2 since=0 f=1 m=false r=false"
    assert page_two_lines[1].startswith(f"- v2 {created['id']} 更新 · Delta")

    assert not api._team_task_impl({"team_window_id": "lead"}, action="delete", task_id=created["id"]).error
    deleted = api._team_task_impl({"team_window_id": "lead"}, action="list", since_version=2).content
    deleted_lines = deleted.splitlines()
    assert deleted_lines == ["v=3 since=2 f=0 m=false r=false", f"- v3 {created['id']} 删除"]


def test_team_task_changes_require_refresh_after_history_rollover(tmp_path, monkeypatch):
    api = import_module("plugins.system-team.tools.team_tools")
    monkeypatch.setattr(TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
    tm = TeamManager()
    tm.join_team("lead", "lead", run_id="one")
    monkeypatch.setattr(api, "_get_team_manager", lambda: tm)
    monkeypatch.setattr(api, "_get_team_manage", lambda: tm)

    task = tm.save_team_task("lead", title="长期跟踪项")
    for index in range(257):
        progress = index % 99 + 1
        result = api._team_task_impl({"team_window_id": "lead"}, action="update", task_id=task["id"], progress=progress)
        assert not result.error

    refresh = api._team_task_impl({"team_window_id": "lead"}, action="list", since_version=0).content
    assert refresh.splitlines()[0] == "v=258 since=0 f=0 m=true r=true"
    still_old = api._team_task_impl({"team_window_id": "lead"}, action="list", since_version=1).content
    assert "r=true" in still_old.splitlines()[0]
    caught_up = api._team_task_impl({"team_window_id": "lead"}, action="list", since_version=2).content
    caught_up_lines = caught_up.splitlines()
    assert "r=false" in caught_up_lines[0] and caught_up_lines[1].startswith("- v3 ")


def test_task_dependencies_delay_start_and_release_assignment(tmp_path, monkeypatch):
    api = import_module("plugins.system-team.tools.team_tools")
    monkeypatch.setattr(TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
    tm = TeamManager()
    tm.join_team("lead", "lead", run_id="one")
    tm.join_team("build", "build", run_id="one")
    monkeypatch.setattr(api, "_get_team_manager", lambda: tm)
    monkeypatch.setattr(api, "_get_team_manage", lambda: tm)

    first = tm.save_team_task("lead", title="接口协议")
    followup = api._team_task_impl(
        {"team_window_id": "lead"},
        action="create",
        title="实现接口",
        assignee="build",
        depends_on=[first["id"]],
    )
    task = json.loads(followup.content)
    assert task["waiting_for"] == [first["id"]]
    assert not tm.get_pending_tasks("build")
    assert api._team_task_impl({"team_window_id": "build"}, action="claim", task_id=task["id"]).error
    assert api._team_task_impl(
        {"team_window_id": "lead"}, action="update", task_id=task["id"], status="in_progress"
    ).error

    listed = api._team_task_impl({"team_window_id": "lead"}, action="list", task_id=task["id"]).content
    assert f"· 前置 {first['id']} 未就绪" in listed
    cycle = api._team_task_impl(
        {"team_window_id": "lead"}, action="update", task_id=first["id"], depends_on=[task["id"]]
    )
    assert "循环" in cycle.error
    assert api._team_task_impl({"team_window_id": "lead"}, action="delete", task_id=first["id"]).error

    done = api._team_task_impl({"team_window_id": "lead"}, action="update", task_id=first["id"], status="completed")
    assert not done.error
    (mail,) = tm.get_pending_tasks("build")
    assert mail["team_task_id"] == task["id"]
    listed = api._team_task_impl({"team_window_id": "lead"}, action="list", task_id=task["id"]).content
    assert f"· 前置 {first['id']} 已就绪" in listed
    unlocked = api._team_task_impl({"team_window_id": "lead"}, action="list", since_version=2).content
    ready_change = next(line for line in unlocked.splitlines() if line.startswith(f"- v3 {task['id']} "))
    assert f"· 前置 {first['id']} 已就绪" in ready_change


def test_assignment_description_is_delivered_once_to_current_owner(
    tmp_path, monkeypatch
):
    api = import_module("plugins.system-team.tools.team_tools")
    monkeypatch.setattr(TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
    tm = TeamManager()
    for sid, role in (("l", "leader"), ("a", "build"), ("b", "review")):
        tm.join_team(sid, role, run_id="one")
    tm.join_team("c", "build", run_id="two")
    monkeypatch.setattr(api, "_get_team_manager", lambda: tm)
    monkeypatch.setattr(api, "_get_team_manage", lambda: tm)

    def call(sid, action, **kw):
        return api._team_task_impl({"team_window_id": sid}, action=action, **kw)

    assert call("l", "create", title="缺少约束", description="x" * 4001).error
    first = json.loads(
        call(
            "l",
            "create",
            title="产出报表",
            description="填入本期数据",
            assignee="build",
        ).content
    )
    assert first["notification"] == "sent"
    created = json.loads(
        call(
            "l",
            "create",
            title="核对",
            description="旧要求",
            assignee="review",
            depends_on=[first["id"]],
        ).content
    )
    task = created["id"]
    assert created["notification"] == "waiting"
    assert not tm.get_pending_tasks("b")
    assert call("b", "read_mail", task_id=task).error
    text = "按订单复算 <金额>\n核对表头"
    receipt = json.loads(call("l", "update", task_id=task, description=text).content)
    assert receipt["assignment_mail_id"] == created["assignment_mail_id"]
    assert "复算" not in call("l", "list").content
    assert "复算" in call("l", "list", task_id=task).content
    assert not call("a", "update", task_id=first["id"], status="completed").error
    (envelope,) = tm.get_pending_tasks("b")
    assert envelope["id"] == created["assignment_mail_id"]
    assert envelope["body"] == "核对\n\n" + text
    for _ in range(2):
        data = json.loads(call("b", "read_mail", task_id=task).content)
        assert data["id"] == envelope["id"] and data["text"] == envelope["body"]
    for sid in ("a", "l", "c"):
        assert call(sid, "read_mail", task_id=task).error
    assert not call("l", "update", task_id=task, assignee="build").error
    assert call("b", "read_mail", task_id=task).error
    assert (
        json.loads(call("a", "read_mail", task_id=task).content)["text"]
        == envelope["body"]
    )


def test_report_and_completion_are_one_retry_safe_change(tmp_path, monkeypatch):
    api = import_module("plugins.system-team.tools.team_tools")
    monkeypatch.setattr(TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
    tm = TeamManager()
    for mid, role in (("l", "leader"), ("a", "build"), ("b", "review")):
        tm.join_team(mid, role, run_id="run")
    tm.join_team("second", "leader", run_id="other")
    monkeypatch.setattr(api, "_get_team_manager", lambda: tm)
    monkeypatch.setattr(api, "_get_team_manage", lambda: tm)
    task = tm.save_team_task("l", title="验收", assignee="build")

    def submit(sid="a", report="结果 105，源表与汇总表相符", status="completed"):
        return api._team_task_impl(
            {"team_window_id": sid},
            action="update",
            task_id=task["id"],
            status=status,
            report=report,
        )

    for reason in (
        submit("b"),
        submit(report=""),
        submit(report="x" * 4001),
        submit(status="in_progress"),
    ):
        assert reason.error
    assert tm.get_team_tasks("l")["items"][0]["status"] == "pending"
    with monkeypatch.context() as patch:

        def fail(*args):
            raise OSError("写邮箱失败")

        patch.setattr(tm, "_write_mail", fail)
        queued = json.loads(submit().content)
        assert queued["notification"] == "queued" and queued["progress"] == 100
        assert json.loads(submit().content)["outcome"] == "already_completed"
    tm = TeamManager()
    assert not tm.get_pending_tasks("l")
    tm.retry_assignment_notifications("l")
    tm.retry_assignment_notifications("l")
    (mail,) = tm.get_mailbox_mails("l")
    assert mail["completion_report"] and mail["team_task_id"] == task["id"]
    assert mail["id"] == queued["report_mail_id"] and "结果 105" in mail["body"]
    assert not tm.get_mailbox_mails("second")
    assert not submit().error
    assert submit(report="另一个结果").error
    assert len(tm.get_mailbox_mails("l")) == 1
    assert (
        "结果 105"
        in api._team_task_impl(
            {"team_window_id": "l"}, action="list", task_id=task["id"]
        ).content
    )
    assert (
        "结果 105"
        not in api._team_task_impl({"team_window_id": "l"}, action="list").content
    )
    own = tm.save_team_task("l", title="汇总", assignee="leader")
    tm.save_team_task("l", task_id=own["id"], status="completed", report="交付")
    assert len(tm.get_mailbox_mails("l")) == 1


def test_pending_report_goes_only_to_acting_leader(tmp_path, monkeypatch):
    monkeypatch.setattr(TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
    tm = TeamManager()
    for mid, role in (("lead", "leader"), ("r", "review"), ("b", "build")):
        tm.join_team(mid, role, run_id="one")
    task = tm.save_team_task("lead", title="汇报", assignee="build")
    with monkeypatch.context() as patch:

        def fail(*args):
            raise OSError("等待接任")

        patch.setattr(tm, "_write_mail", fail)
        receipt = tm.save_team_task(
            "b", task_id=task["id"], status="completed", report="已完成"
        )
        assert receipt["notification"] == "queued"
    tm.leave_team("lead")
    assert tm.get_leader_window_id(run_id="one") == "r"
    tm.retry_assignment_notifications("r")
    (mail,) = tm.get_pending_tasks("r")
    assert mail["to_agent"] == "review" and mail["id"] == receipt["report_mail_id"]
    assert mail["to_run_id"] == "one"


def test_report_retarget_survives_failure_after_mailbox_write(tmp_path, monkeypatch):
    """原队长离开、补投成功但清发件箱失败，重启后即使换队长也不能重复发。"""
    monkeypatch.setattr(TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
    tm = TeamManager()
    for mid, role in (("l", "leader"), ("a", "review"), ("b", "build"), ("p", "plan")):
        tm.join_team(mid, role, run_id="run")
    task = tm.save_team_task("l", title="验收", assignee="build")
    with monkeypatch.context() as patch:
        def reject(*args):
            raise OSError("邮箱暂不可写")

        patch.setattr(tm, "_write_mail", reject)
        rec = tm.save_team_task("b", task_id=task["id"], status="completed", report="已验收")
        assert rec["notification"] == "queued"
    tm.leave_team("l")
    tm.set_leader_window_id("a")
    commit = tm._commit_task_list
    with monkeypatch.context() as patch:
        def fail_cleanup(key, path, board):
            if not board["outbox"]:
                raise OSError("清理发件箱前中断")
            commit(key, path, board)

        patch.setattr(tm, "_commit_task_list", fail_cleanup)
        with pytest.raises(OSError, match="中断"):
            tm.retry_assignment_notifications("a")
    (mail,) = tm.get_pending_tasks("a")
    assert mail["id"] == rec["report_mail_id"]
    tm.set_leader_window_id("p")
    restored = TeamManager()
    restored.retry_assignment_notifications("p")
    assert not restored.get_pending_tasks("p")
    assert len(restored.get_pending_tasks("a")) == 1
    assert not restored._task_list("b", "default")[2]["outbox"]


def test_team_mail_read_returns_scoped_pages(tmp_path, monkeypatch):
    api = import_module("plugins.system-team.tools.team_tools")
    monkeypatch.setattr(TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
    tm = TeamManager()
    tm.join_team("worker", "build", run_id="one")
    tm.join_team("other", "review", run_id="one")
    monkeypatch.setattr(api, "_get_team_manager", lambda: tm)
    body = "完整邮件正文。" * 900
    mail_id = "mail_long_body"
    tm._write_mail(
        "default",
        "worker",
        {
            "id": mail_id,
            "type": "task",
            "to_window": "worker",
            "from_window": "lead",
            "from_agent": "lead",
            "subject": "完整正文分页",
            "body": body,
        },
    )

    first = json.loads(
        api._team_task_impl({"team_window_id": "worker"}, action="read_mail", task_id=mail_id, limit=4000).content
    )
    assert first["text"] == body[:4000] and first["next"] == 4000
    last = json.loads(
        api._team_task_impl(
            {"team_window_id": "worker"},
            action="read_mail",
            task_id=mail_id,
            offset=first["next"],
            limit=8000,
        ).content
    )
    assert last["text"] == body[4000:] and last["next"] is None
    assert api._team_task_impl({"team_window_id": "other"}, action="read_mail", task_id=mail_id).error
    assert api._team_task_impl({"team_window_id": "worker"}, action="read_mail", task_id="../mail_long_body").error


def test_assignment_mail_recovers_and_stale_assignments_stop(tmp_path, monkeypatch):
    monkeypatch.setattr(TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
    tm = TeamManager()
    for wid in ("lead", "build", "review"):
        tm.join_team(wid, wid, run_id="one")
    with monkeypatch.context() as patch:

        def unavailable(*args):
            raise OSError("邮箱暂时无法写入")

        patch.setattr(tm, "_write_mail", unavailable)
        queued = tm.save_team_task("lead", title="验证构建", assignee="build")
        assert queued["notification"] == "queued"
    tm = TeamManager()
    tid = queued["id"]
    assert len(tm.get_team_tasks("lead")["items"]) == 1
    # 模拟邮件投递成功、发件箱清理写盘失败后重启。
    with monkeypatch.context() as patch:
        patch.setattr(tm, "_commit_task_list", unavailable)
        with pytest.raises(OSError):
            tm.retry_assignment_notifications("build")
    (mail,) = tm.get_pending_tasks("build")
    assert mail["team_task_id"] == tid
    tm.mark_mail_running(mail["id"], "build")
    tm = TeamManager()
    tm.retry_assignment_notifications("build")
    (mail,) = tm.get_mailbox_mails("build")
    assert mail["status"] == "running" and mail["id"] == queued["assignment_mail_id"]
    tm.mark_mail_pending(mail["id"], "build")
    tm.save_team_task("lead", task_id=tid, assignee="review")
    tm.save_team_task("lead", task_id=tid, assignee="review", progress=60)
    (released,) = tm.get_pending_tasks("build")
    assert released["release_event"] and "review@review" in released["body"]
    (mail,) = tm.get_pending_tasks("review")
    assert mail["team_task_id"] == tid and len(tm.get_mailbox_mails("review")) == 1
    tm.save_team_task("lead", action="delete", task_id=tid)
    assert not tm.get_pending_tasks("review")
    assert len(tm.get_mailbox_mails("review")) == 1


def test_legacy_completed_task_is_locked(tmp_path, monkeypatch):
    monkeypatch.setattr(TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
    tm = TeamManager()
    tm.join_team("build", "build", run_id="one")
    _, path, _ = tm._task_list("build", "default")
    old = {"id": "T-007", "status": "completed", "title": "旧交付", "owner": "", "window": ""}
    tm._write_json(path, {"version": 12, "items": {old["id"]: old}})
    tm = TeamManager()
    assert tm.get_team_tasks("build")["items"][0]["progress"] == 100
    with pytest.raises(ValueError):
        tm.save_team_task("build", task_id=old["id"], status="pending")
    tm.save_team_task("build", action="delete", task_id=old["id"])
    assert tm.save_team_task("build", title="下一项")["id"] == "T-008"


def test_reassignment_ledger_and_duplicate_completion(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
    tm = TeamManager()
    for who in ("lead", "plan", "review"):
        tm.join_team(who, who, run_id="one")
    tid = tm.save_team_task("lead", title="回归验证", assignee="plan")["id"]
    original = tm._write_mail

    def fail_release(team_name, wid, mail):
        if wid == "plan":
            raise OSError("原负责人邮箱暂不可用")
        original(team_name, wid, mail)

    with monkeypatch.context() as patch:
        patch.setattr(tm, "_write_mail", fail_release)
        moved = tm.save_team_task("lead", task_id=tid, assignee="review")
        assert moved["notification"] == "queued"
    tm = TeamManager()
    tm.retry_assignment_notifications("plan")
    assert tm.get_pending_tasks("plan")[0]["release_event"]
    assert len(tm.get_mailbox_mails("review")) == 1
    done = tm.save_team_task("plan", task_id=tid, status="completed")
    before = tm.get_team_tasks("lead")
    repeat = tm.save_team_task("review", task_id=tid, status="completed")
    assert done["changed"] and done["outcome"] == "completed"
    assert repeat == {**done, "changed": False, "outcome": "already_completed"}
    assert tm.get_team_tasks("lead") == before
    assert repeat["owner"] == "review" and repeat["completed_by"] == "plan"
    view = import_module("plugins.team-board.ui.board").TeamBoard()
    qtbot.addWidget(view)
    view._tasks = {tid: before["items"][0]}
    view._render_tasks()
    assert (view.table.item(0, 3).text(), view.table.item(0, 4).text()) == ("review", "plan")
    assert "plan@plan → review@review" in view.detail.toPlainText()
    assert [(e["from_window"], e["to_window"], e["by"]) for e in repeat["assignment_history"]] == [
        ("", "plan", "lead"),
        ("plan", "review", "lead"),
    ]
    with pytest.raises(ValueError):
        tm.save_team_task("review", task_id=tid, status="pending")


def test_team_tool_batch_numbers_follow_call_order(tmp_path, monkeypatch):
    from tests.runtime_probe import dispatch_calls
    from plugins.tool_backend.toolkit.registry import ToolRegistry

    monkeypatch.setattr(TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
    tm = TeamManager()
    tm.join_team("lead", "lead", run_id="one")
    api = import_module("plugins.system-team.tools.team_tools")
    reg = ToolRegistry()
    from plugins.tool_backend.loaders.plugin_tool_loader import _PluginRegistryProxy

    with monkeypatch.context() as config:
        config.setattr("drifox_zero.sdk.caps_for", lambda name, **kwargs: {"enabled": True}.get)
        api.register(_PluginRegistryProxy(reg, "system-team"))
    assert reg.has("team_task")
    monkeypatch.setattr(ToolRegistry, "get_instance", classmethod(lambda cls: reg))
    # 临时表只需要显式注册的团队工具，避免在这张表上预热后让真实注册表误以为已加载。
    monkeypatch.setattr("plugins.tool_backend.toolkit._plugin_tools_loaded", True)
    monkeypatch.setattr(api, "_get_team_manage", lambda: tm)

    def invoke(cid,name,args):
        return dict(ok=True,content=api._team_task_impl({"team_window_id":"lead"},**args).content)
    worker = SimpleNamespace(
        tool_resources=None, tools=[reg.get("team_task").schema], session_id="",
        permission_check_callback=None, test_invoke=invoke,
        _current_tool_calls={
            n: {"id":n,"function": {"name": "team_task", "arguments": {"action": "create", "title": n}}}
            for n in ("甲", "乙", "丙", "丁")
        },
    )
    result = [json.loads(row["content"]) for row in dispatch_calls(worker)]
    assert [(t["title"], t["id"]) for t in result] == [
        ("甲", "T-001"),
        ("乙", "T-002"),
        ("丙", "T-003"),
        ("丁", "T-004"),
    ]
    _, path, board = tm._task_list("lead", "default")
    tm._write_json(path, {**board, "items": dict(reversed(board["items"].items()))})
    assert [t["id"] for t in TeamManager().get_team_tasks("lead")["items"]] == [t["id"] for t in result]
