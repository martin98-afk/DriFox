# -*- coding: utf-8 -*-
"""团队框"新建任务" + "快速新建成员"按钮测试（F14 返工版）

覆盖范围：
① TabPanel 暴露 teamAddMemberRequested(str) / teamNewTaskRequested(str) 信号
② header 含 _team_add_btn / _team_new_task_btn 访问器；点击各自发射信号
③ 按钮默认隐藏；hover 联动（new_task/add/close 三按钮）；折叠态隐藏
④ TabManagerWindow._on_team_add_member_requested / _on_team_new_task_requested 委托
⑤ main_widget._spawn_team_member_window：run_id 复用（不 start_team_run）+ 同步 join + 允许重复角色
⑥ main_widget._spawn_team_members：批量计数 / 归零排列
⑦ main_widget._handle_team_add_member（快速新建成员）：可重复角色（不置灰不去重）、无批量补齐
⑧ main_widget._handle_team_new_task（新建任务）：全员 _create_new_session + 新 run_id + 窗口更新

设计说明：
- qapp 由 pytest-qt 提供（session 级 QApplication）
- 重依赖（backend/QWebEngine/TrayManager）一律用 __new__ 绕过 + MagicMock 隔离
- 菜单交互通过 patch PyQt5.QtWidgets.QMenu 模拟用户选择
"""

from unittest.mock import MagicMock, patch

import pytest
from plugins.qt_frontend import window_registry


# ══════════════════════════════════════════════════════════
# ① TabPanel 信号
# ══════════════════════════════════════════════════════════


def test_tabpanel_has_team_add_member_signal(qapp):
    """TabPanel 暴露 teamAddMemberRequested(str) 信号"""
    from PyQt5.QtCore import pyqtSignal

    from plugins.qt_frontend.widgets.tab_panel import TabPanel

    panel = TabPanel()
    try:
        assert hasattr(panel, "teamAddMemberRequested")
        sig = getattr(TabPanel, "teamAddMemberRequested", None)
        assert isinstance(sig, pyqtSignal)
    finally:
        panel.deleteLater()


def test_tabpanel_has_team_new_task_signal(qapp):
    """TabPanel 暴露 teamNewTaskRequested(str) 信号（F14 新增）"""
    from PyQt5.QtCore import pyqtSignal

    from plugins.qt_frontend.widgets.tab_panel import TabPanel

    panel = TabPanel()
    try:
        assert hasattr(panel, "teamNewTaskRequested")
        sig = getattr(TabPanel, "teamNewTaskRequested", None)
        assert isinstance(sig, pyqtSignal)
    finally:
        panel.deleteLater()


# ══════════════════════════════════════════════════════════
# ② header 按钮：访问器 + 信号发射
# ══════════════════════════════════════════════════════════


def test_team_group_header_buttons(qapp):
    """team 框 header：只留「新建任务」「解散」按钮（快速新建成员入口在右键菜单）"""
    from plugins.qt_frontend.widgets.tab_panel import TabPanel

    panel = TabPanel()
    try:
        grp = panel._get_or_create_team_group("team-X")
        assert hasattr(grp, "_team_new_task_btn")
        assert grp._team_new_task_btn.parent() is grp._team_btn_area
        assert grp._team_close_btn.parent() is grp._team_btn_area
        # 用户定案：快速新建成员的 hover 按钮去掉，入口保留在团队框右键菜单
        assert not hasattr(grp, "_team_add_btn")
    finally:
        panel.deleteLater()



def test_team_new_task_btn_emits_team_id(qapp):
    """点击新建任务按钮 → teamNewTaskRequested(team_id) 信号发射"""
    from plugins.qt_frontend.widgets.tab_panel import TabPanel

    panel = TabPanel()
    try:
        panel._get_or_create_team_group("team-A")
        captured = []
        panel.teamNewTaskRequested.connect(lambda tid: captured.append(tid))

        grp = panel._team_groups["team-A"]
        grp._team_new_task_btn.click()

        assert captured == ["team-A"]
    finally:
        panel.deleteLater()


def test_team_close_btn_has_tooltip(qapp):
    """关闭团队按钮必须有 tooltip（hover 提示"关闭团队"）"""
    from plugins.qt_frontend.widgets.tab_panel import TabPanel

    panel = TabPanel()
    try:
        grp = panel._get_or_create_team_group("team-A")
        tip = grp._team_close_btn.toolTip()
        assert tip, "close_btn tooltip 不能为空"
        assert tip == "关闭团队"
    finally:
        panel.deleteLater()


# ══════════════════════════════════════════════════════════
# ③ 按钮可见性：默认隐藏 / hover 联动 / 折叠态隐藏
# ══════════════════════════════════════════════════════════


def test_buttons_hidden_by_default(qapp):
    """new_task/close 按钮默认隐藏"""
    from plugins.qt_frontend.widgets.tab_panel import TabPanel

    panel = TabPanel()
    try:
        grp = panel._get_or_create_team_group("team-A")
        assert grp._team_new_task_btn.isVisibleTo(grp._team_header) is False
        assert grp._team_close_btn.isVisibleTo(grp._team_header) is False
    finally:
        panel.deleteLater()


def test_buttons_visible_on_header_hover(qapp):
    """鼠标进入 header → new_task/close 按钮显示；leave → 隐藏"""
    from plugins.qt_frontend.widgets.tab_panel import TabPanel

    panel = TabPanel()
    try:
        grp = panel._get_or_create_team_group("team-A")
        close_btn = grp._team_close_btn
        task_btn = grp._team_new_task_btn
        header = grp._team_header

        close_calls, task_calls = [], []
        close_btn.setVisible = lambda v: (close_calls.append(v), MagicMock())[1]
        task_btn.setVisible = lambda v: (task_calls.append(v), MagicMock())[1]

        header.enterEvent(None)
        assert close_calls[-1] is True
        assert task_calls[-1] is True

        header.leaveEvent(None)
        assert close_calls[-1] is False
        assert task_calls[-1] is False
    finally:
        panel.deleteLater()


