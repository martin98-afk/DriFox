# -*- coding: utf-8 -*-
"""team_manage leader 门禁测试（#4/#10 review 设计：用例 10-14）。

remove 与群发仅 leader；leave 后 leader 自动接任（joined_at 最早存活）。
"""

import tempfile
from pathlib import Path

import pytest


@pytest.fixture()
def team_env(monkeypatch):
    tmp = Path(tempfile.mkdtemp(prefix="drifox_gate_test_"))
    from plugins.tool_backend.team import team_manager as tmm

    monkeypatch.setattr(tmm.TeamManager, "_get_teams_dir", staticmethod(lambda: tmp))
    tmm.TeamManager.reset_instance()

    from plugins.tool_backend.capabilities.facets import build_facet
    import drifox_zero.sdk as sdk

    def fake_caps_for(cap_id, plugin="", surface=""):
        if cap_id in ("team.read", "team.send", "team.manage"):
            return build_facet(cap_id)
        return None

    monkeypatch.setattr(sdk, "caps_for", fake_caps_for)

    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "team_tools_gate",
        str(Path(__file__).resolve().parent.parent.parent / "plugins" / "system-team" / "tools" / "team_tools.py"),
    )
    tt = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tt)

    # 标准团队：win_90=leader（最早），win_91=build，win_92=review
    tm = tmm.TeamManager.get_instance()
    run_id = tm.start_team_run(force=True)
    tm.join_team("win_90", "leader", run_id=run_id, team_label="g")
    tm.join_team("win_91", "build", run_id=run_id, team_label="g")
    tm.join_team("win_92", "review", run_id=run_id, team_label="g")
    tm.remove_member  # noqa: B018  (存在性自检)
    with_team_leader(tm)

    yield {"tt": tt, "tm": tm, "run_id": run_id}

    tmm.TeamManager.reset_instance()


def with_team_leader(tm):
    """把 win_90 标为 leader（模拟 team_manage(action=create) 的登记）。"""
    with tm._data_lock:
        data = tm._get_team_data(tm.DEFAULT_TEAM)
        data["leader_window_id"] = "win_90"
        tm._save_team_data(tm.DEFAULT_TEAM)


def test_remove_allowed_for_non_leader(team_env):
    """remove 已不再做 leader 门禁：任意成员均可移除其他成员。"""
    tt, tm = team_env["tt"], team_env["tm"]
    r = tt._team_manage_impl({"team_window_id": "win_91", "team_agent_name": "build"}, action="remove", agent_name="review")
    assert r.success
    assert "review" in r.content
    assert "win_92" not in {m["window_id"] for m in tm.get_members()}


def test_broadcast_allowed_for_any_member(team_env):
    """群发已放开（不限 leader）：成员窗口群发成功，发件人=调用窗口。"""
    tt, tm = team_env["tt"], team_env["tm"]
    r = tt._team_send_message(
        {"team_window_id": "win_91", "team_agent_name": "build"},
        ["review@win_92"],
        "群发尝试",
    )
    assert r.success
    assert "群发完成：成功 1 封" in r.content
    mails = tm.get_mailbox_mails("win_92")
    assert mails and mails[0]["from_window"] == "win_91"

def test_remove_no_longer_leader_gated(team_env):
    """remove 的 leader 门禁已完全去掉：非 leader 窗口可直接移除成员。"""
    tt = team_env["tt"]
    r = tt._team_manage_impl(
        {"team_window_id": "win_91", "team_agent_name": "build"}, action="remove", agent_name="review"
    )
    assert r.success
    assert "lead" not in (r.error or "")


def test_remove_same_name_members_all(team_env):
    tt, tm = team_env["tt"], team_env["tm"]
    tm.join_team("win_93", "build", run_id=team_env["run_id"], team_label="g")
    r = tt._team_manage_impl({"team_window_id": "win_90", "team_agent_name": "leader"}, action="remove", agent_name="build")
    assert r.success
    assert "2" in r.content
    remaining = {m["window_id"] for m in tm.get_members()}
    assert "win_91" not in remaining and "win_93" not in remaining


