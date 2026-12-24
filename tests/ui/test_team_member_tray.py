"""完整主窗口内验证团队寻址、独立状态和输入托盘。"""

from pathlib import Path

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QPushButton, QWidget

from app.widgets.team_member_tray import TeamMemberTray, _MemberMenu

pytestmark = pytest.mark.ui


@pytest.fixture
def drawer_plugins(ui_app, qtbot):
    from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

    registry = UIPluginRegistry.get_instance()
    plugins = Path(__file__).resolve().parents[2] / "plugins"
    qtbot.waitUntil(lambda: not ui_app["chat_window"]._initialization_in_progress, timeout=25000)
    added = []
    for name in ("system-team", "team-board"):
        if name not in registry.list_loaded_plugins():
            assert registry.load_plugin(name, plugins / name)
            added.append(name)
    ui_app["tm"]._update_shared_launcher()
    yield registry
    for name in reversed(added):
        registry.unload_plugin(name)
    ui_app["tm"]._update_shared_launcher()


def test_switch_same_role_and_remove_active_member(ui_app, qtbot, monkeypatch, drawer_plugins):
    tm = ui_app["tm"]
    origin = ui_app["chat_window"]
    panel = tm._tab_panel
    original_mode = panel.current_mode()
    original_size = tm.size()
    qtbot.waitUntil(lambda: not origin._initialization_in_progress, timeout=25000)
    created = []

    def add(role, run="team-a"):
        w = origin._create_fresh_window(team_agent=role, team_name="同一个模板", team_run_id=run)
        assert w is not None
        created.append(w)
        return w

    try:
        tm.resize(1250, 850)
        panel.set_mode("list", persist=False)
        first, leader, second, other = add("build"), add("leader"), add("build"), add("leader", "team-b")
        qtbot.waitUntil(lambda: all(not w._initialization_in_progress for w in created), timeout=30000)
        panel.set_active_index(tm._windows.index(origin))
        assert origin._composer_tray._members is None
        panel._activate_team("team-a")
        qtbot.waitUntil(lambda: tm._team_tray is not None and tm._team_tray.strip.isVisible(), timeout=15000)
        tray = tm._team_tray
        assert len(tm.findChildren(TeamMemberTray)) == 1
        assert tray.members[0].role == "leader" and len(tray.members) == 3
        assert tray.members[1].name != tray.members[2].name
        assert not any(isinstance(panel._items[tm._windows.index(w)], QWidget) for w in created)
        assert panel._team_groups["team-a"]._team_badge.text() == "3"
        assert panel._team_groups["team-b"]._team_badge.text() == "1"

        # 实际切换两个相同身份的成员，验证草稿、会话、模型和工具有效状态。
        for i, member in enumerate((first, second)):
            tray.selected.emit(member._window_id)
            assert tm.get_current_window() is member
            assert tray.parentWidget() is member._composer_tray
            assert tray.strip.parentWidget() is member._composer_tray
            member.input_area.setPlainText(f"草稿 {i}")
            session = member.session_manager.get_current_session()
            assert session is not None
            session.messages.append({"role": "user", "content": f"消息 {i}"})
            monkeypatch.setattr(member.cfg, "set", lambda *args, **kwargs: None)
            monkeypatch.setattr(member, "_load_model_configs", lambda: None)
            member._on_model_selected_from_popup("local", f"model-{i}")
            permissions = member._tool_permission_controller
            permissions.apply_agent("build")
            permissions.set_user_toggle("read", bool(i))
        assert first.backend is not second.backend
        assert first._tool_permission_controller is not second._tool_permission_controller
        for i, member in enumerate((first, second)):
            tray.selected.emit(member._window_id)
            current = tm.get_current_window()
            assert current.input_area.toPlainText() == f"草稿 {i}"
            assert current.session_manager.get_current_session().messages[-1]["content"] == f"消息 {i}"
            assert current._current_model_name == f"model-{i}"
            assert current._tool_permission_controller.get_toggles()["read"] == bool(i)
        tray.selected.emit(other._window_id)
        assert tm.get_current_window() is second

        # 空间不足时，菜单可搜索。状态变化不能重置用户选中的重名行。
        tray.fold.click()
        first._set_ai_state("question")
        assert tray.alert.isVisible()
        tray.alert.click()
        assert tm.get_current_window() is first
        tray.handle.click()
        menu = next(m for m in tray.findChildren(_MemberMenu) if m.isVisible())
        menu.search.setText("build")
        QTest.keyClick(menu.search, Qt.Key.Key_Down)
        picked = menu.projects.currentRow()
        assert picked == 2
        leader._set_ai_state("thinking")
        assert tray.members[0].status == "思考中"
        leader._set_ai_state("streaming")
        assert tray.members[0].status == "执行中"
        assert menu.search.text() == "build" and menu.projects.currentRow() == picked
        QTest.keyClick(menu.search, Qt.Key.Key_Return)
        assert tm.get_current_window() is second
        assert tray.collapsed
        panel._activate_team("team-b")
        assert tray.team_id == "team-b" and not tray.collapsed
        panel._activate_team("team-a")
        assert tm.get_current_window() is second and tray.collapsed

        # 工作区树同样只呈现一个入口，关闭当前成员后优先回到队长。
        monkeypatch.setattr(panel, "_warn_tree_mode_in_dev", lambda: None)
        panel.set_mode("tree", persist=False)
        specs = panel._collect_tree_specs()
        assert sum(spec.key == "team:team-a" for spec in specs) == 1
        assert sum(spec.key == "team:team-b" for spec in specs) == 1
        assert all(spec.widget is not panel._items[tm._windows.index(first)] for spec in specs)
        panel.set_mode("list", persist=False)
        tray.fold.click()
        tm.remove_window(second)
        assert tm.get_current_window() is leader
        assert tray.parentWidget() is leader._composer_tray and len(tray.members) == 2
        assert len(tm.findChildren(TeamMemberTray)) == 1
        assert QApplication.instance()._drifox_pressure_timer.isActive()
    finally:
        panel.set_active_index(tm._windows.index(origin))
        for w in reversed(created):
            if w in tm._windows:
                tm.remove_window(w)
        tm.resize(original_size)
        panel.set_mode(original_mode, persist=False)
    qtbot.waitUntil(lambda: not tm.findChildren(TeamMemberTray))


