# -*- coding: utf-8 -*-
"""团队会话化真窗回归：/team --load 加载模板生成成员会话（不再建窗口）。

验证（团队会话化）：
  - 模板 N 个角色 → N 个成员会话（session_id 作成员身份），全部登记 TeamManager；
  - 成员会话各自带 team 元数据 / DB 记录（历史可见、可切回）；
  - UI 切到首个成员（leader）会话，窗口投影标记/当前角色同步；
  - 团队抽屉（composer team tray）列出全部 N 个成员；
  - 点击成员切会话 → 绑定会话、角色、标记全跟随；
  - 工具 schema：成员会话暴露团队工具，普通会话不暴露；
  - 团队邮件：后台成员会话的 pending 邮件经 send_to_session 派发。

运行： ``python -m pytest tests/ui/test_team_session_flow.py -m ui -v``
"""

from __future__ import annotations

import pytest
from plugins.session_backend.services.clients import by_scope
from PyQt5.QtCore import QObject, pyqtSignal

from tests.main_window_source import method_module

pytestmark = pytest.mark.ui


class _FakeConfirmDialog(QObject):
    confirmed = pyqtSignal()

    def __init__(self, *args, **kwargs):
        super().__init__()
        self._confirmed = False

    def exec_(self):
        self.confirmed.emit()
        return 1


def _load_team_drawer_module():
    """加载 plugins/system-team/ui/drawer.py（非 Python 包，按文件加载）。"""
    import importlib.util
    import sys
    from pathlib import Path

    path = Path(__file__).resolve().parent.parent.parent / "plugins" / "system-team" / "ui" / "drawer.py"
    name = "_test_team_drawer_mod"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _wait_idle_init(mw, qtbot) -> None:
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)


def test_team_load_creates_member_sessions(ui_app, qtbot, tmp_path, monkeypatch):
    from plugins.tool_backend.team import team_manager as tm_mod
    from plugins.session_backend.core.conversation.service import ConversationService
    import plugins.qt_frontend.widgets.common_dialogs as dialogs_mod

    tm = ui_app["tm"]
    mw = ui_app["chat_window"]
    _wait_idle_init(mw, qtbot)

    monkeypatch.setattr(tm_mod.TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path / "teams"))
    monkeypatch.setattr(tm_mod.TeamManager, "_instance", None)
    tmgr = tm_mod.TeamManager.get_instance()
    monkeypatch.setattr(dialogs_mod, "ConfirmDialog", _FakeConfirmDialog)

    # UI 测试环境插件智能体可能未装载：补齐模板角色校验所需的最小 Agent 列表
    from types import SimpleNamespace

    _agents = [SimpleNamespace(name=n, mode="all") for n in ("leader", "plan", "build", "review")]

    def _fake_list_agents(*args, **kwargs):
        return list(_agents)

    monkeypatch.setattr(by_scope(mw._window_id).backend.agent_manager, "list_agents", _fake_list_agents)

    try:
        # 先造一个普通会话（确保模板加载前绑定的是非团队会话）
        mw._create_new_session()
        qtbot.wait(50)
        normal_sid = mw._current_session_id

        mw._handle_team_load("default-team")
        qtbot.wait(50)

        # 1) 4 个成员会话全部登记（成员 id = session_id）
        members = tmgr.get_members()
        assert len(members) == 4, f"应创建 4 个成员会话，实际 {len(members)}: {[m.get('agent_name') for m in members]}"
        by_agent = {m["agent_name"]: m["window_id"] for m in members}
        assert set(by_agent) == {"leader", "plan", "build", "review"}
        for m in members:
            assert m["window_id"] in mw.backend.owned_session_ids, "成员会话应归属本窗口 backend"
            assert tmgr.is_team_member(m["window_id"])
        run_id = tmgr.get_member_run_id(by_agent["leader"])
        assert run_id and all(m.get("run_id") == run_id for m in members)
        assert tmgr.get_leader_window_id(run_id=run_id) == by_agent["leader"]

        # 2) 成员会话写入历史（可切回/可恢复）
        for sid, agent in ((m["window_id"], m["agent_name"]) for m in members):
            rec = mw.history_manager.get_session_by_session_id(sid)
            assert rec is not None, f"成员会话 {agent} 应已落库"
            assert rec.get("team_run_id") == run_id
            assert rec.get("agent_name") == agent

        # 3) UI 切到首个成员（leader）会话，投影标记与角色同步
        assert mw._current_session_id == by_agent["leader"]
        assert mw._team_run_id == run_id
        assert mw._team_agent_name == "leader"
        assert mw._current_agent == "leader"

        # 4) 团队抽屉列出 4 个成员
        drawer_mod = _load_team_drawer_module()
        controllers = drawer_mod.TeamDrawers(tm)
        tray = controllers.resolve(mw)
        assert tray is not None, "成员会话应解析出团队抽屉"
        assert tray.team_id == run_id
        assert len(tray.members) == 4, f"团队抽屉应显示 4 个成员，实际 {len(tray.members)}"
        assert tray.recipient == "leader"
        assert tray.pinned_window_id == by_agent["leader"]
        controllers.dispose()

        # 5) 点击成员切会话：绑定会话 + 角色 + 标记跟随
        tm._select_team_member(by_agent["plan"])
        qtbot.wait(50)
        assert mw._current_session_id == by_agent["plan"]
        assert mw._team_agent_name == "plan"
        assert mw._team_run_id == run_id
        assert mw._current_agent == "plan"

        # 6) 工具 schema：成员会话暴露团队工具，普通会话不暴露
        import plugins.session_backend.core.conversation.agent as agent_mod
        from plugins.session_backend.core.conversation.agent import Agent
        from plugins.tool_backend.toolkit.registry import ToolRegistry

        am = by_scope(mw._window_id).backend.agent_manager
        for n in ("leader", "plan", "build", "review"):
            if am.get_agent(n) is None:
                am._agents[n] = Agent(name=n, description=n, mode="all")

        def _fake_builtin_schema(*args, **kwargs):
            return [
                {"type": "function", "function": {"name": "team_manage", "description": "", "parameters": {}}},
                {"type": "function", "function": {"name": "team_send_message", "description": "", "parameters": {}}},
                {"type": "function", "function": {"name": "read", "description": "", "parameters": {}}},
            ]

        monkeypatch.setattr("plugins.tool_backend.toolkit.get_builtin_tools_schema", _fake_builtin_schema)
        monkeypatch.setattr(ToolRegistry, "team_only_tools", lambda self: {"team_manage", "team_send_message"})

        member_tools = {t["function"]["name"] for t in am.get_agent_tools_schema("plan", session_id=by_agent["plan"])}
        assert "team_manage" in member_tools and "team_send_message" in member_tools, (
            f"成员会话应暴露团队工具，实际 {sorted(member_tools)}"
        )
        normal_tools = {t["function"]["name"] for t in am.get_agent_tools_schema("build", session_id=normal_sid)}
        assert "team_manage" not in normal_tools
        assert "team_send_message" not in normal_tools

        # 7) 团队邮件：后台成员会话的 pending 邮件经 send_to_session 派发
        tm._select_team_member(by_agent["leader"])
        qtbot.wait(50)
        mail_id = tmgr.send_task(
            from_window=by_agent["leader"],
            from_agent="leader",
            to_identifier=f"plan@{by_agent['plan']}",
            task_description="请审查这次改动",
            from_run_id=run_id,
            to_run_id=run_id,
        )
        assert mail_id, "团队邮件发送失败"
        sent = []
        monkeypatch.setattr(
            mw.backend,
            "send_to_session",
            lambda sid, content, **kwargs: (sent.append((sid, content, kwargs)) or "req-1"),
        )
        mw._check_and_process_pending(by_agent["plan"])
        assert sent and sent[0][0] == by_agent["plan"], f"后台成员会话应经 send_to_session 派发，实际 {sent}"
        assert sent[0][2].get("_hook_event") == "TeamMail"
        mails = tmgr.get_mailbox_mails(by_agent["plan"])
        assert any(m["id"] == mail_id and m["status"] == "running" for m in mails)
    finally:
        # 清理：先停邮箱监听、全员离队；monkeypatch 恢复已打开窗口的 TeamManager 单例
        try:
            mw._stop_team_watcher()
        except Exception:
            pass
        try:
            for m in list(tmgr.get_members() or []):
                tmgr.leave_team(m.get("window_id", ""))
        except Exception:
            pass
        ConversationService.get_instance()


