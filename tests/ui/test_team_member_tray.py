"""完整主窗口内验证团队寻址、独立状态和输入托盘。"""

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QWidget

from app.widgets.team_member_tray import TeamMemberTray, _MemberMenu

pytestmark = pytest.mark.ui


def test_switch_same_role_and_remove_active_member(ui_app, qtbot, monkeypatch):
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
        assert tm._team_tray.isHidden()
        panel._activate_team("team-a")
        tray = tm._team_tray
        qtbot.waitUntil(lambda: tray.isVisible() and tray.strip.isVisible())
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
