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
from PyQt5.QtCore import QObject, pyqtSignal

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
    from app.core.team import team_manager as tm_mod
    from app.core.conversation.service import ConversationService
    import app.widgets.common_dialogs as dialogs_mod

    tm = ui_app["tm"]
    mw = ui_app["chat_window"]
    _wait_idle_init(mw, qtbot)

    monkeypatch.setattr(tm_mod.TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path / "teams"))
    tm_mod.TeamManager.reset_instance()
    tmgr = tm_mod.TeamManager.get_instance()
    monkeypatch.setattr(dialogs_mod, "ConfirmDialog", _FakeConfirmDialog)

    # UI 测试环境插件智能体可能未装载：补齐模板角色校验所需的最小 Agent 列表
    from types import SimpleNamespace

    _agents = [SimpleNamespace(name=n, mode="all") for n in ("leader", "plan", "build", "review")]

    def _fake_list_agents(*args, **kwargs):
        return list(_agents)

    monkeypatch.setattr(mw.backend.agent_manager, "list_agents", _fake_list_agents)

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
            assert m["window_id"] in mw.backend._owned_session_ids, "成员会话应归属本窗口 backend"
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
        import app.core.conversation.agent as agent_mod
        from app.core.conversation.agent import Agent
        from app.tools.registry import ToolRegistry

        am = mw.backend.agent_manager
        for n in ("leader", "plan", "build", "review"):
            if am.get_agent(n) is None:
                am._agents[n] = Agent(name=n, description=n, mode="all")

        def _fake_builtin_schema(*args, **kwargs):
            return [
                {"type": "function", "function": {"name": "team_manage", "description": "", "parameters": {}}},
                {"type": "function", "function": {"name": "team_send_message", "description": "", "parameters": {}}},
                {"type": "function", "function": {"name": "read", "description": "", "parameters": {}}},
            ]

        monkeypatch.setattr(agent_mod, "get_builtin_tools_schema", _fake_builtin_schema)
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
        assert sent[0][2].get("hook_event") == "TeamMail"
        mails = tmgr.get_mailbox_mails(by_agent["plan"])
        assert any(m["id"] == mail_id and m["status"] == "running" for m in mails)
    finally:
        # 清理：先停邮箱监听，全员离队 + 重置 TeamManager 单例，避免污染后续用例
        try:
            mw._stop_team_watcher()
        except Exception:
            pass
        try:
            for m in list(tmgr.get_members() or []):
                tmgr.leave_team(m.get("window_id", ""))
        except Exception:
            pass
        tm_mod.TeamManager.reset_instance()
        ConversationService.get_instance()