def test_team_role_permissions_do_not_leak_to_normal_sessions(ui_app, qtbot, tmp_path, monkeypatch):
    """团队会话的窗口级角色/权限不得泄漏到普通会话（切回存活 runner / 新建会话）。"""
    import plugins.qt_frontend.widgets.common_dialogs as dialogs_mod
    from plugins.session_backend.core.conversation.agent import Agent
    from plugins.session_backend.core.conversation.service import ConversationService
    from plugins.tool_backend.team import team_manager as tm_mod

    tm = ui_app["tm"]
    mw = ui_app["chat_window"]
    _wait_idle_init(mw, qtbot)

    monkeypatch.setattr(tm_mod.TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path / "teams"))
    monkeypatch.setattr(tm_mod.TeamManager, "_instance", None)
    tmgr = tm_mod.TeamManager.get_instance()
    monkeypatch.setattr(dialogs_mod, "ConfirmDialog", _FakeConfirmDialog)

    am = by_scope(mw._window_id).backend.agent_manager
    # leader 的 permission 全 deny（只留团队工具）——与真实模板一致，泄漏时普通会话 tools 全被禁
    am._agents["leader"] = Agent(
        name="leader",
        description="leader",
        mode="all",
        permission={
            "question": "allow",
            "team_manage": "allow",
            "team_task": "allow",
            "team_send_message": "allow",
            "update_handoff": "allow",
            "timer": "allow",
            "*": "deny",
        },
    )
    for n in ("plan", "build", "review"):
        am._agents[n] = Agent(name=n, description=n, mode="all", permission={"*": "allow"})
    monkeypatch.setattr(by_scope(mw._window_id).backend.agent_manager, "list_agents", lambda *a, **k: list(am._agents.values()))

    try:
        # 普通会话（已落库 + 活跃 runner）：切回走历史加载主路径，
        # _track_ui_session 会立刻拿到非空 engine（团队角色残留的触发条件）
        mw._create_new_session()
        qtbot.wait(50)
        normal_sid = mw._current_session_id
        mw.history_manager.save_session(
            [{"role": "user", "content": "你好"}],
            title="普通会话",
            session_id=normal_sid,
            project="默认项目",
        )
        mw.backend.bind_ui_session(normal_sid, mw.session_manager.get_current_session(), create=True)
        assert mw.backend.session_runner(normal_sid) is not None

        ctrl = mw._tool_permission_controller
        assert ctrl.get_active_agent_name() is None
        assert mw._current_agent != "leader"

        # 加载团队 → 切到 leader 会话：窗口级角色/权限被团队角色接管
        mw._handle_team_load("default-team")
        qtbot.wait(50)
        assert mw._current_agent == "leader"
        assert ctrl.get_active_agent_name() == "leader"
        # 团队角色是会话级的：不得残留窗口级暂存切换（否则会把普通会话翻回 leader）
        assert getattr(mw, "_pending_agent_switch", None) is None

        # 切回有活跃 runner 的普通会话：角色/权限必须恢复用户态
        tm._bind_session(normal_sid)
        qtbot.wait(50)
        assert mw._current_agent == "build", f"普通会话角色被团队泄漏，实际 {mw._current_agent}"
        assert mw.backend.selected_agent == "build"
        assert ctrl.get_active_agent_name() is None, "普通会话工具权限未恢复用户态"
        assert mw._team_run_id == "" and mw._team_agent_name == ""
        runner = by_scope(mw._window_id).backend.session_runner(normal_sid)
        assert getattr(runner.engine, "_current_agent", None) == "build"
        assert ctrl.get_toggles().get("read") is True, "普通会话工具开关不应被 leader 的 * deny 覆盖"

        # 团队会话 → 新建会话：同样恢复默认角色与用户权限
        leader_sid = next(m["window_id"] for m in tmgr.get_members() if m["agent_name"] == "leader")
        tm._bind_session(leader_sid)
        qtbot.wait(50)
        assert mw._current_agent == "leader" and ctrl.get_active_agent_name() == "leader"
        mw._create_new_session()
        qtbot.wait(50)
        assert mw._current_agent == "build"
        assert mw.backend.selected_agent == "build"
        assert ctrl.get_active_agent_name() is None
        assert mw._team_run_id == "" and mw._team_agent_name == ""
    finally:
        try:
            mw._stop_team_watcher()
        except Exception:
            pass
        try:
            for m in list(tmgr.get_members() or []):
                tmgr.leave_team(m.get("window_id", ""))
        except Exception:
            pass
        from plugins.session_backend.core.conversation.service import ConversationService

        ConversationService.get_instance()


