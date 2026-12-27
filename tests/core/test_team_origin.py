from plugins.tool_runtime.team.team_manager import TeamManager


def test_leader_result_stays_with_source_session(tmp_path, monkeypatch):
    monkeypatch.setattr(TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
    manager = TeamManager()
    manager.join_team("leader1", "leader", run_id="one")
    manager.join_team("leader2", "leader", run_id="two")
    manager.link_origin("one", "first", "研发")
    manager.link_origin("two", "second", "研发")
    manager.link_origin("one", "second", "不能改绑")
    assert manager.origin_session("one") == "first"
    assert (
        manager.send_task("caller", "user", "leader@leader2", "wrong", to_run_id="one", origin_session="first") is None
    )
    mail = manager.send_task("caller", "user", "leader@leader1", "任务", to_run_id="one", origin_session="first")
    manager.mark_mail_done(mail, "leader1", "完成")
    manager.mark_mail_done(mail, "leader1", "重复回调")
    unrelated = manager.send_task("caller", "user", "leader@leader1", "另一个会话", origin_session="second")
    manager.mark_mail_done(unrelated, "leader1", "不可见")
    restored = TeamManager()
    assert restored.origin_runs("first")["one"]["reply"] == "完成"
    assert "reply" not in restored.origin_runs("second")["two"]
    assert not restored.origin_runs("")


def test_new_round_keeps_only_matching_members_and_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
    manager = TeamManager()
    for run in ("a", "b"):
        manager.join_team(run, "leader", run_id=run, team_label="研发")
        manager.set_team_workdir("/" + run, run_id=run)
        manager.link_origin(run, "source-" + run, "研发")
        manager.send_task("user", "user", "leader@" + run, "旧任务", to_run_id=run)
    assert not manager.advance_run("a", ["a", "b"])
    new = manager.advance_run("a", ["a"])
    assert new and new != "a"
    assert manager.get_member_run_id("a") == new
    assert manager.get_team_workdir(new) == "/a"
    assert manager.origin_session(new) == "source-a"
    assert not manager.get_pending_tasks("a")
    assert manager.get_member_run_id("b") == "b"
    assert manager.get_pending_tasks("b")[0]["body"] == "旧任务"
