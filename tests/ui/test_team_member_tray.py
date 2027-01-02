"""完整主窗口内验证团队寻址、独立状态和输入托盘。"""

from pathlib import Path

import pytest
from plugins.session_backend.services.clients import by_scope
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QPushButton

from tests.ui.test_unified_session_flow import _seed_session

pytestmark = pytest.mark.ui


@pytest.fixture
def loaded_team_plugins(ui_app, qtbot):
    from plugins.extension_host.managers.plugin_manager import PluginManager
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    registry = UIPluginRegistry.get_instance()
    plugins = Path(__file__).resolve().parents[2] / "plugins"
    qtbot.waitUntil(lambda: not ui_app["chat_window"]._initialization_in_progress, timeout=25000)
    # ui_app 只构造窗口，没有运行 main.py 的插件清单扫描。
    manager = PluginManager.get_instance()
    if not manager.is_initialized():
        manager.initialize(ui_app["data_dir"])
    added = []
    for name in ("system-team", "team-board"):
        if name not in registry.list_loaded_plugins():
            assert registry.load_plugin(name, plugins / name)
            added.append(name)
    yield registry
    for name in reversed(added):
        registry.unload_plugin(name)
    ui_app["tm"]._update_shared_launcher()


@pytest.fixture
def drawer_plugins(ui_app, loaded_team_plugins):
    from plugins.qt_frontend.widgets.cards.settings.plugin_config_form import PluginConfigForm

    form = PluginConfigForm("system-team")
    switch = form._rows["enabled"]
    previous = switch.isChecked()
    switch.setChecked(True)
    ui_app["tm"]._update_shared_launcher()
    yield loaded_team_plugins
    switch.setChecked(previous)
    form.deleteLater()
    # 热重载会在下一帧刷新工作台，须在共享窗口销毁前执行。
    ui_app["app"].processEvents()


def test_team_setting_live_registration(ui_app, qtbot, loaded_team_plugins):
    from plugins.qt_frontend.widgets.cards.settings.plugin_config_form import PluginConfigForm
    from plugins.tool_backend.toolkit.registry import ToolRegistry

    view = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not view._initialization_in_progress, timeout=25000)
    form = PluginConfigForm("system-team")
    qtbot.addWidget(form)
    switch = form._rows["enabled"]
    names = {"team_manage", "team_send_message", "team_task", "team_review_permission"}

    def entries():
        return [b for b in view._plugin_input_buttons if b.objectName() == "team-collaboration"]

    assert not switch.isChecked()
    assert not entries()
    assert not names.intersection(ToolRegistry.get_instance().names())
    try:
        for enabled in (True, False, True, False):
            switch.setChecked(enabled)
            qtbot.waitUntil(lambda: len(entries()) == int(enabled), timeout=5000)
            assert names.intersection(ToolRegistry.get_instance().names()) == (names if enabled else set())
    finally:
        switch.setChecked(False)


@pytest.fixture
def member_sessions(ui_app, qtbot, team_manager):
    host, view = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not view._initialization_in_progress, timeout=25000)
    original = view.session_manager.get_current_session()
    ids = []

    def add(role, run):
        session = view._create_team_member_session(
            role, run_id=run, team_label="同名团队", is_leader=role == "leader",
            trigger_hook=False, initial_messages=[{"role": "user", "content": role}],
        )
        assert session is not None
        ids.append(session.session_id)
        return session.session_id

    yield add
    if original:
        view.backend.set_current_session(original)
        view._display_current_session()
    for sid in ids:
        team_manager.leave_team(sid)
        view.history_manager.delete_history_by_id(sid, missing_ok=True)
    view._drop_session_workspace_states(ids)
    host._sync_team_tray()


def test_switch_same_role_and_remove_active_member(ui_app, qtbot, drawer_plugins, member_sessions, team_manager):
    host, view = ui_app["tm"], ui_app["chat_window"]
    first = member_sessions("build", "team-a")
    leader = member_sessions("leader", "team-a")
    second = member_sessions("build", "team-a")
    other = member_sessions("leader", "team-b")
    assert len({first, second, leader, other}) == 4
    for i, sid in enumerate((first, second)):
        host._select_team_member(sid)
        assert host.get_current_window() is view and view._current_session_id == sid
        view.input_area.setPlainText(f"草稿 {i}")
    for i, sid in enumerate((first, second)):
        host._select_team_member(sid)
        assert view.input_area.toPlainText() == f"草稿 {i}"
        assert view.session_manager.get_current_session().session_id == sid
        assert view._team_run_id == "team-a"
    assert host._windows == [view]
    assert view._archive_session_by_id(second)
    qtbot.waitUntil(lambda: not view.history_manager.is_archiving(second))
    assert view._current_session_id != second and not view.backend.owns_session(second)
    assert team_manager.is_team_member(first) and team_manager.is_team_member(leader)
    assert team_manager.get_member_run_id(other) == "team-b"