def test_team_switch_new_chat_click_member_and_archive_reset(ui_app, qtbot, tmp_path, monkeypatch):
    """团队切换链路：新建会话不再 no-op、点 0 消息成员可切换、解散/归档清团队身份。"""
    import plugins.qt_frontend.widgets.common_dialogs as dialogs_mod
    from plugins.tool_backend.team import team_manager as tm_mod

    tm = ui_app["tm"]
    mw = ui_app["chat_window"]
    _wait_idle_init(mw, qtbot)

    monkeypatch.setattr(tm_mod.TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path / "teams"))
    monkeypatch.setattr(tm_mod.TeamManager, "_instance", None)
    tmgr = tm_mod.TeamManager.get_instance()
    monkeypatch.setattr(dialogs_mod, "ConfirmDialog", _FakeConfirmDialog)

    from types import SimpleNamespace

    _agents = [SimpleNamespace(name=n, mode="all") for n in ("leader", "plan", "build", "review")]
    monkeypatch.setattr(by_scope(mw._window_id).backend.agent_manager, "list_agents", lambda *a, **k: list(_agents))

    try:
        mw._create_new_session()
        qtbot.wait(50)
        mw._handle_team_load("default-team")
        qtbot.wait(100)
        run_id = tmgr.get_team_run_id()
        by_agent = {m["agent_name"]: m["window_id"] for m in tmgr.get_members(run_id=run_id)}

        # 1) 空成员会话上点「新建会话」不得 no-op（团队会话不是空白新建页）
        assert tm._new_chat_is_noop(tm._single_view()) is False
        mw._new_chat_action()
        qtbot.wait(100)
        assert mw._current_session_id != by_agent["leader"]
        assert mw._team_agent_name == "" and mw._team_run_id == ""
        assert mw._current_agent == "build"

        # 2) 历史侧栏点 0 消息成员：必须切换并带上团队上下文
        rows = mw.history_manager.get_history_list(merge_team=True)
        team_row = next(r for r in rows if r.get("team_run_id") == run_id)
        build_member = next(m for m in team_row["members"] if m["agent_name"] == "build")
        mw._on_team_member_selected(build_member)
        qtbot.wait(300)
        assert mw._current_session_id == by_agent["build"], "点 0 消息成员应切换到该成员会话"
        assert mw._team_agent_name == "build" and mw._team_run_id == run_id

        # 3) 解散团队：后台未加载成员的 DB 记录也要清掉团队身份（否则「退不了」）
        tm._on_team_close_requested(run_id)
        qtbot.wait(300)
        for ag, sid in by_agent.items():
            rec = mw.history_manager.get_session_by_session_id(sid)
            assert rec is None, f"空成员 {ag} 解散后不应留下历史记录"
            assert ((rec or {}).get("metadata") or {}).get("team") is None, f"{ag} 离队后 metadata.team 残留"
            assert not tmgr.is_team_member(sid)

        # 4) 归档当前团队：新会话必须是普通会话，不再被旧团队标记污染
        mw._handle_team_load("default-team")
        qtbot.wait(100)
        run2 = tmgr.get_team_run_id()
        by2 = {m["agent_name"]: m["window_id"] for m in tmgr.get_members(run_id=run2)}
        tm._bind_session(by2["review"])
        qtbot.wait(100)
        mw._on_team_archive_requested(run2)
        qtbot.wait(600)
        assert mw._team_agent_name == "" and mw._team_run_id == ""
        assert mw._current_agent == "build"
        cur = mw.session_manager.get_current_session()
        assert mw._team_kwargs_for_session(cur) == {}
    finally:
        try:
            mw._stop_team_watcher()
        except Exception:
            pass
        try:
            for m in list(tmgr.get_members() or []):
                tmgr.leave_team(m.get("window_id", ""))
        except Exception:
            pass
        from plugins.session_backend.core.conversation.service import ConversationService

        ConversationService.get_instance()


