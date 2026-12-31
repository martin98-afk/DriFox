"""多团队列表需从同一次成员快照、各自的模板取角色信息。"""

import json
from collections import Counter
from importlib import import_module
from types import SimpleNamespace

import pytest

from plugins.tool_backend.team.team_manager import TeamManager


@pytest.mark.parametrize("caller", ["one", "two", "origin"])
def test_member_listing_resolves_same_role_in_each_team(tmp_path, monkeypatch, caller):
    api = import_module("plugins.system-team.tools.team_tools")
    monkeypatch.setattr(TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
    tm = TeamManager()
    monkeypatch.setattr(api, "_get_team_manager", lambda: tm)
    monkeypatch.setattr(api, "_team_pending_window_snapshot", lambda sid: [])
    for run, description in (("one", "数据库迁移"), ("two", "页面交互")):
        tm.join_team(run, "build", run_id=run, team_label=run)
        tm.set_template_for_run_id({"agents": [{"agent_name": "build", "description": description}]}, run)

    content = api._team_manage_impl({"team_window_id": caller}, action="list").content
    assert content.count("数据库迁移") == content.count("页面交互") == 1
    assert content.index("build@one") < content.index("数据库迁移")
    assert content.index("build@two") < content.index("页面交互")
    if caller == "origin":
        assert "其他团队" not in content
    else:
        assert content.startswith(f"团队「{caller}」")


def test_member_listing_reads_one_snapshot_and_deduplicates_roles(tmp_path, monkeypatch):
    api = import_module("plugins.system-team.tools.team_tools")
    monkeypatch.setattr(TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
    tm = TeamManager()
    monkeypatch.setattr(api, "_get_team_manager", lambda: tm)
    monkeypatch.setattr(api, "_team_pending_window_snapshot", lambda sid: [])
    reads = Counter()
    for i in range(8):
        tm.join_team(f"session{i}", "build", run_id="team", team_label="团队")

    def members():
        reads["members"] += 1
        return TeamManager.get_members(tm)

    def capability(role):
        reads[role] += 1
        return {"can_write": reads[role] == 1}

    monkeypatch.setattr(tm, "get_members", members)
    monkeypatch.setattr(tm, "get_member_capability", capability)
    first, second = [api._team_manage_impl({"team_window_id": "origin"}, action="list").content for _ in range(2)]
    assert reads == {"members": 2, "build": 2}
    assert first.count("写✓") == second.count("写✗") == 8


@pytest.mark.parametrize(
    ("tool", "kwargs", "capability"),
    [
        ("_team_manage_impl", {"action": "list"}, "team.read"),
        ("_team_manage_impl", {"action": "add", "agent_name": "build"}, "team.read"),
        ("_team_manage_impl", {"action": "remove", "agent_name": "build"}, "team.read"),
        ("_team_send_impl", {"to_agent": "build", "message": "msg"}, "team.read"),
        ("_team_task_impl", {"action": "list"}, "team.read"),
        ("_team_task_impl", {"action": "read_mail", "task_id": "mail_123"}, "team.read"),
        ("_team_task_impl", {"action": "claim", "task_id": "T-001"}, "team.manage"),
    ],
)
def test_team_tools_report_missing_service(monkeypatch, tool, kwargs, capability):
    api = import_module("plugins.system-team.tools.team_tools")
    monkeypatch.setattr(api, "_get_team_manager", lambda: None)
    monkeypatch.setattr(api, "_get_team_manage", lambda: None if capability == "team.manage" else object())
    result = getattr(api, tool)({"team_window_id": "origin"}, **kwargs)
    assert not result.success and capability in result.error


@pytest.mark.parametrize("failure", ["agent", "rejection", "provider", "shape"])
def test_add_member_failures_are_valid_json(monkeypatch, failure):
    from drifox_zero import sdk

    api = import_module("plugins.system-team.tools.team_tools")
    team = SimpleNamespace(is_team_member=lambda wid: True, get_member_run_id=lambda wid: "r")
    monkeypatch.setattr(api, "_get_team_manager", lambda: team)
    detail = '名称 "例子"\n下一行'

    def spawn(*args, **kwargs):
        if failure == "rejection":
            return {"submitted": False, "error": detail}
        if failure == "provider":
            raise ValueError(detail)
        return ["invalid"]

    caps: dict[str, object] = {"team.spawn": {"spawn_members": spawn}}
    if failure == "agent":
        caps["agent.read"] = SimpleNamespace(list_agents=lambda **kwargs: [])
    monkeypatch.setattr(sdk, "caps_for", caps.get)
    result = api._team_manage_impl({"team_window_id": "origin"}, action="add", agent_name=detail)
    assert not result.success
    receipt = json.loads(result.error)
    assert receipt["submitted"] is False
    if failure != "shape":
        assert detail in receipt["error"]