def test_team_enter_sends_enter_to_button_under_cursor(qapp):
    """问题A：_enter 显示按钮后，若鼠标已在某按钮上方则补发 QEnterEvent"""
    from PyQt5.QtCore import QPoint
    from PyQt5.QtGui import QEnterEvent

    from plugins.qt_frontend.widgets.tab_panel import TabPanel

    panel = TabPanel()
    try:
        grp = panel._get_or_create_team_group("team-A")
        close_btn = grp._team_close_btn
        header = grp._team_header

        sent = []
        with (
            patch("PyQt5.QtWidgets.QApplication.widgetAt", return_value=close_btn),
            patch("PyQt5.QtGui.QCursor.pos", return_value=QPoint(100, 100)),
            patch(
                "PyQt5.QtWidgets.QApplication.sendEvent",
                side_effect=lambda w, e: sent.append((w, e)) or True,
            ),
        ):
            header.enterEvent(None)

        assert len(sent) == 1, "鼠标已在按钮上方时必须补发 Enter"
        w, ev = sent[0]
        assert w is close_btn
        assert isinstance(ev, QEnterEvent)
    finally:
        panel.deleteLater()


def test_team_enter_no_send_when_cursor_not_on_button(qapp):
    """问题A：鼠标不在任一按钮上 → 不补发 QEnterEvent"""
    from PyQt5.QtCore import QPoint

    from plugins.qt_frontend.widgets.tab_panel import TabPanel

    panel = TabPanel()
    try:
        grp = panel._get_or_create_team_group("team-A")
        header = grp._team_header

        with (
            patch("PyQt5.QtWidgets.QApplication.widgetAt", return_value=header),
            patch("PyQt5.QtGui.QCursor.pos", return_value=QPoint(5, 5)),
            patch("PyQt5.QtWidgets.QApplication.sendEvent") as m_send,
        ):
            header.enterEvent(None)

        m_send.assert_not_called()
    finally:
        panel.deleteLater()


def test_team_enter_no_send_in_compact_mode(qapp):
    """问题A：折叠态（紧凑模式）不显示按钮 → 不补发 QEnterEvent"""
    from PyQt5.QtCore import QPoint

    from plugins.qt_frontend.widgets.tab_panel import TabPanel

    panel = TabPanel()
    try:
        grp = panel._get_or_create_team_group("team-A")
        panel._apply_team_compact(grp, True)
        header = grp._team_header

        with (
            patch("PyQt5.QtWidgets.QApplication.widgetAt", return_value=grp._team_close_btn),
            patch("PyQt5.QtGui.QCursor.pos", return_value=QPoint(100, 100)),
            patch("PyQt5.QtWidgets.QApplication.sendEvent") as m_send,
        ):
            header.enterEvent(None)

        m_send.assert_not_called()
    finally:
        panel.deleteLater()


def test_team_replayed_enter_starts_tooltip_timer(qapp):
    """问题A（行为化）：真实补发 Enter 后 close_btn 的 tooltip filter 计时激活"""
    from PyQt5.QtCore import QPoint

    from plugins.qt_frontend.widgets import simple_hover_tooltip as sht
    from plugins.qt_frontend.widgets.tab_panel import TabPanel

    panel = TabPanel()
    try:
        grp = panel._get_or_create_team_group("team-A")
        close_btn = grp._team_close_btn
        header = grp._team_header

        # 不 mock sendEvent：真实发送，验证 filter 链路（Enter → timer.start）
        with (
            patch("PyQt5.QtWidgets.QApplication.widgetAt", return_value=close_btn),
            patch("PyQt5.QtGui.QCursor.pos", return_value=QPoint(100, 100)),
        ):
            header.enterEvent(None)

        f = sht._filters.get(id(close_btn))
        assert f is not None, "close_btn 应有 tooltip filter（setToolTip 自动安装）"
        assert f._timer.isActive(), "补发的 Enter 应启动 tooltip 计时"
    finally:
        panel.deleteLater()


def test_buttons_hidden_in_compact_mode(qapp):
    """折叠态（_apply_team_compact(True)）→ 按钮隐藏；展开恢复 hover 逻辑"""
    from plugins.qt_frontend.widgets.tab_panel import TabPanel

    panel = TabPanel()
    try:
        grp = panel._get_or_create_team_group("team-A")
        close_btn = grp._team_close_btn
        task_btn = grp._team_new_task_btn

        panel._apply_team_compact(grp, True)
        assert task_btn.isVisibleTo(grp._team_header) is False
        assert close_btn.isVisibleTo(grp._team_header) is False
        # 折叠态 enter 不应弹按钮（紧凑态守卫）
        grp._team_header.enterEvent(None)
        assert task_btn.isVisibleTo(grp._team_header) is False

        panel._apply_team_compact(grp, False)
        assert task_btn.isVisibleTo(grp._team_header) is False
        assert close_btn.isVisibleTo(grp._team_header) is False
        # 展开态 hover 可显示
        grp._team_header.enterEvent(None)
        assert task_btn.isVisibleTo(grp._team_header) is True
    finally:
        panel.deleteLater()


# ══════════════════════════════════════════════════════════
# ④ TabManagerWindow 委托
# ══════════════════════════════════════════════════════════


def _make_fake_window(window_id: str, team_run_id: str = "", team_name: str = "", team_agent: str = ""):
    """构造最小 fake window（与 test_team_group_header_close 一致）"""
    win = MagicMock()
    win._window_id = window_id
    win._team_run_id = team_run_id
    win._team_name = team_name
    win._team_agent_name = team_agent
    return win


def _build_tm_instance(windows):
    """构造跳过 __init__ 的 TabManagerWindow 实例（重依赖隔离）"""
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    tm_instance = TabManagerWindow.__new__(TabManagerWindow)
    tm_instance._windows = windows
    tm_instance._resolve_tab_team_id = lambda w: getattr(w, "_team_run_id", "")
    tm_instance._content_area = MagicMock()
    tm_instance._tab_panel = MagicMock()
    tm_instance.tabCountChanged = MagicMock()
    TabManagerWindow._instance = tm_instance
    return tm_instance