def test_team_handoff_keeps_member_in_team(ui_app, qtbot, tmp_path, monkeypatch):
    """交接（session.new）由团队成员会话发起：新会话仍须是同团队同角色的成员会话。

    回归：_handle_action_new 原先一律走普通新建，清窗口团队投影且不 join
    TeamManager，导致交接把成员弹出当前团队（UI 脱离团队、旧成员仍留在表里）。
    """
    import plugins.qt_frontend.widgets.common_dialogs as dialogs_mod
    from plugins.tool_backend.team import team_manager as tm_mod

    mw = ui_app["chat_window"]
    _wait_idle_init(mw, qtbot)

    monkeypatch.setattr(tm_mod.TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path / "teams"))
    monkeypatch.setattr(tm_mod.TeamManager, "_instance", None)
    tmgr = tm_mod.TeamManager.get_instance()
    monkeypatch.setattr(dialogs_mod, "ConfirmDialog", _FakeConfirmDialog)

    from types import SimpleNamespace

    _agents = [SimpleNamespace(name=n, mode="all") for n in ("leader", "plan", "build", "review")]
    monkeypatch.setattr(by_scope(mw._window_id).backend.agent_manager, "list_agents", lambda *a, **k: list(_agents))
    monkeypatch.setattr(mw, "_apply_agent_command_permissions", lambda *a, **k: None)
    # 隔离无关副作用：空会话欢迎卡会触发 changelog 网络检查 QThread，
    # 测试结束过快会把它随解释器析构（QThread destroyed while running）
    monkeypatch.setattr(mw, "_schedule_initial_welcome", lambda *a, **k: None)
    monkeypatch.setattr(mw, "_show_initial_welcome", lambda *a, **k: None)

    try:
        mw._create_new_session()
        qtbot.wait(50)
        mw._handle_team_load("default-team")
        qtbot.wait(150)
        run_id = tmgr.get_team_run_id()
        by_agent = {m["agent_name"]: m["window_id"] for m in tmgr.get_members(run_id=run_id)}
        leader_sid = by_agent["leader"]
        assert mw._current_session_id == leader_sid

        mw._handle_action_new({"expected_session_id": leader_sid, "title": "交接继续"})
        qtbot.wait(200)
        new_sid = mw._current_session_id
        assert new_sid and new_sid != leader_sid, "交接必须新建会话"
        assert tmgr.is_team_member(new_sid), "交接后的新会话仍应是团队成员"
        member = next((m for m in tmgr.get_members() if m["window_id"] == new_sid), None)
        assert member is not None and member["agent_name"] == "leader", member
        assert member["run_id"] == run_id
        assert tmgr.get_leader_window_id(run_id=run_id) == new_sid, "leader 交接后仍是 leader"
        assert not tmgr.is_team_member(leader_sid), "旧成员会话应离队（由新会话接管）"
        assert len(tmgr.get_members(run_id=run_id)) == 4, "成员数应保持 4（不重复不丢失）"
        assert mw._team_run_id == run_id and mw._team_agent_name == "leader"
        rec = mw.history_manager.get_session_by_session_id(new_sid)
        assert rec and rec.get("team_run_id") == run_id and rec.get("agent_name") == "leader"

        # 非 leader 成员交接：角色不变、leader 不变、旧会话离队
        plan_sid = by_agent["plan"]
        mw._switch_to_session_by_id(plan_sid)
        qtbot.wait(150)
        assert mw._team_agent_name == "plan"
        mw._handle_action_new({"expected_session_id": plan_sid, "title": "plan 交接"})
        qtbot.wait(200)
        plan_new = mw._current_session_id
        assert plan_new and plan_new != plan_sid
        assert tmgr.is_team_member(plan_new) and not tmgr.is_team_member(plan_sid)
        plan_member = next((m for m in tmgr.get_members() if m["window_id"] == plan_new), None)
        assert plan_member is not None and plan_member["agent_name"] == "plan", plan_member
        assert plan_member["run_id"] == run_id
        assert mw._team_run_id == run_id and mw._team_agent_name == "plan"
        assert tmgr.get_leader_window_id(run_id=run_id) == new_sid, "非 leader 交接不得抢走 leader"
        assert len(tmgr.get_members(run_id=run_id)) == 4
    finally:
        try:
            mw._stop_team_watcher()
        except Exception:
            pass
        try:
            for m in list(tmgr.get_members() or []):
                tmgr.leave_team(m.get("window_id", ""))
        except Exception:
            pass
        from plugins.session_backend.core.conversation.service import ConversationService

        ConversationService.get_instance()


