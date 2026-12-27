# -*- coding: utf-8 -*-
"""团队框 header + 关闭按钮测试

覆盖：
① header 显示团队名（set_team_label）
② 二次点击确认关闭后发射 teamCloseRequested(team_id)
③ 关闭按钮 hover 显示/默认隐藏
④ 空名兜底（默认"团队"）
⑤ TabManagerWindow._on_team_close_requested 倒序遍历同 team 窗口 + 调 leave_team
⑥ 其他团队窗口不受影响（只关闭匹配 team_id 的窗口）

说明：本测试不创建真实 TabManagerWindow 单例（_setup_ui 涉及 TrayManager 等重依赖），
对 TabManagerWindow._on_team_close_requested 用 mock + patch 隔离测试。
"""

from unittest.mock import MagicMock, patch

import pytest


# ── ① header 团队名显示 ─────────────────────────────


def test_header_displays_team_name(qapp):
    """set_team_label 注入团队名后，header QLabel 文本应一致"""
    from plugins.qt_frontend.widgets.tab_panel import TabPanel

    panel = TabPanel()
    try:
        grp = panel._get_or_create_team_group("team-A")
        panel.set_team_label("team-A", "开发组")
        assert grp._team_name_label.text() == "开发组"

        # 改名应同步刷新
        panel.set_team_label("team-A", "测试组")
        assert grp._team_name_label.text() == "测试组"
    finally:
        panel.deleteLater()


def test_header_fallback_for_empty_name(qapp):
    """空名/纯空白名兜底为'团队'占位文本（与 _get_or_create_team_group 一致）"""
    from plugins.qt_frontend.widgets.tab_panel import TabPanel

    panel = TabPanel()
    try:
        grp = panel._get_or_create_team_group("team-A")
        panel.set_team_label("team-A", "")
        assert grp._team_name_label.text() == "团队"
        panel.set_team_label("team-A", "   ")
        assert grp._team_name_label.text() == "团队"
        panel.set_team_label("team-A", None)  # type: ignore[arg-type]
        assert grp._team_name_label.text() == "团队"
    finally:
        panel.deleteLater()


def test_header_name_noop_for_unknown_team(qapp):
    """未知 team_id 调用 set_team_label 应静默 no-op（不抛异常、不创建容器）"""
    from plugins.qt_frontend.widgets.tab_panel import TabPanel

    panel = TabPanel()
    try:
        panel.set_team_label("not-exists", "幽灵组")
        assert "not-exists" not in panel._team_groups
    finally:
        panel.deleteLater()


# ── ② 关闭按钮信号 ─────────────────────────────


def test_team_close_button_emits_team_id(qapp):
    """二次点击确认关闭后发射 teamCloseRequested(team_id)

    注：FluentWidget 的 clicked 信号带 bool 参数（checked state），需在 lambda 中
    用 *args 忽略，否则 emit 会收到 bool 类型不匹配 str 类型而抛 TypeError。
    """
    from plugins.qt_frontend.widgets.tab_panel import TabPanel

    panel = TabPanel()
    try:
        panel._get_or_create_team_group("team-A")
        captured = []
        panel.teamCloseRequested.connect(lambda tid: captured.append(tid))

        # 关闭按钮被 hover 显示后才点击（默认 hidden，但 .click() 不依赖可见性）
        grp = panel._team_groups["team-A"]
        grp._team_close_btn.click()
        assert captured == []
        grp._team_close_btn.click()
        assert captured == ["team-A"]
    finally:
        panel.deleteLater()


def test_close_button_hidden_by_default(qapp):
    """关闭按钮默认隐藏（与 TabItem 同款行为）"""
    from plugins.qt_frontend.widgets.tab_panel import TabPanel

    panel = TabPanel()
    try:
        grp = panel._get_or_create_team_group("team-A")
        # 父 widget 未显示时 isVisible() 返回 False；
        # 用 isVisibleTo(parent) 检查 widget 自身期望可见性
        assert grp._team_close_btn.isVisibleTo(grp._team_header) is False
    finally:
        panel.deleteLater()


def test_close_button_visible_on_header_hover(qapp):
    """鼠标进入 header 区域 → 关闭按钮 setVisible(True)；leave → setVisible(False)

    注：PyQt5 中 isVisible() 受祖先链可见性影响，测试用 mock 跟踪 setVisible 调用。
    """
    from plugins.qt_frontend.widgets.tab_panel import TabPanel

    panel = TabPanel()
    try:
        grp = panel._get_or_create_team_group("team-A")
        btn = grp._team_close_btn
        header = grp._team_header

        # 跟踪 setVisible 调用
        setVisible_calls = []
        original_setVisible = btn.setVisible
        btn.setVisible = lambda v: (setVisible_calls.append(v), original_setVisible(v))[1]

        # 模拟 enterEvent / leaveEvent
        header.enterEvent(None)
        assert True in setVisible_calls, "enterEvent 应触发 setVisible(True)"
        header.leaveEvent(None)
        # True 出现后再调用 False
        assert setVisible_calls[-1] is False, "leaveEvent 应触发 setVisible(False)"
    finally:
        panel.deleteLater()