def test_on_team_add_member_delegates_to_ref_window(qapp):
    """匹配 team_id 的窗口 → 委托其 _handle_team_add_member"""
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    win = _make_fake_window("win01", team_run_id="run-A", team_name="group-A", team_agent="build")
    win._handle_team_add_member = MagicMock()
    tm_instance = _build_tm_instance([win])

    try:
        TabManagerWindow._on_team_add_member_requested(tm_instance, "run-A")
        win._handle_team_add_member.assert_called_once_with()
    finally:
        TabManagerWindow._instance = None


def test_on_team_new_task_delegates_to_ref_window(qapp):
    """匹配 team_id 的窗口 → 委托其 _handle_team_new_task（F14）"""
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    win = _make_fake_window("win01", team_run_id="run-A", team_name="group-A", team_agent="build")
    win._handle_team_new_task = MagicMock()
    tm_instance = _build_tm_instance([win])

    try:
        TabManagerWindow._on_team_new_task_requested(tm_instance, "run-A")
        win._handle_team_new_task.assert_called_once_with()
    finally:
        TabManagerWindow._instance = None


def test_on_team_add_member_unknown_team_no_op(qapp):
    """未知 team_id → 静默 no-op（不调任何 handler）"""
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    win = _make_fake_window("win01", team_run_id="run-A", team_name="group-A", team_agent="build")
    win._handle_team_add_member = MagicMock()
    tm_instance = _build_tm_instance([win])

    try:
        TabManagerWindow._on_team_add_member_requested(tm_instance, "run-UNKNOWN")
        assert not win._handle_team_add_member.called
    finally:
        TabManagerWindow._instance = None


def test_on_team_new_task_unknown_team_no_op(qapp):
    """未知 team_id → 静默 no-op（F14）"""
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    win = _make_fake_window("win01", team_run_id="run-A", team_name="group-A", team_agent="build")
    win._handle_team_new_task = MagicMock()
    tm_instance = _build_tm_instance([win])

    try:
        TabManagerWindow._on_team_new_task_requested(tm_instance, "run-UNKNOWN")
        assert not win._handle_team_new_task.called
    finally:
        TabManagerWindow._instance = None


def test_on_team_add_member_missing_handler_no_op(qapp):
    """窗口无 _handle_team_add_member 时静默跳过（不抛异常）"""
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    win = _make_fake_window("win01", team_run_id="run-A", team_name="group-A", team_agent="build")
    tm_instance = _build_tm_instance([win])

    try:
        # 无 handler 直接调用不应抛异常
        TabManagerWindow._on_team_add_member_requested(tm_instance, "run-A")
    finally:
        TabManagerWindow._instance = None


# ══════════════════════════════════════════════════════════
# ⑤ main_widget._create_team_member_session：会话化成员创建（身份 = session_id）
# ══════════════════════════════════════════════════════════

def _make_main_widget_instance():
    """构造跳过 __init__ 的 OpenAIChatToolWindow 实例（重依赖隔离）"""
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    inst = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    inst._TEMPLATE_JOIN_DELAY_MS = 300
    inst._pending_arrange_count = 0
    inst.window = MagicMock(return_value=None)
    return inst


class _FakeSession:
    """最小会话语义的对象（团队成员会话替身）"""

    def __init__(self, sid="sess-1"):
        self.session_id = sid
        self.metadata = {}
        self.messages = []
        self.name = ""
        self.topic_summary = ""
        self.originating_project = ""
        self.is_temp = False

    def set_messages(self, msgs, preserve_compaction=False):
        self.messages = list(msgs)


def _make_create_host(sess=None):
    """构造带 backend/history_manager 的窗口替身，用于 _create_team_member_session"""
    from unittest.mock import MagicMock

    inst = _make_main_widget_instance()
    sess = sess or _FakeSession("sess-1")
    backend = MagicMock()
    backend.create_detached_session.return_value = sess
    inst.backend = backend
    inst.history_manager = MagicMock()
    inst.__dict__["_current_project"] = "默认项目"
    fake_tm = MagicMock()
    fake_tm.get_team_run_id.return_value = "run-TOP"
    fake_tm.get_team_workdir.return_value = ""
    fake_tm.get_project_for_run_id.return_value = ""
    fake_tm.get_team_member_snapshot.return_value = []
    inst._get_team_manager = MagicMock(return_value=fake_tm)
    # 窗口只提交创建命令。执行真实的后端逻辑，验证入队、失败回收和持久化。
    from functools import partial

    from plugins.session_backend.core.conversation.team_member import create_team_member

    backend.create_team_member.side_effect = partial(create_team_member, backend, manager=fake_tm, history=inst.history_manager)
    return inst, sess, backend, fake_tm


def test_create_team_member_session_uses_session_identity(qapp):
    """核心：成员 = 会话（身份 = session_id）——metadata/落库/join_team 全按 session_id。"""
    inst, sess, backend, fake_tm = _make_create_host()
    out = inst._create_team_member_session("build", run_id="run-ABC", team_label="default-team")

    assert out is sess
    # 1) 会话团队身份（metadata）
    assert sess.metadata.get("agent") == "build"
    assert sess.metadata.get("team") == {"run_id": "run-ABC", "name": "default-team", "agent": "build"}
    # 2) 成员登记：成员 id = session_id（不建窗口）
    kwargs = fake_tm.join_team.call_args.kwargs
    assert kwargs.get("window_id") == "sess-1"
    assert kwargs.get("agent_name") == "build"
    assert kwargs.get("run_id") == "run-ABC"
    assert kwargs.get("team_label") == "default-team"
    # 3) 落库（历史可见/可切回）：team 列 + allow_empty
    save_kwargs = inst.history_manager.save_session.call_args.kwargs
    assert save_kwargs.get("session_id") == "sess-1"
    assert save_kwargs.get("team_run_id") == "run-ABC"
    assert save_kwargs.get("team_name") == "default-team"
    assert save_kwargs.get("agent_name") == "build"
    assert save_kwargs.get("allow_empty") is True
    # 4) SessionStart hook 触发（注入团队上下文/角色身份）
    backend.trigger_session_start_hook.assert_called_once_with(sess)
    # 5) 禁止 force 新 run_id
    assert not fake_tm.start_team_run.called