def test_first_use_completion_and_model_panels(ui_app, qtbot, monkeypatch, tmp_path):
    origin = ui_app["chat_window"]
    tm = ui_app["tm"]
    qtbot.waitUntil(lambda: not origin._initialization_in_progress, timeout=25000)
    w = origin
    tm.enter_new_chat()
    w.input_area.clear()
    try:
        monkeypatch.setattr(w, "_get_current_workdir", lambda: str(tmp_path))
        w.input_area.insertPlainText("@")
        qtbot.waitUntil(lambda: hasattr(w, "_file_mention_card") and w._file_mention_card.is_card_visible)
        mention = w._file_mention_card
        w.input_area.clear()
        w.input_area.insertPlainText("/")
        qtbot.waitUntil(lambda: hasattr(w, "_command_card"))
        command = w._command_card
        w.input_area.clear()
        w.input_area.insertPlainText("@")
        assert w._file_mention_card is mention
        w.input_area.clear()
        assert w._command_card is command and w._file_mention_card is mention
        w._ensure_model_selector_card_content()
        assert w._model_selector_card_content is not None
        w._ensure_model_config_popup()
        assert w._model_config_popup is not None
        w._ensure_share_card()
        content = w._share_card_content
        w._ensure_share_card()
        assert content is not None and content is w._share_card_content
    finally:
        w.input_area.clear()