def test_remove_allowed_when_no_leader_registered(team_env):
    """未登记 leader 的团队（预置模板/join 路径建团）：remove 不设卡，直接放行。

    这种团队此前被「未登记 leader → 已拒绝」整条卡死，管理操作全部无法执行。
    """
    tt, tm = team_env["tt"], team_env["tm"]
    with tm._data_lock:
        data = tm._get_team_data(tm.DEFAULT_TEAM)
        data["leader_window_id"] = ""
        tm._save_team_data(tm.DEFAULT_TEAM)
    r = tt._team_manage_impl(
        {"team_window_id": "win_91", "team_agent_name": "build"}, action="remove", agent_name="review"
    )
    assert r.success
    assert "review" in r.content


def test_remove_cannot_remove_self(team_env):
    tt = team_env["tt"]
    r = tt._team_manage_impl({"team_window_id": "win_90", "team_agent_name": "leader"}, action="remove", agent_name="leader")
    assert not r.success
    assert "不能移除自己" in r.error


def test_leader_leave_succession_to_earliest_survivor(team_env):
    tt, tm = team_env["tt"], team_env["tm"]
    r = tt._team_manage_impl({"team_window_id": "win_90", "team_agent_name": "leader"}, action="leave")
    assert r.success
    # 存活成员 joined_at 最早的是 win_91（build）
    assert tm.get_leader_window_id() == "win_91"
    assert tm.is_team_member("win_91")


def test_last_member_leave_clears_team(team_env):
    tt, tm = team_env["tt"], team_env["tm"]
    tm.remove_member(window_id="win_91")
    tm.remove_member(window_id="win_92")
    r = tt._team_manage_impl({"team_window_id": "win_90", "team_agent_name": "leader"}, action="leave")
    assert r.success
    assert tm.get_leader_window_id() == ""
    assert tm.get_members() == []


def test_duplicate_team_names_require_run_and_local_remove_stays_scoped(team_env):
    tt, tm = team_env["tt"], team_env["tm"]
    tm.join_team("other", "build", run_id="other-run", team_label="g")
    external = {"team_window_id": "outside"}
    for action in ("add", "remove"):
        result = tt._team_manage_impl(external, action=action, agent_name="build", team_name="g")
        assert not result.success and "run:other-run" in result.error
    assert tm.is_team_member("other") and tm.is_team_member("win_91")
    result = tt._team_manage_impl({"team_window_id": "win_90"}, action="remove", agent_name="build")
    assert result.success and tm.is_team_member("other") and not tm.is_team_member("win_91")
    result = tt._team_manage_impl(external, action="remove", agent_name="build", team_name="run:other-run")
    assert result.success and not tm.is_team_member("other")


def test_leader_succession_never_crosses_runs(team_env):
    tm = team_env["tm"]
    tm.join_team("second", "leader", run_id="b")
    tm.join_team("worker", "build", run_id="b")
    tm.set_leader_window_id("second")
    tm.leave_team("win_90")
    assert tm.get_leader_window_id(run_id=team_env["run_id"]) == "win_91"
    assert tm.get_leader_window_id(run_id="b") == "second"
    tm.leave_team("second")
    assert tm.get_leader_window_id(run_id="b") == "worker"
    tm.link_origin("b", "source", "研发")
    mail = tm.send_task("outside", "user", "build@worker", "接任后派单", to_run_id="b", origin_session="source")
    tm.mark_mail_done(mail, "worker", "已处理")
    assert tm.origin_runs("source")["b"]["reply"] == "已处理"
    tm.leave_team("worker")
    assert not tm.get_leader_window_id(run_id="b")
    assert tm.get_leader_window_id(run_id=team_env["run_id"]) == "win_91"



def test_restored_acting_leader_survives_other_team_entry(team_env):
    tm = team_env["tm"]
    original_run = team_env["run_id"]
    # 模拟 leader 已离队、冷恢复后只剩不同角色的成员。
    tm.leave_team("win_90")
    tm.set_leader_window_id("win_91")
    tm.join_team("second-team-leader", "leader", run_id="second-run")
    tm.set_leader_window_id("second-team-leader")
    assert tm.get_leader_window_id(run_id=original_run) == "win_91"
    assert tm.get_leader_window_id(run_id="second-run") == "second-team-leader"
    # 显式同 run 交接后，旧接任者不能继续持有该 run 的队长身份。
    tm.set_leader_window_id("win_92")
    tm.set_leader_window_id("second-team-leader")
    assert tm.get_leader_window_id(run_id=original_run) == "win_92"
    assert [m["window_id"] for m in tm.get_members(run_id=original_run) if m.get("acting_leader")] == ["win_92"]