# ── ③ 团队框嵌套结构 ─────────────────────────────


def test_team_group_has_only_header(qapp):
    """团队在侧栏只有一个入口，不挂载隐藏成员层。"""
    from plugins.qt_frontend.widgets.tab_panel import TabPanel

    panel = TabPanel()
    try:
        grp = panel._get_or_create_team_group("team-X")
        # header 子控件齐全
        assert hasattr(grp, "_team_header")
        assert hasattr(grp, "_team_name_label")
        assert hasattr(grp, "_team_close_btn")
        assert grp.layout().count() == 1
        assert grp.layout().itemAt(0).widget() is grp._team_header
    finally:
        panel.deleteLater()


def test_team_group_close_btn_no_mouse_propagation(qapp):
    """关闭按钮设了 WA_NoMousePropagation，事件不向下层 TabItem 冒泡"""
    from PyQt5.QtCore import Qt

    from plugins.qt_frontend.widgets.tab_panel import TabPanel

    panel = TabPanel()
    try:
        grp = panel._get_or_create_team_group("team-X")
        btn = grp._team_close_btn
        assert bool(btn.testAttribute(Qt.WA_NoMousePropagation)) is True
    finally:
        panel.deleteLater()


# ── ④ TabManagerWindow._on_team_close_requested 行为 ─────────────────


def _make_fake_window(window_id: str, team_run_id: str = "", team_name: str = "", team_agent: str = ""):
    """构造一个最小 fake window：含 _window_id/_team_* + 可监控的 _handle_team_leave + close

    不带 spec 参数：MagicMock(spec=[]) 严格 spec 会禁止动态属性，导致测试代码
    写 win._handle_team_leave.called 时报 AttributeError。
    """
    win = MagicMock()
    win._window_id = window_id
    win._team_run_id = team_run_id
    win._team_name = team_name
    win._team_agent_name = team_agent
    return win


def _build_tm_instance(windows):
    """构造一个跳过 __init__ 的 TabManagerWindow 实例，便于独立测试

    __init__ 重依赖 TrayManager/TrayManager 等；用 __new__ 绕过 + 手动设属性。
    tabCountChanged 用 MagicMock 替换（避免 pyqtSignal emit 检查 super().__init__）。
    """
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    tm_instance = TabManagerWindow.__new__(TabManagerWindow)
    tm_instance._windows = windows
    tm_instance._resolve_tab_team_id = lambda w: getattr(w, "_team_run_id", "")
    tm_instance._content_area = MagicMock()
    tm_instance._tab_panel = MagicMock()
    tm_instance.tabCountChanged = MagicMock()  # mock 信号 emit 不抛
    TabManagerWindow._instance = tm_instance
    return tm_instance


def test_on_team_close_collects_matching_windows_in_reverse(qapp):
    """_on_team_close_requested（会话化）：当前绑定成员走完整离开路径，后台成员解绑。"""
    from plugins.tool_runtime.team import team_manager as tm_mod
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    fake_tm = MagicMock()
    fake_tm.get_members.return_value = [
        {"window_id": "sess-a1", "agent_name": "build"},
        {"window_id": "sess-a2", "agent_name": "plan"},
    ]
    cur_win = MagicMock()
    cur_win._handle_team_leave = MagicMock()
    cur_win._leave_team_member_session = MagicMock()
    cur_win._sync_active_windows_to_team_manager = MagicMock()

    tm_instance = _build_tm_instance([])
    tm_instance._current_view_session_id = lambda: "sess-a1"
    tm_instance.get_current_window = lambda: cur_win
    tm_instance._sync_team_tray = MagicMock()

    try:
        with patch.object(tm_mod.TeamManager, "get_instance", classmethod(lambda cls: fake_tm)):
            TabManagerWindow._on_team_close_requested(tm_instance, "run-A")

        # 当前绑定会话走完整离开路径（静默 + 批量）
        cur_win._handle_team_leave.assert_called_once_with(silent=True, batch_disband=True)
        # 其余成员会话逐个解绑（不改当前 UI）
        cur_win._leave_team_member_session.assert_called_once_with("sess-a2", save_now=False)
        fake_tm.flush_pending_saves.assert_called_once()
        cur_win._sync_active_windows_to_team_manager.assert_called_once()
        tm_instance._sync_team_tray.assert_called_once()
    finally:
        TabManagerWindow._instance = None