def test_create_team_member_session_reuses_top_run_id_when_empty(qapp):
    """run_id 为空时回退 get_team_run_id（复用团队现有 run_id，禁止 force 新 run）。"""
    inst, sess, backend, fake_tm = _make_create_host()
    inst._create_team_member_session("build")

    assert sess.metadata["team"]["run_id"] == "run-TOP"
    assert not fake_tm.start_team_run.called
    assert fake_tm.join_team.call_args.kwargs.get("run_id") == "run-TOP"


def test_create_team_member_session_leader(qapp):
    """is_leader=True → 登记 leader_window_id（成员身份 = session_id）。"""
    inst, sess, backend, fake_tm = _make_create_host()
    inst._create_team_member_session("leader", run_id="run-ABC", is_leader=True)
    fake_tm.set_leader_window_id.assert_called_once_with("sess-1")


def test_create_team_member_session_failure_returns_none(qapp):
    """backend 无会话创建能力/返回 None → 返回 None（不抛异常）。"""
    inst = _make_main_widget_instance()
    inst.backend = MagicMock()
    inst.backend.create_team_member.return_value = None
    inst._get_team_manager = MagicMock(return_value=MagicMock())
    assert inst._create_team_member_session("build") is None


def test_create_team_member_session_project_and_workdir(qapp):
    """团队级项目/工作目录写入会话归属（会话化替代窗口应用）。"""
    inst, sess, backend, fake_tm = _make_create_host()
    inst.__dict__["_current_project"] = "源项目"
    fake_tm.get_project_for_run_id.return_value = ""
    fake_tm.get_team_workdir.return_value = "/tmp/team-wd"

    inst._create_team_member_session("build", run_id="run-ABC")

    # 团队项目为空 → 继承源项目（写入 originating_project）
    assert sess.originating_project == "源项目"
    assert sess.metadata.get("workdir") == "/tmp/team-wd"
    assert inst.history_manager.save_session.call_args.kwargs.get("project") == "源项目"

    # 团队级项目已设置 → 沿用团队项目
    sess2 = _FakeSession("sess-2")
    backend.create_detached_session.return_value = sess2
    fake_tm.get_project_for_run_id.return_value = "团队项目"
    inst._create_team_member_session("plan", run_id="run-ABC")
    assert sess2.originating_project == "团队项目"


# ══════════════════════════════════════════════════════════
# ⑥ main_widget._spawn_team_members：批量创建成员会话
# ══════════════════════════════════════════════════════════

def test_spawn_team_members_counts_and_creates_sessions(qapp):
    """批量创建：逐角色建成员会话；计数 = 成功数；切到首个成员；重挂 watcher/同步活跃集合。"""
    from unittest.mock import MagicMock

    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    inst = _make_main_widget_instance()
    s1, s2 = _FakeSession("sess-1"), _FakeSession("sess-2")
    inst._create_team_member_session = MagicMock(side_effect=[s1, s2])
    inst._sync_active_windows_to_team_manager = MagicMock()
    inst._start_team_watcher = MagicMock()

    tm_instance = TabManagerWindow.__new__(TabManagerWindow)
    tm_instance._bind_session = MagicMock()
    TabManagerWindow._instance = tm_instance
    try:
        n = inst._spawn_team_members(["build", "plan"], run_id="run-1", team_label="t")
    finally:
        TabManagerWindow._instance = None

    assert n == 2
    assert inst._create_team_member_session.call_count == 2
    # 角色 / run_id / team_label 透传
    first_kwargs = inst._create_team_member_session.call_args_list[0].kwargs
    assert first_kwargs.get("run_id") == "run-1"
    assert first_kwargs.get("team_label") == "t"
    # 切到首个成员会话
    tm_instance._bind_session.assert_called_once_with("sess-1")
    inst._start_team_watcher.assert_not_called()
    inst._sync_active_windows_to_team_manager.assert_called_once()


def test_spawn_team_members_leader_agent_marking(qapp):
    """leader 角色（首个匹配）标记 is_leader=True；其余 False。"""
    from unittest.mock import MagicMock

    inst = _make_main_widget_instance()
    inst._create_team_member_session = MagicMock(side_effect=[_FakeSession("a"), _FakeSession("b")])
    inst._sync_active_windows_to_team_manager = MagicMock()
    inst._start_team_watcher = MagicMock()
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    TabManagerWindow._instance = None

    inst._spawn_team_members(["leader", "build"], run_id="run-1", team_label="t", keep_current_active=True)

    calls = inst._create_team_member_session.call_args_list
    assert calls[0].kwargs.get("is_leader") is True
    assert calls[1].kwargs.get("is_leader") is False


def test_spawn_team_members_keep_current_active_skips_bind(qapp):
    """keep_current_active=True（create 路径）→ 不把 UI 切到新成员会话。"""
    from unittest.mock import MagicMock

    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    inst = _make_main_widget_instance()
    inst._create_team_member_session = MagicMock(return_value=_FakeSession("sess-1"))
    inst._sync_active_windows_to_team_manager = MagicMock()
    inst._start_team_watcher = MagicMock()
    tm_instance = TabManagerWindow.__new__(TabManagerWindow)
    tm_instance._bind_session = MagicMock()
    TabManagerWindow._instance = tm_instance
    try:
        n = inst._spawn_team_members(["build"], run_id="run-1", keep_current_active=True)
    finally:
        TabManagerWindow._instance = None

    assert n == 1
    assert not tm_instance._bind_session.called, "create 路径不应抢当前会话焦点"


