# -*- coding: utf-8 -*-
"""回归：/team --load 开新团队必须重置 team_workdir 为源标签页工作目录。

根因：team_workdir 与 team_project 同为 team.json 顶层持久化字段，
用户切换工作目录 / git worktree 时由 set_team_workdir 写入。
_handle_team_load 开新团队时只重置了 team_project（commit fddca28e），
遗漏了 team_workdir，导致下次开新团队沿用上次构建残留的旧工作目录，
新成员窗口左上角分支标签显示旧工作目录（其他项目 / worktree）的分支，
而非当前团队项目。

修复：在 _handle_team_load 重置 team_project 处对称重置 team_workdir 为
源标签页当前工作目录（self._resolve_project_workdir()）。

覆盖实际传入的 run_id、普通或临时目录来源和持久化旧数据的隔离。
"""

from unittest.mock import Mock

from tests.core._team_window import install_template, mock_confirmation, team_window


class TestTeamWorkdirResetOnLoad:
    """回归：/team --load 开新团队须重置 team_workdir，避免沿用残留旧工作目录。"""

    def test_team_load_calls_set_team_workdir(self, monkeypatch):
        """临时会话没有项目目录，也须按新 run 显式写空值。"""
        manager = Mock()
        manager.start_team_run.return_value = "new-run"
        install_template(monkeypatch, "build")
        win = team_window(monkeypatch, manager)
        win._is_temp_scope = True
        win._handle_team_load("demo", confirmed_roles=("build",))
        win._resolve_project_workdir.assert_not_called()
        manager.set_team_workdir.assert_called_once_with("", run_id="new-run")

    def test_team_load_reads_source_workdir(self, monkeypatch, tmp_path):
        """成员创建之前，团队须拿到源标签页当前解析的工作目录。"""
        manager = Mock()
        manager.start_team_run.return_value = "new-run"
        install_template(monkeypatch, "build")
        win = team_window(monkeypatch, manager)
        win._resolve_project_workdir.return_value = str(tmp_path)
        def create(*args, **kwargs):
            manager.set_team_workdir.assert_called_once_with(str(tmp_path), run_id=kwargs["run_id"])
            return Mock(session_id="created")
        win.backend.create_team_member.side_effect = create
        win._handle_team_load("demo", confirmed_roles=("build",))
        win._resolve_project_workdir.assert_called_once_with()
        win.backend.create_team_member.assert_called_once()
        manager.set_team_workdir.assert_called_once_with(str(tmp_path), run_id="new-run")

    def test_residual_team_workdir_reset_on_load(self, fresh_tm, monkeypatch):
        """真实 team.json 按同一新 run 写入项目和工作目录，旧团队顶层信息保持原样。"""
        fresh_tm.set_team_workdir("D:/stale/old-worktree")
        fresh_tm.set_team_project("旧项目")
        install_template(monkeypatch, "build")
        mock_confirmation(monkeypatch, accept=True)
        win = team_window(monkeypatch, fresh_tm)
        win._handle_team_load("demo")

        win.backend.create_team_member.assert_called_once()
        run_id = win.backend.create_team_member.call_args.kwargs["run_id"]
        assert run_id and run_id == fresh_tm.get_team_run_id()
        team_data = fresh_tm._read_json(fresh_tm._team_file(fresh_tm.DEFAULT_TEAM))
        assert team_data["workdirs_by_run_id"][run_id] == "D:/work/DriFox"
        assert team_data["projects_by_run_id"][run_id] == "项目A"
        assert team_data["workdir"] == "D:/stale/old-worktree"
        assert fresh_tm.get_team_project() == "旧项目"
