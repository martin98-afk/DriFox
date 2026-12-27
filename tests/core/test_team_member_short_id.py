# -*- coding: utf-8 -*-
"""成员短标识（展示取后 4 位 + 解析兼容）与多会话工具权限隔离回归。"""

import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture()
def team_env(monkeypatch):
    tmp = Path(tempfile.mkdtemp(prefix="drifox_member_short_id_"))
    from plugins.tool_runtime.team import team_manager as tmm

    monkeypatch.setattr(tmm.TeamManager, "_get_teams_dir", staticmethod(lambda: tmp))
    tmm.TeamManager.reset_instance()
    tm = tmm.TeamManager.get_instance()
    yield tm, tmm
    tmm.TeamManager.reset_instance()


def test_member_short_id_display_and_resolution(team_env):
    tm, tmm = team_env
    sid = "de56d47b80e5462da345e4ac3254a453"
    tm.join_team(sid, "plan", run_id="run-a", team_label="t")
    assert tmm.short_member_id(sid) == "a453"
    assert tmm.member_label("plan", sid) == "plan@a453"
    # 旧短 ID 原样保留（兼容历史数据与测试桩）
    assert tmm.member_label("build", "win_01") == "build@win_01"
    # 完整 ID / 短后缀均可解析到同一成员
    assert tm.find_member(f"plan@{sid}")["window_id"] == sid
    assert tm.find_member("plan@a453")["window_id"] == sid
    assert tmm.member_ident_matches(tm.get_members()[0], "plan@a453")
    assert not tmm.member_ident_matches(tm.get_members()[0], "build@a453")


class _StubController:
    """模拟窗口级 ToolPermissionController：active 层被 leader 角色占用。"""

    def __init__(self, active_agent):
        self._active = active_agent
        if active_agent:
            self._active_toggles = {"programmatic": False, "write": False, "bash": False}
        else:
            self._active_toggles = {"programmatic": True, "write": True, "bash": True}
        self._user_toggles = {"programmatic": True, "write": True, "bash": True}

    def get_active_agent_name(self):
        return self._active

    def is_agent_active(self):
        return self._active is not None

    def get_toggles(self):
        return dict(self._active_toggles)

    def get_behavior(self):
        return "deny" if self._active else "ask"

    def get_tool_policies(self):
        return {}

    def get_tool_policy(self, name):
        return self.get_behavior()

    def get_user_toggles(self):
        return dict(self._user_toggles)

    def get_user_behavior(self):
        return "ask"

    def get_user_tool_policies(self):
        return {}

    def get_user_tool_policy(self, name):
        return "ask"

    def is_user_modified(self, name):
        return False


def _make_engine(agent_name, session_role, controller, agents):
    from plugins.conversation_engine.core.engines.ui.engine import UIEngine

    eng = UIEngine.__new__(UIEngine)
    eng._backend = SimpleNamespace(tool_permission_controller=controller)
    eng._current_agent = agent_name
    session = SimpleNamespace(
        session_id="sess-" + agent_name,
        metadata=(
            {"team": {"run_id": "r", "name": "t", "agent": session_role}, "agent": session_role}
            if session_role
            else {}
        ),
    )
    eng._session_manager = SimpleNamespace(get_current_session=lambda: session)
    am = SimpleNamespace(get_agent=lambda name: agents.get(name))
    eng._get_agent_manager = lambda: am
    return eng


def _agents():
    from plugins.conversation_engine.core.conversation.agent import Agent

    return {
        "plan": Agent(name="plan", description="plan", mode="all", permission={"*": "allow", "write": "deny"}),
        "build": Agent(name="build", description="build", mode="all", permission={"*": "allow"}),
        "leader": Agent(name="leader", description="leader", mode="all", permission={"*": "deny"}),
    }


def test_background_team_session_uses_own_role_not_window_active():
    """窗口 controller 被 leader(deny) 占用时，后台 plan 会话仍按自身模板判定。"""
    agents = _agents()
    ctrl = _StubController("leader")
    plan_engine = _make_engine("plan", "plan", ctrl, agents)
    assert plan_engine._check_tool_permission("programmatic", {}) == "allow"
    assert plan_engine._check_tool_permission("write", {}) == "deny"

    # 用户模式（窗口回到普通会话 restore_user）下，成员角色模板仍生效
    ctrl_user = _StubController(None)
    plan_engine2 = _make_engine("plan", "plan", ctrl_user, agents)
    assert plan_engine2._check_tool_permission("programmatic", {}) == "allow"
    assert plan_engine2._check_tool_permission("write", {}) == "deny"


def test_background_normal_session_ignores_window_team_role_toggles():
    """窗口 controller 被团队成员角色占用的瞬间，后台普通会话不被误禁。"""
    agents = _agents()
    ctrl = _StubController("leader")
    build_engine = _make_engine("build", "", ctrl, agents)
    assert build_engine._check_tool_permission("programmatic", {}) == "allow"
    assert build_engine._check_tool_permission("write", {}) == "allow"


def test_bound_team_session_still_uses_controller_active_layer():
    """当前绑定会话（角色与 controller active 一致）沿用 active 层（含用户临时调整）。"""
    agents = _agents()
    ctrl = _StubController("leader")
    leader_engine = _make_engine("leader", "leader", ctrl, agents)
    assert leader_engine._check_tool_permission("programmatic", {}) == "deny"