def test_spawn_team_members_allows_duplicate_role(qapp):
    """F14：允许重复角色——同角色建多个独立成员会话（身份按 session_id 隔离）。"""
    from unittest.mock import MagicMock

    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    TabManagerWindow._instance = None
    inst = _make_main_widget_instance()
    inst._create_team_member_session = MagicMock(side_effect=[_FakeSession("sess-1"), _FakeSession("sess-2")])
    inst._sync_active_windows_to_team_manager = MagicMock()
    inst._start_team_watcher = MagicMock()
    try:
        n = inst._spawn_team_members(["build", "build"], run_id="run-1", keep_current_active=True)
    finally:
        TabManagerWindow._instance = None

    assert n == 2
    assert inst._create_team_member_session.call_count == 2


def test_spawn_team_members_none_not_counted(qapp):
    """创建失败返回 None → 不计入计数。"""
    from unittest.mock import MagicMock

    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    TabManagerWindow._instance = None
    inst = _make_main_widget_instance()
    inst._create_team_member_session = MagicMock(return_value=None)
    inst._sync_active_windows_to_team_manager = MagicMock()
    inst._start_team_watcher = MagicMock()
    try:
        assert inst._spawn_team_members(["build"], run_id="run-1") == 0
    finally:
        TabManagerWindow._instance = None


# ══════════════════════════════════════════════════════════
# ⑦ main_widget._handle_team_add_member：快速新建成员（可重复角色）
# ══════════════════════════════════════════════════════════


def test_handle_team_add_member_no_template_no_member_warns(qapp, monkeypatch):
    """无模板且无成员 → InfoBar.warning 提示（F14：不再要求必须有模板）"""
    from plugins.qt_frontend.qt import InfoBar

    inst = _make_main_widget_instance()
    inst.__dict__["_team_run_id"] = "run-A"  # ref_win 团队归属（M1'）
    fake_tm = MagicMock()
    fake_tm.get_template_for_run_id.return_value = None
    fake_tm.get_members.return_value = []
    monkeypatch.setattr("plugins.session_backend.services.team_round.teams", lambda: fake_tm)
    inst._spawn_team_members = MagicMock()

    with patch.object(InfoBar, "warning") as m_warn:
        inst._handle_team_add_member()

    m_warn.assert_called_once()
    assert not inst._spawn_team_members.called


def test_handle_team_add_member_menu_lists_template_and_members(qapp, monkeypatch):
    """菜单列出模板角色 ∪ 当前成员角色（F14：不再有"角色已齐"拦截）"""
    from plugins.qt_frontend.qt import InfoBar

    inst = _make_main_widget_instance()
    inst.__dict__["_team_run_id"] = "run-A"
    inst.__dict__["_team_name"] = "团队A"
    fake_tm = MagicMock()
    fake_tm.get_template_for_run_id.return_value = {
        "name": "t",
        "agents": [{"agent_name": "build"}, {"agent_name": "plan"}],
    }
    # build/plan 都已加入 → 仍弹菜单（可重复选，F14 不再去重）
    fake_tm.get_members.return_value = [{"agent_name": "build"}, {"agent_name": "plan"}]
    monkeypatch.setattr("plugins.session_backend.services.team_round.teams", lambda: fake_tm)
    inst._spawn_team_members = MagicMock(return_value=1)

    fake_menu_cls, actions = _setup_add_member_menu_patch("build")
    with patch("PyQt5.QtWidgets.QMenu", fake_menu_cls), patch.object(InfoBar, "success"):
        inst._handle_team_add_member()

    # 已加入角色也可选（重复创建）：菜单含 build + plan，点击 build 创建
    # M1'：透传 ref_win 的 run_id / team_name，锁定目标团队（防漂移）
    inst._spawn_team_members.assert_called_once_with(["build"], run_id="run-A", team_label="团队A", team_name="团队A")
    assert "build" in actions and "plan" in actions


def test_handle_team_add_member_no_template_uses_member_roles(qapp, monkeypatch):
    """无模板（手动 join 团队）→ 菜单列出当前成员角色（F14 兜底）"""
    from plugins.qt_frontend.qt import InfoBar

    inst = _make_main_widget_instance()
    inst.__dict__["_team_run_id"] = "run-A"
    inst.__dict__["_team_name"] = "团队A"
    fake_tm = MagicMock()
    fake_tm.get_template_for_run_id.return_value = None
    fake_tm.get_members.return_value = [{"agent_name": "build"}, {"agent_name": "build"}]  # 重复成员
    monkeypatch.setattr("plugins.session_backend.services.team_round.teams", lambda: fake_tm)
    inst._spawn_team_members = MagicMock(return_value=1)

    fake_menu_cls, actions = _setup_add_member_menu_patch("build")
    with patch("PyQt5.QtWidgets.QMenu", fake_menu_cls), patch.object(InfoBar, "success"):
        inst._handle_team_add_member()

    inst._spawn_team_members.assert_called_once_with(["build"], run_id="run-A", team_label="团队A", team_name="团队A")
    assert "build" in actions


def _setup_add_member_menu_patch(choice):
    """构造 QMenu patch：addAction 动态创建 action，exec_ 返回指定项

    Args:
        choice: 角色名 / None（用户取消）

    Returns:
        (fake_menu_cls, actions_by_text)
    """
    fake_menu_cls = MagicMock()
    fake_menu = fake_menu_cls.return_value
    actions_by_text = {}

    def _make_action(text):
        action = MagicMock()
        action.text.return_value = text
        actions_by_text[text] = action
        return action

    fake_menu.addAction.side_effect = _make_action
    fake_menu.exec_ = MagicMock(side_effect=lambda pos: actions_by_text.get(choice))
    return fake_menu_cls, actions_by_text