@pytest.fixture
def team_manager(ui_app, tmp_path, monkeypatch):
    from plugins.tool_backend.team.team_manager import TeamManager

    # 主窗口已分配过 ID，隔离团队数据时沿用同一个编号器，避免覆盖发起会话的卡片。
    allocate = TeamManager.get_instance().generate_window_id
    monkeypatch.setattr(TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
    manager = TeamManager()
    monkeypatch.setattr(manager, "generate_window_id", allocate)
    monkeypatch.setattr(TeamManager, "_instance", manager)
    return manager


def test_origin_runs_and_board(ui_app, qtbot, drawer_plugins, team_manager, member_sessions):
    from PyQt5 import sip

    host, source = ui_app["tm"], ui_app["chat_window"]
    sid = "tray-origin"
    _seed_session(source, sid, sid, [{"role": "user", "content": "origin"}])
    source._switch_to_session_by_id(sid)
    manager = team_manager
    leaders = []
    try:
        for rid in ("first", "second"):
            manager.link_origin(rid, sid, "同名团队")
            leaders.append(member_sessions("leader", rid))
        host._sync_team_tray()
        qtbot.waitUntil(lambda: hasattr(host._team_tray, "list"), timeout=3000)
        tray = host._team_tray
        tray.toggle.click()
        qtbot.waitUntil(tray.strip.isVisible)
        qtbot.waitUntil(lambda: tray.list.count() == 2, timeout=3000)
        tray.list.setCurrentRow(1)
        assert tray.selected_run() == "second"
        host._sync_team_tray()
        assert tray.selected_run() == "second"
        assert not tray.controller.dispatch(sid, "second", leaders[0], "不能串队")
        assert not tray.controller.dispatch("stale", "second", leaders[1], "不能串会话")
        assert "我的团队 2" in tray.toggle.text()
        tab = "wp-tab:team-board"
        assert tab not in host.titleBar._tabs
        assert "team_drawer" not in drawer_plugins.get_workspace_page("team-board").metadata
        assert not any(b.text() == "看板" for b in source._composer_tray.findChildren(QPushButton))
        tray.enter.click()
        assert source._current_session_id == leaders[1]
        assert not any(b.text() == "看板" for b in source._composer_tray.findChildren(QPushButton))
        qtbot.waitUntil(lambda: tab in host.titleBar._tabs)
        qtbot.mouseClick(host.titleBar._tabs[tab], Qt.MouseButton.LeftButton)
        board = host._content_area.currentWidget()
        assert board._run_id == "second"
        qtbot.waitUntil(board.return_button.isVisible)
        board.return_button.click()
        assert source._current_session_id == sid
        assert not board._timer.isActive()
        tray.enter.click()
        assert source._current_session_id == leaders[1]
        assert host._content_area.currentWidget() is source
        host._team_tray.back.click()
        assert source._current_session_id == sid
        assert tray.selected_run() == "second"
        drawer_plugins.unload_plugin("system-team")
        qtbot.waitUntil(lambda: sip.isdeleted(tray))
        assert source._composer_tray._members is None
        assert drawer_plugins.load_plugin(
            "system-team", Path(__file__).resolve().parents[2] / "plugins" / "system-team"
        )
        qtbot.waitUntil(lambda: host._team_tray is not None)
        assert host._team_tray.list.count() == 2
        drawer_plugins.unload_plugin("team-board")
        host._update_shared_launcher()
        assert all(t.tab_id != tab for t in drawer_plugins.get_titlebar_tabs())
        assert host._team_tray.send.isEnabled()
        qtbot.waitUntil(lambda: sip.isdeleted(board))
        assert drawer_plugins.load_plugin("team-board", Path(__file__).resolve().parents[2] / "plugins" / "team-board")
        host._update_shared_launcher()
        tray = host._team_tray
        tray.list.setCurrentRow(1)
        tray.enter.click()
        qtbot.waitUntil(lambda: tab in host.titleBar._tabs)
        qtbot.mouseClick(host.titleBar._tabs[tab], Qt.MouseButton.LeftButton)
        board = host._content_area.currentWidget()
        assert board._run_id == "second"
        board.return_button.click()
        assert host._windows == [source]
    finally:
        if source._current_session_id == sid:
            host.enter_new_chat()
        source.history_manager.delete_history_by_id(sid, missing_ok=True)
        source._drop_session_workspace_states([sid])


def test_invalid_team_template_name_reports_error_without_losing_members(
    ui_app, team_manager, member_sessions, monkeypatch
):
    from plugins.qt_frontend import main_widget

    host, source = ui_app["tm"], ui_app["chat_window"]
    sid = member_sessions("leader", "save-run")
    host._bind_session(sid)
    errors = []
    monkeypatch.setattr(main_widget.InfoBar, "error", lambda title, message, **kwargs: errors.append((title, message)))
    source._handle_team_command("--save=invalid.name")
    assert len(errors) == 1 and "模板名非法" in errors[0][1]
    assert source._current_session_id == sid and team_manager.is_team_member(sid)


def test_repeated_disband_does_not_close_another_running_team(ui_app, drawer_plugins, team_manager, member_sessions):
    host, source = ui_app["tm"], ui_app["chat_window"]
    first = member_sessions("leader", "closed-run")
    other = member_sessions("leader", "live-run")
    other_build = member_sessions("build", "live-run")
    host._bind_session(other)
    source.input_area.setPlainText("保留正在运行的团队")
    # 关闭后再次收到旧按钮的请求，不能退回到全体成员。
    host._on_team_close_requested("closed-run")
    assert not team_manager.is_team_member(first)
    host._on_team_close_requested("closed-run")
    assert {m["window_id"] for m in team_manager.get_members()} == {other, other_build}
    assert source._current_session_id == other and source._team_run_id == "live-run"
    assert source.input_area.toPlainText() == "保留正在运行的团队"


def test_new_task_leaves_other_team_session_untouched(ui_app, qtbot, drawer_plugins, team_manager, member_sessions):
    host, source = ui_app["tm"], ui_app["chat_window"]
    first = member_sessions("leader", "run-a")
    other = member_sessions("leader", "run-b")
    member_sessions("build", "run-a")
    host._bind_session(other)
    source.input_area.setPlainText("保留 B 团队的草稿")
    host._bind_session(first)
    host._on_team_new_task_requested("run-a")
    new_run = team_manager.get_member_run_id(source._current_session_id)
    assert new_run and new_run not in ("run-a", "run-b")
    ids = [row["window_id"] for row in team_manager.get_members(run_id=new_run)]
    assert len(ids) == 2
    host._bind_session(other)
    assert source._team_run_id == "run-b"
    assert source.input_area.toPlainText() == "保留 B 团队的草稿"
    for sid in ids:
        team_manager.leave_team(sid)
        source.history_manager.delete_history_by_id(sid, missing_ok=True)
    source._drop_session_workspace_states(ids)


def test_history_member_entry_refreshes_team_titlebar_tab(ui_app, qtbot, drawer_plugins, team_manager):
    """从历史侧栏进入团队成员会话：顶栏「团队」入口必须跟随当前成员身份出现。

    历史侧栏点击成员行走 ``team.session.enter_member`` → ``_on_team_member_selected``
    → ``_load_session_from_record``（不经过 ``_bind_session``/activeTabChanged）；
    若顶栏只在 activeTabChanged 同步，就会停在上一普通会话的无团队入口状态。
    """

    host, source = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not source._initialization_in_progress, timeout=25000)
    tab = "wp-tab:team-board"
    normal_sid = "ui-titlebar-normal"
    member_sid = "ui-titlebar-member"
    orig_session = source.session_manager.get_current_session()
    try:
        _seed_session(source, normal_sid, "普通会话", [{"role": "user", "content": "hi"}])
        source._switch_to_session_by_id(normal_sid)
        qtbot.wait(150)
        assert source._current_session_id == normal_sid
        assert tab not in host.titleBar._tabs

        _seed_session(source, member_sid, "成员会话", [{"role": "user", "content": "hi"}])
        team_manager.join_team(member_sid, "build", run_id="run-titlebar", team_label="标题栏回归队")
        assert tab not in host.titleBar._tabs

        source._on_team_member_selected(
            {
                "session_id": member_sid,
                "team_run_id": "run-titlebar",
                "agent_name": "build",
                "title": "成员会话",
            }
        )
        qtbot.waitUntil(lambda: source._current_session_id == member_sid, timeout=5000)
        qtbot.waitUntil(lambda: tab in host.titleBar._tabs, timeout=5000)
    finally:
        team_manager.leave_team(member_sid)
        if orig_session is not None and source.session_manager.get_current_session() is not orig_session:
            source.session_manager.set_current_session(orig_session)
            source._display_current_session()
        for sid in (normal_sid, member_sid):
            try:
                source.history_manager.delete_history_by_id(sid, missing_ok=True)
            except Exception:
                pass
            try:
                from plugins.session_backend.services.clients import by_scope

                manager = by_scope(source._window_id).session_manager
                manager.sessions = [
                    s for s in manager.sessions if getattr(s, "session_id", "") != sid
                ]
            except Exception:
                pass