def test_team_restore_reuses_original_run_and_members(ui_app, qtbot, tmp_path, monkeypatch):
    """恢复团队会话必须复用原 run_id 与既有成员会话（不得在列表新建团队会话）。"""
    import plugins.qt_frontend.widgets.common_dialogs as dialogs_mod
    from unittest.mock import patch
    from plugins.tool_backend.team import team_manager as tm_mod

    mw = ui_app["chat_window"]
    _wait_idle_init(mw, qtbot)

    monkeypatch.setattr(tm_mod.TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path / "teams"))
    monkeypatch.setattr(tm_mod.TeamManager, "_instance", None)
    tmgr = tm_mod.TeamManager.get_instance()
    monkeypatch.setattr(dialogs_mod, "ConfirmDialog", _FakeConfirmDialog)

    from types import SimpleNamespace

    _agents = [SimpleNamespace(name=n, mode="all") for n in ("leader", "plan", "build", "review")]
    monkeypatch.setattr(by_scope(mw._window_id).backend.agent_manager, "list_agents", lambda *a, **k: list(_agents))
    monkeypatch.setattr(mw, "_apply_agent_command_permissions", lambda *a, **k: None)
    monkeypatch.setattr(mw, "_schedule_initial_welcome", lambda *a, **k: None)
    monkeypatch.setattr(mw, "_show_initial_welcome", lambda *a, **k: None)

    try:
        mw._create_new_session()
        qtbot.wait(50)
        mw._handle_team_load("default-team")
        qtbot.wait(150)
        run_id = tmgr.get_team_run_id()
        orig = {m["agent_name"]: m["window_id"] for m in tmgr.get_members(run_id=run_id)}
        orig_sessions = sorted(s["session_id"] for s in mw.history_manager.get_team_sessions_by_run_id(run_id))
        before_rows = sorted(
            r.get("team_run_id") for r in mw.history_manager.get_history_list(merge_team=True)
            if r.get("team_run_id")
        )

        # 模拟重启后：当前会话是普通会话 + 团队成员表失活
        mw._create_new_session()
        qtbot.wait(80)
        for m in list(tmgr.get_members() or []):
            tmgr.leave_team(m["window_id"])
        assert not tmgr.get_members(run_id=run_id)
        assert mw._team_run_id == ""

        with patch.object(method_module("_on_team_restore_requested"), "InfoBar"):
            from plugins.qt_frontend.capabilities.history_core import _team_session

            assert _team_session(mw)["restore"](run_id)
        qtbot.wait(250)

        after_rows = sorted(
            r.get("team_run_id") for r in mw.history_manager.get_history_list(merge_team=True)
            if r.get("team_run_id")
        )
        assert after_rows == before_rows, "恢复不得在会话列表新建团队条目"
        assert sorted(
            s["session_id"] for s in mw.history_manager.get_team_sessions_by_run_id(run_id)
        ) == orig_sessions, "恢复不得新建成员会话记录"
        restored = {m["window_id"]: m["agent_name"] for m in tmgr.get_members(run_id=run_id)}
        assert restored == {sid: agent for agent, sid in orig.items()}, (
            f"应重新登记原成员会话，实际 {restored}"
        )
        assert tmgr.get_leader_window_id(run_id=run_id) == orig["leader"]
        assert mw._current_session_id == orig["leader"], "恢复后应切到 leader 会话"
        assert mw._team_run_id == run_id and mw._team_agent_name == "leader"
    finally:
        try:
            mw._stop_team_watcher()
        except Exception:
            pass
        try:
            for m in list(tmgr.get_members() or []):
                tmgr.leave_team(m.get("window_id", ""))
        except Exception:
            pass
        from plugins.session_backend.core.conversation.service import ConversationService

        ConversationService.get_instance()


def test_team_member_model_selection_isolated_and_persisted(ui_app, qtbot, tmp_path, monkeypatch):
    """团队成员会话各自选模型：空会话也落库，切成员互不串味。

    回归：成员会话（0 消息）选模型时被 _session_has_history_to_save 守卫拦掉，
    metadata["model"] 不落库；切走再切回按旧模型恢复 → 会话间模型不隔离。
    """
    import plugins.qt_frontend.widgets.common_dialogs as dialogs_mod
    from plugins.tool_backend.team import team_manager as tm_mod
    from types import SimpleNamespace

    tm = ui_app["tm"]
    mw = ui_app["chat_window"]
    _wait_idle_init(mw, qtbot)

    monkeypatch.setattr(tm_mod.TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path / "teams"))
    monkeypatch.setattr(tm_mod.TeamManager, "_instance", None)
    tmgr = tm_mod.TeamManager.get_instance()
    monkeypatch.setattr(dialogs_mod, "ConfirmDialog", _FakeConfirmDialog)
    agents = [SimpleNamespace(name=n, mode="all") for n in ("leader", "plan", "build", "review")]
    monkeypatch.setattr(by_scope(mw._window_id).backend.agent_manager, "list_agents", lambda *a, **k: list(agents))
    monkeypatch.setattr(mw, "_load_model_configs", lambda *a, **k: None)

    configs = {
        "cid-a": {"provider_name": "Provider A", "name": "Provider A", "模型名称": "model-a", "API_URL": "http://a"},
        "cid-b": {"provider_name": "Provider B", "name": "Provider B", "模型名称": "model-b", "API_URL": "http://b"},
    }
    monkeypatch.setattr(mw, "_valid_configs", configs)
    monkeypatch.setattr(mw, "_display_to_config_id", {}, raising=False)

    try:
        mw._create_new_session()
        qtbot.wait(50)
        mw._on_model_selected_from_popup("cid-a", "model-a")
        mw._handle_team_load("default-team")
        qtbot.wait(100)
        by_agent = {m["agent_name"]: m["window_id"] for m in tmgr.get_members()}

        # 切到 plan 成员会话（0 消息空会话）选 model-b：必须落库
        tm._select_team_member(by_agent["plan"])
        qtbot.wait(100)
        mw._on_model_selected_from_popup("cid-b", "model-b")
        qtbot.wait(50)
        rec = mw.history_manager.get_session_by_session_id(by_agent["plan"]) or {}
        assert (rec.get("metadata") or {}).get("model", {}).get("model_name") == "model-b", (
            f"空成员会话的模型选择应落库，实际 {(rec.get('metadata') or {}).get('model')}"
        )

        # 切到 review：恢复 review 自己的 model-a；切回 plan：恢复 model-b
        tm._select_team_member(by_agent["review"])
        qtbot.wait(100)
        assert (mw._current_provider_name, mw._current_model_name) == ("cid-a", "model-a"), (
            f"切到 review 应恢复 model-a，实际 {(mw._current_provider_name, mw._current_model_name)}"
        )
        assert mw._get_session_model_config(by_agent["review"]).get("模型名称") == "model-a"
        tm._select_team_member(by_agent["plan"])
        qtbot.wait(100)
        assert (mw._current_provider_name, mw._current_model_name) == ("cid-b", "model-b"), (
            f"切回 plan 应恢复 model-b，实际 {(mw._current_provider_name, mw._current_model_name)}"
        )
        assert mw._get_session_model_config(by_agent["plan"]).get("模型名称") == "model-b"
    finally:
        try:
            mw._stop_team_watcher()
        except Exception:
            pass
        try:
            for m in list(tmgr.get_members() or []):
                tmgr.leave_team(m.get("window_id", ""))
        except Exception:
            pass
        from plugins.session_backend.core.conversation.service import ConversationService

        ConversationService.get_instance()