def test_handle_team_add_member_single_create(qapp, monkeypatch):
    """单角色创建：菜单选择角色 → _spawn_team_members([该角色])"""
    from plugins.qt_frontend.qt import InfoBar

    inst = _make_main_widget_instance()
    inst.__dict__["_team_run_id"] = "run-A"
    inst.__dict__["_team_name"] = "团队A"
    fake_tm = MagicMock()
    fake_tm.get_template_for_run_id.return_value = {
        "name": "t",
        "agents": [{"agent_name": "build"}, {"agent_name": "plan"}],
    }
    fake_tm.get_members.return_value = [{"agent_name": "build"}]
    monkeypatch.setattr("plugins.session_backend.services.team_round.teams", lambda: fake_tm)
    inst._spawn_team_members = MagicMock(return_value=1)

    fake_menu_cls, actions = _setup_add_member_menu_patch("plan")
    with patch("PyQt5.QtWidgets.QMenu", fake_menu_cls), patch.object(InfoBar, "success") as m_success:
        inst._handle_team_add_member()

    inst._spawn_team_members.assert_called_once_with(["plan"], run_id="run-A", team_label="团队A", team_name="团队A")
    m_success.assert_called_once()


def test_handle_team_add_member_no_batch_fill_action(qapp, monkeypatch):
    """F14：菜单不再包含"批量补齐全部角色"入口（原补齐逻辑移除）"""
    from plugins.qt_frontend.qt import InfoBar

    inst = _make_main_widget_instance()
    inst.__dict__["_team_run_id"] = "run-A"
    inst.__dict__["_team_name"] = "团队A"
    fake_tm = MagicMock()
    fake_tm.get_template_for_run_id.return_value = {
        "name": "t",
        "agents": [{"agent_name": "build"}, {"agent_name": "plan"}, {"agent_name": "review"}],
    }
    fake_tm.get_members.return_value = [{"agent_name": "build"}]
    monkeypatch.setattr("plugins.session_backend.services.team_round.teams", lambda: fake_tm)
    inst._spawn_team_members = MagicMock(return_value=1)

    fake_menu_cls, actions = _setup_add_member_menu_patch("build")
    with patch("PyQt5.QtWidgets.QMenu", fake_menu_cls), patch.object(InfoBar, "success"):
        inst._handle_team_add_member()

    # 只 addAction 角色（3 个），无批量补齐项
    assert "批量补齐全部角色" not in actions, "F14 应移除批量补齐入口"


# ══════════════════════════════════════════════════════════
# ⑧ main_widget._handle_team_new_task：新建任务（全员新成员会话 + 新 run_id）
# ══════════════════════════════════════════════════════════

def _make_new_task_host(monkeypatch, members):
    """构造 _handle_team_new_task 宿主：当前会话是首个成员（会话化）"""
    from unittest.mock import MagicMock

    inst = _make_main_widget_instance()
    inst.__dict__["_current_session_id"] = members[0]["window_id"] if members else "sess-cur"
    inst.__dict__["_team_run_id"] = "old-run-1"
    fake_tm = MagicMock()
    fake_tm.is_team_member.return_value = bool(members)
    fake_tm.get_member_run_id.return_value = "old-run-1"
    fake_tm.get_members.return_value = list(members)
    fake_tm.get_template_for_run_id.return_value = {"name": "团队A"}
    fake_tm.advance_run.return_value = "new-run-123"
    monkeypatch.setattr("plugins.session_backend.services.team_round.teams", lambda: fake_tm)
    inst._sync_active_windows_to_team_manager = MagicMock()
    inst._start_team_watcher = MagicMock()
    return inst, fake_tm


def test_handle_team_new_task_rotates_run_id(qapp, monkeypatch):
    """新建任务（会话化）：advance_run → 旧成员会话离队 → 按原角色建全新成员会话。"""
    from plugins.qt_frontend.qt import InfoBar

    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    members = [
        {"window_id": "sess-old1", "agent_name": "leader", "model_profile": ""},
        {"window_id": "sess-old2", "agent_name": "build", "model_profile": ""},
    ]
    inst, fake_tm = _make_new_task_host(monkeypatch, members)
    s1, s2 = _FakeSession("sess-new1"), _FakeSession("sess-new2")
    inst._create_team_member_session = MagicMock(side_effect=[s1, s2])

    tm_instance = TabManagerWindow.__new__(TabManagerWindow)
    tm_instance._bind_session = MagicMock()
    TabManagerWindow._instance = tm_instance
    try:
        with patch.object(InfoBar, "success") as m_success:
            inst._handle_team_new_task()
    finally:
        TabManagerWindow._instance = None

    # 1) advance_run 生成新 run_id（旧成员 id 迁移后离队）
    fake_tm.advance_run.assert_called_once_with("old-run-1", ["sess-old1", "sess-old2"])
    # 2) 旧成员会话离队（旧会话历史保留）
    assert [c.args[0] for c in fake_tm.leave_team.call_args_list] == ["sess-old1", "sess-old2"]
    # 3) 按原角色建全新成员会话（新 run_id / 模板名）
    calls = inst._create_team_member_session.call_args_list
    assert [c.args[0] for c in calls] == ["leader", "build"]
    for c in calls:
        assert c.kwargs.get("run_id") == "new-run-123"
        assert c.kwargs.get("team_label") == "团队A"
    assert calls[0].kwargs.get("is_leader") is True
    # 4) 切到新 leader 会话 + 重挂 watcher/同步 + 提示
    tm_instance._bind_session.assert_called_once_with("sess-new1")
    inst._start_team_watcher.assert_not_called()
    inst._sync_active_windows_to_team_manager.assert_called_once()
    m_success.assert_called_once()


def test_handle_team_new_task_no_members_warns(qapp, monkeypatch):
    """无成员 → InfoBar.warning，不 advance_run。"""
    from plugins.qt_frontend.qt import InfoBar

    inst, fake_tm = _make_new_task_host(monkeypatch, [])
    with patch.object(InfoBar, "warning") as m_warn:
        inst._handle_team_new_task()

    m_warn.assert_called_once()
    assert not fake_tm.advance_run.called


def test_handle_team_new_task_advance_failure_warns(qapp, monkeypatch):
    """advance_run 失败（成员状态已变化）→ InfoBar.warning，不建新会话。"""
    from plugins.qt_frontend.qt import InfoBar

    inst, fake_tm = _make_new_task_host(monkeypatch, [{"window_id": "sess-old1", "agent_name": "leader"}])
    fake_tm.advance_run.return_value = ""
    inst._create_team_member_session = MagicMock()
    with patch.object(InfoBar, "warning") as m_warn:
        inst._handle_team_new_task()

    m_warn.assert_called_once()
    assert not inst._create_team_member_session.called