@pytest.mark.parametrize("disabled", ["tools", "team_review_permission"])
def test_team_dialog_repairs_disabled_tools(ui_app, qtbot, drawer_plugins, team_manager, disabled):
    from PyQt5.QtWidgets import QAbstractButton, QApplication

    from plugins.extension_host.host import PluginHostService
    from plugins.extension_host.managers.plugin_manager import PluginManager
    from plugins.tool_backend.toolkit.registry import ToolRegistry

    pm = PluginManager.get_instance()
    host = PluginHostService.get_instance()
    registry = ToolRegistry.get_instance()
    view = ui_app["chat_window"]
    sid = "team-repair-" + disabled
    _seed_session(view, sid, "工具恢复", [{"role": "user", "content": "测试"}])
    view._switch_to_session_by_id(sid)
    qtbot.waitUntil(lambda: view._current_session_id == sid)

    def toggle(enabled):
        if disabled == "tools":
            pm.set_component_enabled("system-team", "tools", enabled)
            host.on_plugin_component_toggled("system-team", "tools", enabled)
        else:
            pm.set_item_enabled("system-team", "tools", disabled, enabled)
            host.on_plugin_item_toggled("system-team", "tools", disabled, enabled)

    def button(name):
        return next((w for w in QApplication.allWidgets()
                     if isinstance(w, QAbstractButton) and w.isVisible() and w.objectName() == name), None)

    try:
        toggle(False)
        assert not registry.has("team_review_permission")
        for repair in (False, True):
            view._build_plugin_input_buttons()
            next(b for b in view._plugin_input_buttons if b.objectName() == "team-collaboration").click()
            qtbot.waitUntil(lambda: button("teamConfirm") is not None, timeout=3000)
            assert not button("teamConfirm").isEnabled()
            assert not registry.has("team_review_permission")
            if repair:
                button("teamEnableTools").click()
                qtbot.waitUntil(lambda: button("teamConfirm").isEnabled(), timeout=3000)
                for name in ("team_manage", "team_task", "team_send_message", "team_review_permission"):
                    assert registry.get(name).source == "plugin:system-team"
                assert not team_manager.get_members()
            button("teamCancel").click()
            qtbot.waitUntil(lambda: button("teamConfirm") is None)
    finally:
        if not registry.has("team_review_permission"):
            toggle(True)