def test_team_restore_keeps_member_model_over_stale_runner(ui_app, qtbot, tmp_path, monkeypatch):
    """团队会话恢复：成员模型按 DB 最新 metadata 恢复，不被旧 runner 对象覆盖。

    回归：成员会话后台运行中（runner busy）时 ``resolve_session_for_runner``
    返回旧会话对象，其 metadata 落后于 DB（用户后来选的模型）；恢复/切成员
    按旧 metadata 恢复模型，且补 hook 落盘把旧 metadata 写回覆盖 DB →
    各成员模型选择丢失。
    """
    import plugins.qt_frontend.widgets.common_dialogs as dialogs_mod
    from plugins.tool_backend.team import team_manager as tm_mod
    from types import SimpleNamespace
    from unittest.mock import patch

    tm = ui_app["tm"]
    mw = ui_app["chat_window"]
    _wait_idle_init(mw, qtbot)

    monkeypatch.setattr(tm_mod.TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path / "teams"))
    monkeypatch.setattr(tm_mod.TeamManager, "_instance", None)
    tmgr = tm_mod.TeamManager.get_instance()
    monkeypatch.setattr(dialogs_mod, "ConfirmDialog", _FakeConfirmDialog)
    agents = [SimpleNamespace(name=n, mode="all") for n in ("leader", "plan", "build", "review")]
    monkeypatch.setattr(by_scope(mw._window_id).backend.agent_manager, "list_agents", lambda *a, **k: list(agents))
    monkeypatch.setattr(mw, "_load_model_configs", lambda *a, **k: None)
    monkeypatch.setattr(mw, "_apply_agent_command_permissions", lambda *a, **k: None)
    monkeypatch.setattr(mw, "_schedule_initial_welcome", lambda *a, **k: None)
    monkeypatch.setattr(mw, "_show_initial_welcome", lambda *a, **k: None)

    configs = {
        "cid-a": {"provider_name": "Provider A", "name": "Provider A", "模型名称": "model-a", "API_URL": "http://a"},
        "cid-b": {"provider_name": "Provider B", "name": "Provider B", "模型名称": "model-b", "API_URL": "http://b"},
    }
    monkeypatch.setattr(mw, "_valid_configs", configs)
    monkeypatch.setattr(mw, "_display_to_config_id", {}, raising=False)

    try:
        mw._create_new_session()
        qtbot.wait(50)
        mw._on_model_selected_from_popup("cid-a", "model-a")
        mw._handle_team_load("default-team")
        qtbot.wait(150)
        run_id = tmgr.get_team_run_id()
        by_agent = {m["agent_name"]: m["window_id"] for m in tmgr.get_members(run_id=run_id)}

        # plan 选 model-b（DB metadata=model-b）
        tm._select_team_member(by_agent["plan"])
        qtbot.wait(100)
        mw._on_model_selected_from_popup("cid-b", "model-b")
        qtbot.wait(50)

        # 模拟重启：新建普通会话 + 成员表失活 + 窗口模型回 model-a
        mw._create_new_session()
        qtbot.wait(80)
        mw._on_model_selected_from_popup("cid-a", "model-a")
        qtbot.wait(30)
        for m in list(tmgr.get_members() or []):
            tmgr.leave_team(m["window_id"])

        # 构造 plan 的旧 runner（后台运行中 + 旧 metadata=model-a），模拟 runner.session 落后于 DB
        from plugins.session_backend.core.conversation.chat_session import ChatSession as _CS

        old_plan = _CS()
        old_plan.session_id = by_agent["plan"]
        old_plan.metadata = {
            "model": {"config_id": "cid-a", "model_name": "model-a", "provider_name": "Provider A"},
            "team": {"run_id": run_id, "name": "default-team", "agent": "plan"},
        }

        class _BusyRunner:
            def __init__(self, session):
                self.session = session
                self.busy = True
                self.engine = None

        by_scope(mw._window_id).backend._session_runners[by_agent["plan"]] = _BusyRunner(old_plan)

        with patch.object(method_module("_on_team_restore_requested"), "InfoBar"):
            mw._on_team_restore_requested(run_id)
        qtbot.wait(250)

        # 切到 plan：必须按 DB 最新 metadata 恢复 model-b（而非旧 runner 的 model-a）
        tm._select_team_member(by_agent["plan"])
        qtbot.wait(150)
        assert (mw._current_provider_name, mw._current_model_name) == ("cid-b", "model-b"), (
            f"恢复后 plan 应恢复 model-b，实际 {(mw._current_provider_name, mw._current_model_name)}"
        )
        rec = mw.history_manager.get_session_by_session_id(by_agent["plan"]) or {}
        assert (rec.get("metadata") or {}).get("model", {}).get("model_name") == "model-b", (
            f"恢复后 DB metadata 应保持 model-b，实际 {(rec.get('metadata') or {}).get('model')}"
        )
    finally:
        try:
            mw._stop_team_watcher()
        except Exception:
            pass
        try:
            for m in list(tmgr.get_members() or []):
                tmgr.leave_team(m.get("window_id", ""))
        except Exception:
            pass
        from plugins.session_backend.core.conversation.service import ConversationService

        ConversationService.get_instance()