def test_first_use_completion_and_model_panels(ui_app, qtbot, monkeypatch, tmp_path):
    origin = ui_app["chat_window"]
    tm = ui_app["tm"]
    qtbot.waitUntil(lambda: not origin._initialization_in_progress, timeout=25000)
    w = origin._create_fresh_window()
    assert w is not None
    try:
        qtbot.waitUntil(lambda: not w._initialization_in_progress, timeout=25000)
        assert w._model_config_popup is None and w._model_selector_card_content is None
        assert w._share_card_content is None
        assert not hasattr(w, "_command_card") and not hasattr(w, "_file_mention_card")
        monkeypatch.setattr(w, "_get_current_workdir", lambda: str(tmp_path))
        w.input_area.insertPlainText("@")
        qtbot.waitUntil(lambda: hasattr(w, "_file_mention_card") and w._file_mention_card.is_card_visible)
        assert not hasattr(w, "_command_card")
        mention = w._file_mention_card
        w.input_area.clear()
        w.input_area.insertPlainText("/")
        qtbot.waitUntil(lambda: hasattr(w, "_command_card"))
        command = w._command_card
        w.input_area.clear()
        w.input_area.insertPlainText("@")
        assert w._file_mention_card is mention
        w.input_area.clear()
        w._install_lazy_cards()
        assert w._command_card is command and w._file_mention_card is mention
        w._ensure_model_selector_card_content()
        assert w._model_selector_card_content is not None and w._model_config_popup is None
        w._ensure_model_config_popup()
        assert w._model_config_popup is not None
        w._ensure_share_card()
        content = w._share_card_content
        w._ensure_share_card()
        assert content is not None and content is w._share_card_content
    finally:
        tm.remove_window(w)