# ══════════════════════════════════════════════════════════
# ⑨ D2 标记前置 + E1/E2 幽灵窗口回收（子任务 #9）
# ══════════════════════════════════════════════════════════


def test_member_creation_failure_does_not_register_ghost(qapp):
    inst, _, backend, team = _make_create_host()
    backend.create_detached_session.return_value = None
    assert inst._create_team_member_session("build", run_id="run-a") is None
    team.join_team.assert_not_called()
    inst.history_manager.save_session.assert_not_called()


def test_member_join_failure_releases_detached_session(qapp):
    inst, session, backend, team = _make_create_host()
    team.join_team.side_effect = RuntimeError("join failed")
    assert inst._create_team_member_session("build", run_id="run-a") is None
    backend.forget_session.assert_called_once_with(session.session_id)
    inst.history_manager.save_session.assert_not_called()


def _make_builder_with_model(inst):
    """给 __new__ 实例补模型选择上下文（构建者标签页）"""
    inst._current_provider_name = "prov-1"
    inst._current_model_name = "gpt-4o"
    inst._user_manually_selected_model = True
    inst._valid_configs = {
        "prov-1": {"provider_name": "Provider A", "模型名称": "gpt-4o"},
        "prov-2": {"provider_name": "Provider B", "模型名称": "claude-3.5"},
    }
    inst._display_to_config_id = {"Provider A": "prov-1", "Provider B": "prov-2"}


def test_spawn_team_member_window_inherits_builder_model(qapp):
    """会话化：成员会话模型按 metadata["model"] 优先、缺失回退窗口当前模型（继承构建者）。"""
    from unittest.mock import MagicMock

    inst, sess, backend, fake_tm = _make_create_host()
    _make_builder_with_model(inst)
    backend.session_by_id.return_value = sess
    inst.session_manager = None
    inst._resolve_model_config_for = MagicMock(side_effect=lambda cid, model: {"模型名称": model, "config_id": cid})
    inst._model_belongs_to_provider = MagicMock(return_value=True)
    inst._resolve_history_model_target = MagicMock(return_value=None)
    inst._get_current_model_config = MagicMock(return_value={"模型名称": "gpt-4o", "config_id": "prov-1"})

    # 无会话级 model → 回退窗口当前模型（继承构建者）
    assert inst._get_session_model_config("sess-1").get("模型名称") == "gpt-4o"

    # 会话 metadata["model"] 显式设置 → 优先
    sess.metadata["model"] = {"config_id": "prov-2", "model_name": "claude-3.5", "provider_name": "Provider B"}
    cfg = inst._get_session_model_config("sess-1")
    assert (cfg or {}).get("模型名称") == "claude-3.5", f"会话级模型应优先，实际 {cfg!r}"

def test_apply_model_selection_restores_member_model(qapp):
    """辅助方法：按 provider_name（display_name）还原成员最后使用的模型"""
    inst = _make_main_widget_instance()
    _make_builder_with_model(inst)
    fake_win = MagicMock()
    fake_win._is_destroyed = False

    inst._apply_model_selection_to_window(fake_win, model_name="claude-3.5", provider_name="Provider B")

    assert fake_win._current_provider_name == "prov-2"
    assert fake_win._current_model_name == "claude-3.5"
    assert fake_win._user_manually_selected_model is True
    fake_win._update_model_selector_btn.assert_called_once()


def test_apply_model_selection_falls_back_to_model_name_match(qapp):
    """provider 无法匹配 → 遍历 _valid_configs 按模型名唯一匹配"""
    inst = _make_main_widget_instance()
    _make_builder_with_model(inst)
    fake_win = MagicMock()
    fake_win._is_destroyed = False

    inst._apply_model_selection_to_window(fake_win, model_name="claude-3.5", provider_name="Unknown-Provider")

    assert fake_win._current_provider_name == "prov-2"
    assert fake_win._current_model_name == "claude-3.5"


def test_apply_model_selection_no_match_falls_back_to_builder(qapp):
    """消息模型无法匹配任何配置 → 回退继承构建者标签页当前模型"""
    inst = _make_main_widget_instance()
    _make_builder_with_model(inst)
    fake_win = MagicMock()
    fake_win._is_destroyed = False

    inst._apply_model_selection_to_window(fake_win, model_name="nonexistent-model", provider_name="Nonexistent")

    assert fake_win._current_provider_name == "prov-1"
    assert fake_win._current_model_name == "gpt-4o"


def test_apply_model_selection_uses_config_id_first(qapp):
    """config_id 直查优先：模型名在多个配置重复 + display 映射未构建（团队恢复实况）

    实测本机配置里 glm-5.3-flash / deepseek-v4.1-flash 各命中两份配置，
    按模型名兜底必然"多匹配不明确"而放弃 → 全团队回退构建者模型。
    """
    inst = _make_main_widget_instance()
    _make_builder_with_model(inst)
    # 追加一份与 prov-2 同模型名的配置（模拟 CodeBuddy 两个配置同名模型）
    inst._valid_configs["prov-3"] = {"provider_name": "Provider C", "模型名称": "claude-3.5"}
    inst._display_to_config_id = {}  # 未打开过模型选择卡片 → 映射为空
    fake_win = MagicMock()
    fake_win._is_destroyed = False

    inst._apply_model_selection_to_window(
        fake_win, model_name="claude-3.5", provider_name="Provider B", config_id="prov-2"
    )

    assert fake_win._current_provider_name == "prov-2"
    assert fake_win._current_model_name == "claude-3.5"
    assert fake_win._user_manually_selected_model is True