def test_team_sync_active_keeps_db_members(ui_app, qtbot, tmp_path, monkeypatch):
    """活跃集合同步：DB 里的团队会话成员算活跃，不被误清（members/快照/邮箱）。

    回归：应用重启后仅当前会话在进程内活跃集合，/team --join、离队、归档等
    路径触发 _sync_active_windows_to_team_manager 时会把其他团队成员从
    members / team_members 快照清理并删除邮箱目录。
    """
    import plugins.qt_frontend.widgets.common_dialogs as dialogs_mod
    from plugins.tool_backend.team import team_manager as tm_mod
    from types import SimpleNamespace

    tm = ui_app["tm"]
    mw = ui_app["chat_window"]
    _wait_idle_init(mw, qtbot)

    monkeypatch.setattr(tm_mod.TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path / "teams"))
    monkeypatch.setattr(tm_mod.TeamManager, "_instance", None)
    tmgr = tm_mod.TeamManager.get_instance()
    monkeypatch.setattr(dialogs_mod, "ConfirmDialog", _FakeConfirmDialog)
    agents = [SimpleNamespace(name=n, mode="all") for n in ("leader", "plan", "build", "review")]
    monkeypatch.setattr(by_scope(mw._window_id).backend.agent_manager, "list_agents", lambda *a, **k: list(agents))
    monkeypatch.setattr(mw, "_load_model_configs", lambda *a, **k: None)
    monkeypatch.setattr(mw, "_apply_agent_command_permissions", lambda *a, **k: None)
    monkeypatch.setattr(mw, "_schedule_initial_welcome", lambda *a, **k: None)
    monkeypatch.setattr(mw, "_show_initial_welcome", lambda *a, **k: None)

    configs = {
        "cid-a": {"provider_name": "Provider A", "name": "Provider A", "模型名称": "model-a", "API_URL": "http://a"},
    }
    monkeypatch.setattr(mw, "_valid_configs", configs)
    monkeypatch.setattr(mw, "_display_to_config_id", {}, raising=False)

    try:
        mw._create_new_session()
        qtbot.wait(50)
        mw._handle_team_load("default-team")
        qtbot.wait(150)
        run_id = tmgr.get_team_run_id()
        assert len(tmgr.get_members(run_id=run_id)) == 4

        # 切到普通会话：进程内活跃集合只剩普通会话，团队会话成员仅存于 DB
        mw._create_new_session()
        qtbot.wait(80)
        # 模拟重启后：进程内归属/runner 表不再持有团队成员（只剩 DB 记录）
        for m in tmgr.get_members(run_id=run_id):
            by_scope(mw._window_id).backend._owned_session_ids.discard(m["window_id"])
            by_scope(mw._window_id).backend._session_runners.pop(m["window_id"], None)

        mw._sync_active_windows_to_team_manager()
        qtbot.wait(30)

        assert len(tmgr.get_members(run_id=run_id)) == 4, (
            f"DB 里的团队成员不应被清理，实际剩 {[m.get('agent_name') for m in tmgr.get_members(run_id=run_id)]}"
        )
        snap = tmgr.get_team_member_snapshot(run_id=run_id)
        assert len(snap) == 4, f"team_members 快照不应被清理，实际 {len(snap)} 条"
    finally:
        try:
            mw._stop_team_watcher()
        except Exception:
            pass
        try:
            for m in list(tmgr.get_members() or []):
                tmgr.leave_team(m.get("window_id", ""))
        except Exception:
            pass
        from plugins.session_backend.core.conversation.service import ConversationService

        ConversationService.get_instance()


def test_team_new_task_fallback_leader(ui_app, qtbot, tmp_path, monkeypatch):
    """新建任务：旧团队无 leader 角色成员时，新团队兜底首个新成员担任 leader。

    回归：advance_run 改旧成员 run_id 后逐个 leave_team，顶层 leader_window_id
    被清空；旧成员全是 build/plan 时新成员无 leader → 外部消息改投/leader
    移交等全部退化。
    """
    import plugins.qt_frontend.widgets.common_dialogs as dialogs_mod
    from plugins.tool_backend.team import team_manager as tm_mod
    from types import SimpleNamespace

    tm = ui_app["tm"]
    mw = ui_app["chat_window"]
    _wait_idle_init(mw, qtbot)

    monkeypatch.setattr(tm_mod.TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path / "teams"))
    monkeypatch.setattr(tm_mod.TeamManager, "_instance", None)
    tmgr = tm_mod.TeamManager.get_instance()
    monkeypatch.setattr(dialogs_mod, "ConfirmDialog", _FakeConfirmDialog)
    agents = [SimpleNamespace(name=n, mode="all") for n in ("leader", "plan", "build", "review")]
    monkeypatch.setattr(by_scope(mw._window_id).backend.agent_manager, "list_agents", lambda *a, **k: list(agents))
    monkeypatch.setattr(mw, "_load_model_configs", lambda *a, **k: None)
    monkeypatch.setattr(mw, "_apply_agent_command_permissions", lambda *a, **k: None)
    monkeypatch.setattr(mw, "_schedule_initial_welcome", lambda *a, **k: None)
    monkeypatch.setattr(mw, "_show_initial_welcome", lambda *a, **k: None)

    configs = {
        "cid-a": {"provider_name": "Provider A", "name": "Provider A", "模型名称": "model-a", "API_URL": "http://a"},
    }
    monkeypatch.setattr(mw, "_valid_configs", configs)
    monkeypatch.setattr(mw, "_display_to_config_id", {}, raising=False)

    try:
        mw._create_new_session()
        qtbot.wait(50)
        mw._handle_team_load("default-team")
        qtbot.wait(150)
        run_id = tmgr.get_team_run_id()
        by_agent = {m["agent_name"]: m["window_id"] for m in tmgr.get_members(run_id=run_id)}

        # 移除 leader 角色成员 → 旧团队只剩 build/plan/review（无 leader 角色）
        tmgr.leave_team(by_agent["leader"])
        assert all(m["agent_name"] != "leader" for m in tmgr.get_members(run_id=run_id))

        mw._handle_team_new_task()
        qtbot.wait(200)

        new_run = tmgr.get_team_run_id()
        assert new_run and new_run != run_id
        leader = tmgr.get_leader_window_id(run_id=new_run)
        assert leader, "旧团队无 leader 角色时新团队应兜底设置 leader"
        assert any(m["window_id"] == leader for m in tmgr.get_members(run_id=new_run)), (
            f"兜底 leader 应是新团队成员，实际 {leader!r}"
        )
    finally:
        try:
            mw._stop_team_watcher()
        except Exception:
            pass
        try:
            for m in list(tmgr.get_members() or []):
                tmgr.leave_team(m.get("window_id", ""))
        except Exception:
            pass
        from plugins.session_backend.core.conversation.service import ConversationService

        ConversationService.get_instance()