@pytest.mark.parametrize("carry", [True, False])
def test_team_dialog_draft_return_and_exit(
    ui_app, qtbot, drawer_plugins, team_manager, monkeypatch, tmp_path, carry
):
    """点击真正的输入按钮，验证附件、草稿、返回、忙碌保护和退出后历史。"""
    from types import SimpleNamespace
    from PyQt5.QtWidgets import QAbstractButton, QApplication
    from plugins.qt_frontend.capabilities.team_controls import team_controls
    from tools.eol_guard import write_text_keep_eol

    host, view = ui_app["tm"], ui_app["chat_window"]
    sid = f"tray-start-{carry}"
    _seed_session(view, sid, "源会话", [{"role": "user", "content": "项目已有背景"}])
    view._switch_to_session_by_id(sid)
    qtbot.waitUntil(lambda: view._current_session_id == sid)
    roles = ["leader", "plan", "build", "review"]
    monkeypatch.setattr(
        by_scope(view._window_id).backend.agent_manager,
        "list_agents",
        lambda *a, **k: [SimpleNamespace(name=n, mode="all") for n in roles],
    )
    view._build_plugin_input_buttons()
    host._sync_team_tray()
    entry = next(
        b for b in view._plugin_input_buttons if b.objectName() == "team-collaboration"
    )

    def button(name):
        return next(
            (
                w
                for w in QApplication.allWidgets()
                if isinstance(w, QAbstractButton)
                and w.isVisible()
                and w.objectName() == name
            ),
            None,
        )

    def open_popup():
        entry.click()
        qtbot.waitUntil(lambda: button("teamConfirm") is not None, timeout=2000)
        return button("teamConfirm")

    api = team_controls(view)
    path = tmp_path / "draft.txt"
    write_text_keep_eol(path, "附件")
    text = "@同名 保留这份草稿"
    refs = [{"start": 0, "title": "同名", "session_id": "ref-b"}]
    ids = []
    try:
        box = view.input_area
        box.setPlainText(text)
        box.convert_placeholders_to_mentions([], refs)
        assert box.session_references(text) == refs
        assert view._add_attachment(str(path))
        assert entry.text() == "团队"
        open_popup()
        button("teamCancel").click()
        qtbot.waitUntil(lambda: button("teamConfirm") is None)
        assert view._current_session_id == sid and not team_manager.get_members()
        assert box.toPlainText() == text and view._attachments == [str(path)]
        confirm = open_popup()
        check = button("teamCarryDraft")
        assert check.isChecked()
        if not carry:
            check.click()
        confirm.click()
        qtbot.waitUntil(lambda: len(team_manager.get_members()) == 4, timeout=4000)
        ids = [m["window_id"] for m in team_manager.get_members()]
        leader = view._current_session_id
        run = team_manager.get_member_run_id(leader)
        assert leader == team_manager.get_leader_window_id(run_id=run) and run
        assert team_manager.origin_session(run) == sid
        # 置顶的占位应作为普通会话保留。无正文且未置顶的成员应随离队清理。
        blank = next(mid for mid in ids if mid != leader)
        for mid in ids:
            if mid != blank:
                assert view.history_manager.set_session_pinned(mid, True)
        assert box.toPlainText() == (text if carry else "")
        assert box.session_references(text) == (refs if carry else [])
        assert view._input_draft_refs.get(sid, []) == ([] if carry else refs)
        assert view._attachments == ([str(path)] if carry else [])
        assert entry.text() == "离开团队"
        task = team_manager.save_team_task(leader, title="测试进度条", assignee="leader")
        tray = host._team_tray
        qtbot.waitUntil(lambda: tray.progress.text() == "已完成 0/1", timeout=2500)
        team_manager.save_team_task(leader, task_id=task["id"], status="blocked", blocked_reason="等待数据")
        qtbot.waitUntil(lambda: "1 受阻" in tray.progress.text(), timeout=2500)
        team_manager.save_team_task(leader, task_id=task["id"], status="completed")
        qtbot.waitUntil(lambda: tray.progress.text() == "已完成 1/1", timeout=2500)
        resolved = []
        api["describe"](leader, lambda snapshot, error: resolved.append((snapshot, error)))
        qtbot.waitUntil(lambda: bool(resolved))
        before, error = resolved[0]
        assert error is None
        with pytest.raises(ValueError, match="已切换"):
            api["describe"](sid, lambda *_: pytest.fail("不得请求旧会话"))
        def expect_leave_error(message, **overrides):
            result = []
            values = dict(expected_session_id=leader, run_id=run, members=before["members"], leader=leader, disband=True)
            api["leave"](**{**values, **overrides}, settled=lambda value, error: result.append((value, error)))
            qtbot.waitUntil(lambda: bool(result))
            value, error = result[0]
            assert value is None and isinstance(error, ValueError) and message in str(error)

        expect_leave_error("已变化", members={})
        expect_leave_error("任务或待处理来信已变化", task_version=before["task_version"] - 1)
        assert len(team_manager.get_members()) == 4
        other = next(mid for mid in ids if mid != leader)
        team_manager.set_member_runtime_status(other, "busy")
        expect_leave_error("处理任务")
        confirm = open_popup()
        assert confirm.text() == "切回普通对话"
        confirm.click()
        qtbot.waitUntil(lambda: view._current_session_id == sid)
        assert len(team_manager.get_members()) == 4
        assert box.toPlainText() == ("" if carry else text)
        assert box.session_references(text) == ([] if carry else refs)
        assert view._attachments == ([] if carry else [str(path)])
        team_manager.set_member_runtime_status(other, "idle")
        assert not tray._updates.isActive()
        qtbot.waitUntil(lambda: button("resumeTeam") is not None, timeout=2500)
        button("resumeTeam").click()
        qtbot.waitUntil(lambda: entry.text() == "离开团队")
        confirm = open_popup()
        assert button("teamDisband").isChecked()
        if not carry:
            departing = view._current_session_id
            button("teamLeaveOne").click()
            confirm.click()
            qtbot.waitUntil(lambda: not team_manager.is_team_member(departing))
            successor = team_manager.get_leader_window_id(run_id=run)
            assert successor
            qtbot.waitUntil(lambda: view._current_session_id == successor, timeout=10000)
            assert view._team_run_id == run and entry.text() == "离开团队"
            host._request_history_activation(sid)
            qtbot.waitUntil(lambda: view._current_session_id == sid)
            qtbot.waitUntil(lambda: button("resumeTeam") is not None, timeout=2500)
            button("resumeTeam").click()
            qtbot.waitUntil(lambda: view._current_session_id == successor, timeout=10000)
            assert len(team_manager.get_members(run_id=run)) == 3
            assert not team_manager.is_team_member(departing)
            confirm = open_popup()
        from drifox_zero.sdk import scale_font_size

        for control in (button("teamLeaveOne"), button("teamDisband"), button("teamCancel"), confirm):
            assert control.font().pixelSize() == scale_font_size(14), control.objectName()
        confirm.click()
        qtbot.waitUntil(lambda: not team_manager.get_members())
        qtbot.waitUntil(lambda: not view._team_agent_name and not view._team_run_id and entry.text() == "团队")
        assert view._tool_permission_controller.get_active_agent_name() is None
        for mid in ids:
            rec = view.history_manager.get_session_by_session_id(mid)
            if mid == blank:
                assert rec is None
                continue
            assert (
                rec
                and not rec.get("team_run_id")
                and not (rec.get("metadata") or {}).get("team")
            )
    finally:
        if cancel := button("teamCancel"):
            cancel.click()
        view._clear_attachments()
        view.input_area.clear()
        view._create_new_session()
        for mid in {sid, *ids, *(m["window_id"] for m in team_manager.get_members())}:
            if team_manager.is_team_member(mid):
                team_manager.leave_team(mid)
            view.history_manager.delete_history_by_id(mid, missing_ok=True)
        view._drop_session_workspace_states([sid, *ids])
        host._sync_team_tray()