def test_on_team_close_no_op_for_unknown_team(qapp):
    """未知 team_id（成员表无成员）调用应静默 no-op。"""
    from plugins.tool_runtime.team import team_manager as tm_mod
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    fake_tm = MagicMock()
    fake_tm.get_members.return_value = []
    cur_win = MagicMock()
    cur_win._handle_team_leave = MagicMock()
    cur_win._leave_team_member_session = MagicMock()

    tm_instance = _build_tm_instance([])
    tm_instance._current_view_session_id = lambda: "sess-a1"
    tm_instance.get_current_window = lambda: cur_win

    try:
        with patch.object(tm_mod.TeamManager, "get_instance", classmethod(lambda cls: fake_tm)):
            TabManagerWindow._on_team_close_requested(tm_instance, "run-UNKNOWN")

        assert not cur_win._handle_team_leave.called
        assert not cur_win._leave_team_member_session.called
    finally:
        TabManagerWindow._instance = None

def test_on_team_close_empty_team_id_no_op(qapp):
    """空 team_id 防御：直接 return，不查询成员表。"""
    from plugins.tool_runtime.team import team_manager as tm_mod
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    fake_tm = MagicMock()
    cur_win = MagicMock()
    tm_instance = _build_tm_instance([])
    tm_instance._current_view_session_id = lambda: "sess-a1"
    tm_instance.get_current_window = lambda: cur_win

    try:
        with patch.object(tm_mod.TeamManager, "get_instance", classmethod(lambda cls: fake_tm)):
            TabManagerWindow._on_team_close_requested(tm_instance, "")

        assert not fake_tm.get_members.called
        assert not cur_win._handle_team_leave.called
    finally:
        TabManagerWindow._instance = None

def test_on_team_close_falls_back_to_handle_team_leave_or_minimal(qapp):
    """窗口无离开方法时降级：仅调 tm.leave_team(成员 id, save_now=False)。"""
    from types import SimpleNamespace

    from plugins.tool_runtime.team import team_manager as tm_mod
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    fake_tm = MagicMock()
    fake_tm.get_members.return_value = [{"window_id": "sess-z", "agent_name": "qa"}]
    cur_win = SimpleNamespace()  # 无 _handle_team_leave / _leave_team_member_session

    tm_instance = _build_tm_instance([])
    tm_instance._current_view_session_id = lambda: "sess-z"
    tm_instance.get_current_window = lambda: cur_win
    tm_instance._sync_team_tray = MagicMock()

    try:
        with patch.object(tm_mod.TeamManager, "get_instance", classmethod(lambda cls: fake_tm)):
            TabManagerWindow._on_team_close_requested(tm_instance, "run-Z")

        fake_tm.leave_team.assert_called_once_with("sess-z", save_now=False)
        fake_tm.flush_pending_saves.assert_called_once()
    finally:
        TabManagerWindow._instance = None

def test_on_team_close_handles_index_drift_in_reverse(qapp):
    """解散全部成员会话：当前成员 + 其余后台成员逐一解绑，不重不漏。"""
    from plugins.tool_runtime.team import team_manager as tm_mod
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    fake_tm = MagicMock()
    fake_tm.get_members.return_value = [
        {"window_id": "sess-1", "agent_name": "a"},
        {"window_id": "sess-2", "agent_name": "a"},
        {"window_id": "sess-3", "agent_name": "b"},
    ]
    cur_win = MagicMock()
    cur_win._handle_team_leave = MagicMock()
    cur_win._leave_team_member_session = MagicMock()
    cur_win._sync_active_windows_to_team_manager = MagicMock()

    tm_instance = _build_tm_instance([])
    tm_instance._current_view_session_id = lambda: "sess-2"
    tm_instance.get_current_window = lambda: cur_win
    tm_instance._sync_team_tray = MagicMock()

    try:
        with patch.object(tm_mod.TeamManager, "get_instance", classmethod(lambda cls: fake_tm)):
            TabManagerWindow._on_team_close_requested(tm_instance, "run-A")

        # 当前绑定会话走完整离开；其余 2 个后台成员逐一解绑
        cur_win._handle_team_leave.assert_called_once_with(silent=True, batch_disband=True)
        left_ids = [c.args[0] for c in cur_win._leave_team_member_session.call_args_list]
        assert left_ids == ["sess-1", "sess-3"], f"应解绑其余 2 个成员会话，实际 {left_ids}"
    finally:
        TabManagerWindow._instance = None

def test_tabpanel_has_team_close_signal(qapp):
    """TabPanel 暴露 teamCloseRequested(str) 信号（验证 Signal 而非具体行为）"""
    from PyQt5.QtCore import pyqtSignal

    from plugins.qt_frontend.widgets.tab_panel import TabPanel

    panel = TabPanel()
    try:
        assert hasattr(panel, "teamCloseRequested")
        sig = getattr(TabPanel, "teamCloseRequested", None)
        assert isinstance(sig, pyqtSignal)
    finally:
        panel.deleteLater()