@pytest.mark.parametrize("departing", ["leader", "plan"])
def test_leave_member_keeps_team_view_and_reenter_does_not_restore_departed(ui_app, qtbot, tmp_path, monkeypatch, departing):
    """单人离队、重新进入活跃团队、模拟重启恢复均只保留幸存成员。"""
    from types import SimpleNamespace
    from plugins.tool_backend.team import team_manager as tm_mod
    from plugins.qt_frontend.capabilities.team_controls import team_controls

    host, mw = ui_app["tm"], ui_app["chat_window"]
    _wait_idle_init(mw, qtbot)
    monkeypatch.setattr(tm_mod.TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path / "teams"))
    monkeypatch.setattr(tm_mod.TeamManager, "_instance", None)
    manager = tm_mod.TeamManager.get_instance()
    roles = ("leader", "plan", "build", "review")
    monkeypatch.setattr(by_scope(mw._window_id).backend.agent_manager, "list_agents", lambda *a, **k: [
        SimpleNamespace(name=role, mode="all") for role in roles
    ])
    ids = set()
    try:
        mw._create_new_session()
        mw._handle_team_load("default-team", confirmed_roles=roles)
        qtbot.waitUntil(lambda: len(manager.get_members()) == len(roles), timeout=10000)
        members = {m["agent_name"]: m["window_id"] for m in manager.get_members()}
        ids.update(members.values())
        run = manager.get_member_run_id(members["leader"])
        left = members[departing]
        assert mw.history_manager.update_session_by_id(left, [{"role": "user", "content": "离队前的问题"}])
        mw.history_manager.flush()
        assert host._bind_session(left) is not None
        qtbot.waitUntil(lambda: mw._current_session_id == left, timeout=10000)
        api = team_controls(mw)
        resolved = []
        api["describe"](left, lambda value, error: resolved.append((value, error)))
        qtbot.waitUntil(lambda: bool(resolved))
        described, error = resolved.pop()
        assert error is None
        api["leave"](
            expected_session_id=left, run_id=run,
            members=described["members"], leader=described["leader"],
            settled=lambda value, error: resolved.append((value, error)),
        )
        qtbot.waitUntil(lambda: bool(resolved))
        assert resolved == [(True, None)]
        successor = manager.get_leader_window_id(run_id=run)
        assert successor == members["plan" if departing == "leader" else "leader"]
        qtbot.waitUntil(lambda: mw._current_session_id == successor, timeout=10000)
        assert mw._team_run_id == run and mw._team_agent_name == ("plan" if departing == "leader" else "leader")
        assert not manager.is_team_member(left)
        former = mw.history_manager.get_session_header(left)
        assert former and not former.get("team_run_id")
        assert run in former["metadata"]["past_team_runs"]
        # Former member remains selectable as a normal history conversation.
        host._request_history_activation(left)
        qtbot.waitUntil(lambda: mw._current_session_id == left, timeout=10000)
        assert not mw._team_run_id
        from copy import deepcopy

        survivor_records = deepcopy(manager.get_members(run_id=run))
        mw._on_team_restore_requested(run)
        qtbot.waitUntil(lambda: mw._current_session_id == successor, timeout=10000)
        assert manager.get_leader_window_id(run_id=run) == successor
        assert manager.get_members(run_id=run) == survivor_records
        assert {m["window_id"] for m in survivor_records} == ids - {left}
        # Simulate the member registry being unavailable after restart, but keep historical records.
        mw._create_new_session()
        for row in list(manager.get_members(run_id=run)):
            manager.leave_team(row["window_id"])
        mw._on_team_restore_requested(run)
        qtbot.waitUntil(lambda: mw._team_run_id == run, timeout=10000)
        assert {m["window_id"] for m in manager.get_members(run_id=run)} == ids - {left}
        assert not manager.is_team_member(left)
    finally:
        mw._create_new_session()
        for row in list(manager.get_members()):
            ids.add(row["window_id"])
            manager.leave_team(row["window_id"])
        mw._drop_session_workspace_states(ids)
        for sid in ids:
            mw.history_manager.delete_history_by_id(sid, missing_ok=True)


def test_manual_join_uses_bound_session(ui_app, qtbot, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from plugins.tool_backend.team.team_manager import TeamManager
    from plugins.model_backend.core.modelmeta import models_dev_sync

    monkeypatch.setattr(models_dev_sync, "_fetch_remote", lambda *a, **kw: (None, ""))
    window = ui_app["chat_window"]
    _wait_idle_init(window, qtbot)
    monkeypatch.setattr(TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path / "teams"))
    monkeypatch.setattr(TeamManager, "_instance", None)
    manager = TeamManager.get_instance()
    monkeypatch.setattr(by_scope(window._window_id).backend.agent_manager, "list_agents",
                        lambda **kwargs: [SimpleNamespace(name="build", mode="all")])
    window._create_new_session()
    qtbot.wait(50)
    sid = window._current_session_id
    try:
        window._handle_team_command("--join=unknown")
        assert not manager.is_team_member(sid)
        window._handle_team_command("--join=build")
        assert manager.is_team_member(sid)
        assert manager.get_member_run_id(sid) == window._team_run_id
        assert by_scope(window._window_id).backend.get_current_session(sid).metadata["team"]["agent"] == "build"
    finally:
        window._stop_team_watcher()
        manager.leave_team(sid)