@pytest.fixture
def team_manager(ui_app, tmp_path, monkeypatch):
    from app.core.team.team_manager import TeamManager

    # 主窗口已分配过 ID，隔离团队数据时沿用同一个编号器，避免覆盖发起会话的卡片。
    allocate = TeamManager.get_instance().generate_window_id
    monkeypatch.setattr(TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
    manager = TeamManager()
    monkeypatch.setattr(manager, "generate_window_id", allocate)
    monkeypatch.setattr(TeamManager, "_instance", manager)
    return manager


def test_origin_runs_and_board(ui_app, qtbot, drawer_plugins, team_manager):
    from PyQt5 import sip

    host, source = ui_app["tm"], ui_app["chat_window"]
    sid = source.session_manager.get_current_session().session_id
    manager = team_manager
    windows = []
    try:
        for rid in ("first", "second"):
            manager.link_origin(rid, sid, "同名团队")
            w = source._create_fresh_window(team_agent="leader", team_name="同名团队", team_run_id=rid)
            windows.append(w)
            manager.join_team(w._window_id, "leader", run_id=rid, team_label="同名团队")
        qtbot.waitUntil(lambda: all(not w._initialization_in_progress for w in windows), timeout=25000)
        host._tab_panel.set_active_index(host._windows.index(source))
        tray = host._team_tray
        tray.toggle.click()
        qtbot.waitUntil(tray.strip.isVisible)
        assert tray.list.count() == 2
        tray.list.setCurrentRow(1)
        assert tray.selected_run() == "second"
        windows[1]._set_ai_state("question")
        assert tray.selected_run() == "second"
        assert tray.list.currentRow() == 0
        windows[1]._set_ai_state("idle")
        windows[0]._set_ai_state("question")
        assert tray.selected_run() == "second"
        assert tray.list.currentRow() == 1
        qtbot.waitUntil(lambda: tray.list.visualItemRect(tray.list.currentItem()).contains(tray.actions.geometry()))
        assert not tray.controller.dispatch(sid, "second", windows[0]._window_id, "不能串队")
        assert not tray.controller.dispatch("stale", "second", windows[1]._window_id, "不能串会话")
        assert "我的团队 2" in tray.toggle.text()
        tab = "wp-tab:team-board"
        assert tab not in host.titleBar._tabs
        assert "team_drawer" not in drawer_plugins.get_workspace_page("team-board").metadata
        assert not any(b.text() == "看板" for b in source._composer_tray.findChildren(QPushButton))
        tray.enter.click()
        assert host.get_current_window() is windows[1]
        assert not any(b.text() == "看板" for b in windows[1]._composer_tray.findChildren(QPushButton))
        qtbot.waitUntil(lambda: tab in host.titleBar._tabs)
        qtbot.mouseClick(host.titleBar._tabs[tab], Qt.MouseButton.LeftButton)
        board = host._content_area.currentWidget()
        assert board._run_id == "second"
        qtbot.waitUntil(board.return_button.isVisible)
        board.return_button.click()
        assert host.get_current_window() is source
        assert not board._timer.isActive()
        tray.enter.click()
        assert host.get_current_window() is windows[1]
        assert host._content_area.currentWidget() is windows[1]
        host._team_tray.back.click()
        assert host.get_current_window() is source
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
        host.remove_window(windows[1])
        qtbot.waitUntil(lambda: sip.isdeleted(board))
    finally:
        host._tab_panel.set_active_index(host._windows.index(source))
        for w in reversed(windows):
            if w in host._windows:
                host.remove_window(w)


def test_new_task_leaves_other_team_session_untouched(ui_app, qtbot, drawer_plugins, team_manager):
    host, source = ui_app["tm"], ui_app["chat_window"]
    manager = team_manager
    windows = []
    try:
        for run in ("run-a", "run-b", "run-a"):
            w = source._create_fresh_window(
                team_agent="leader" if len(windows) < 2 else "build", team_name="同名团队", team_run_id=run
            )
            windows.append(w)
            manager.join_team(w._window_id, w._team_agent_name, run_id=run, team_label="同名团队")
        qtbot.waitUntil(lambda: all(not w._initialization_in_progress for w in windows), timeout=25000)
        other = windows[1]
        before = other.session_manager.get_current_session()
        other.input_area.setPlainText("保留 B 团队的草稿")
        host._on_team_new_task_requested("run-a")
        host._on_team_new_task_requested("run-a")
        qtbot.waitUntil(lambda: windows[0]._team_run_id != "run-a", timeout=5000)
        assert windows[2]._team_run_id == windows[0]._team_run_id
        assert other._team_run_id == "run-b"
        assert other.session_manager.get_current_session() is before
        assert other.input_area.toPlainText() == "保留 B 团队的草稿"
    finally:
        host._tab_panel.set_active_index(host._windows.index(source))
        for w in reversed(windows):
            if w in host._windows:
                host.remove_window(w)


def test_history_member_entry_refreshes_team_titlebar_tab(ui_app, qtbot, drawer_plugins, team_manager):
    """从历史侧栏进入团队成员会话：顶栏「团队」入口必须跟随当前成员身份出现。

    历史侧栏点击成员行走 ``team.session.enter_member`` → ``_on_team_member_selected``
    → ``_load_session_from_record``（不经过 ``_bind_session``/activeTabChanged）；
    若顶栏只在 activeTabChanged 同步，就会停在上一普通会话的无团队入口状态。
    """
    from tests.ui.test_unified_session_flow import _seed_session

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
                source.session_manager.sessions = [
                    s for s in source.session_manager.sessions if getattr(s, "session_id", "") != sid
                ]
            except Exception:
                pass