def test_apply_model_selection_matches_provider_field_without_map(qapp):
    """display 映射为空且无 config_id → 按 _valid_configs 的 provider_name 字段命中"""
    inst = _make_main_widget_instance()
    _make_builder_with_model(inst)
    inst._display_to_config_id = {}
    fake_win = MagicMock()
    fake_win._is_destroyed = False

    inst._apply_model_selection_to_window(fake_win, model_name="claude-3.5", provider_name="Provider B")

    assert fake_win._current_provider_name == "prov-2"
    assert fake_win._current_model_name == "claude-3.5"


# ══════════════════════════════════════════════════════════
# ⑩ 团队成员独立模型选择 / 离队清理
# ══════════════════════════════════════════════════════════


def test_create_team_member_session_stores_independent_model(qapp):
    """建成员时把独立模型选择写进 metadata["model"]（继承构建者当前模型）。"""
    inst, sess, backend, fake_tm = _make_create_host()
    _make_builder_with_model(inst)
    inst._create_team_member_session("build", run_id="run-ABC")
    assert sess.metadata.get("model") == {
        "config_id": "prov-1",
        "model_name": "gpt-4o",
        "provider_name": "Provider A",
    }


def test_create_team_member_session_model_profile_overrides_builder(qapp):
    """成员带 model_profile → 档案模型覆盖构建者模型并落 metadata["model"]。"""
    from unittest.mock import MagicMock

    inst, sess, backend, fake_tm = _make_create_host()
    _make_builder_with_model(inst)
    inst._team_model_for_profile = MagicMock(return_value="Provider B:claude-3.5")
    inst._create_team_member_session("review", run_id="run-ABC", model_profile="high")
    model = sess.metadata.get("model") or {}
    assert model.get("config_id") == "prov-2"
    assert model.get("model_name") == "claude-3.5"
    assert sess.metadata.get("team_model_profile") == "high"


def test_follow_session_meta_model_restores_each_member_model(qapp):
    """切换成员按各自 metadata["model"] 恢复窗口模型（互不覆盖）。"""
    from unittest.mock import MagicMock

    from plugins.session_backend.core.conversation.chat_session import ChatSession

    inst = _make_main_widget_instance()
    _make_builder_with_model(inst)
    inst._update_model_selector_btn = MagicMock()
    inst._refresh_context_usage_indicator = MagicMock()

    a = ChatSession()
    a.metadata["model"] = {"config_id": "prov-1", "model_name": "gpt-4o", "provider_name": "Provider A"}
    b = ChatSession()
    b.metadata["model"] = {"config_id": "prov-2", "model_name": "claude-3.5", "provider_name": "Provider B"}

    inst._follow_session_meta_model(b)
    assert (inst._current_provider_name, inst._current_model_name) == ("prov-2", "claude-3.5")
    inst._follow_session_meta_model(a)
    assert (inst._current_provider_name, inst._current_model_name) == ("prov-1", "gpt-4o")


def test_clear_session_team_identity_persists_without_session_object(qapp):
    """后台未加载成员离队：无会话对象时也要把历史库 team 列/metadata.team 清掉。"""
    from unittest.mock import MagicMock

    inst = _make_main_widget_instance()
    inst.backend = MagicMock()
    inst.backend.get_current_session.return_value = None
    inst.session_manager = MagicMock()
    inst.session_manager.get_current_session.return_value = None
    hm = MagicMock()
    hm.get_session_by_session_id.return_value = {
        "session_id": "s1",
        "messages": [{"role": "user", "content": "x"}],
        "metadata": {"team": {"run_id": "r", "agent": "build"}, "agent": "build", "project": "p"},
    }
    inst.history_manager = hm

    inst._clear_session_team_identity("s1")

    hm.update_session_by_id.assert_called_once()
    args, kwargs = hm.update_session_by_id.call_args
    assert args[0] == "s1"
    assert kwargs.get("team_run_id") == "" and kwargs.get("agent_name") == ""
    assert "team" not in kwargs.get("metadata", {}) and "agent" not in kwargs.get("metadata", {})
    assert kwargs["metadata"].get("project") == "p"


def test_leaving_team_labels_only_an_untitled_member(qapp, monkeypatch):
    from unittest.mock import MagicMock

    from plugins.session_backend.core.conversation.chat_session import ChatSession

    inst = _make_main_widget_instance()
    inst._get_team_manager = MagicMock()
    monkeypatch.setattr("plugins.session_backend.services.team_history.teams", inst._get_team_manager)
    inst._get_team_manager.return_value.get_team_title_for_run_id.return_value = "订单核对"
    history = inst.history_manager = MagicMock()
    session = ChatSession()
    session.session_id = "member-abcd"
    session.metadata["team"] = {"run_id": "r", "agent": "build"}
    row = {"title": session.name, "metadata": dict(session.metadata)}
    history.peek_session_record.return_value = row
    inst._clear_session_team_identity(session.session_id, session=session)
    assert session.name == session.topic_summary == "build@abcd · 订单核对"
    assert "team" not in session.metadata
    history.rename_session.assert_called_once_with("member-abcd", session.name, manual=False)
    assert history.update_session_by_id.call_args.kwargs["team_members"] == ""
    history.rename_session.reset_mock()
    for change in ({"user_edited_title": True}, {"title": "手工命名"}):
        assert not inst._label_departing_member("member-abcd", record={**row, **change})
    history.rename_session.assert_not_called()
    assert inst._label_departing_member("member-ef00", record=row) == "build@ef00 · 订单核对"


def test_store_window_model_for_session_keeps_existing(qapp):
    """普通会话建立时记录窗口当前模型；已有选择不覆盖。"""
    from plugins.session_backend.core.conversation.chat_session import ChatSession

    inst = _make_main_widget_instance()
    _make_builder_with_model(inst)
    s = ChatSession()
    inst._store_window_model_for_session(s)
    assert s.metadata.get("model") == {
        "config_id": "prov-1",
        "model_name": "gpt-4o",
        "provider_name": "Provider A",
    }
    s.metadata["model"] = {"config_id": "prov-2", "model_name": "claude-3.5", "provider_name": "Provider B"}
    inst._store_window_model_for_session(s)
    assert s.metadata["model"]["config_id"] == "prov-2"
