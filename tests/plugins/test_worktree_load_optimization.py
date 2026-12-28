# -*- coding: utf-8 -*-
"""worktree 页加载减负回归：首屏 git 探针两条 + meta 延迟回填。"""
import importlib
import inspect
from types import SimpleNamespace

import pytest


@pytest.fixture(scope="module")
def page_mod():
    return importlib.import_module("plugins.worktree-manager.ui.worktree_page")


@pytest.fixture(scope="module")
def section_mod(page_mod):
    return importlib.import_module("plugins.worktree-manager.ui.worktree_section")


def _repo_info(tmp_path):
    from plugins.foundation.utils.git_worktree import GitRepoInfo, WorktreeInfo

    main = WorktreeInfo(path=str(tmp_path / "repo"), branch="main", is_main=True, is_current=True)
    wt = WorktreeInfo(path=str(tmp_path / "repo-wt"), branch="feat", is_main=False, is_current=False)
    return GitRepoInfo(root=main.path, is_worktree=False, worktrees=[main, wt], current_branch="main")


def test_list_local_branches_single_git_spawn(section_mod, monkeypatch):
    """一次 git for-each-ref 拿到当前分支与本地分支列表"""
    calls = []

    class _R:
        returncode = 0
        stdout = "  dev\n* main\n  feature\n"

    def fake_git(args, cwd, timeout=10):
        calls.append(list(args))
        return _R()

    monkeypatch.setattr(section_mod, "_git", fake_git)
    assert section_mod.list_local_branches("/repo") == ["main", "dev", "feature"]
    assert len(calls) == 1, f"应只起一次 git 子进程: {calls}"
    assert calls[0] == ["for-each-ref", "--format=%(HEAD) %(refname:lstrip=2)", "refs/heads/"]


def test_list_local_branches_detached_head(section_mod, monkeypatch):
    """detached HEAD（无 * 行）仍返回分支列表，不崩溃"""

    class _R:
        returncode = 0
        stdout = "  main\n  dev\n"

    monkeypatch.setattr(section_mod, "_git", lambda args, cwd, timeout=10: _R())
    assert section_mod.list_local_branches("/repo") == ["main", "dev"]


def test_page_load_job_skips_meta_on_first_paint(page_mod, monkeypatch, tmp_path, qapp):
    """首屏 _PageLoadJob 只跑 info + branches 两路，不再同步读 meta"""
    info = _repo_info(tmp_path)
    seen = []

    monkeypatch.setattr(
        page_mod.GitWorktreeDetector,
        "get_repo_info",
        staticmethod(lambda wd: (seen.append("info"), info)[1]),
    )
    monkeypatch.setattr(
        page_mod, "list_local_branches", lambda wd: (seen.append("branches"), ["main", "feat"])[1]
    )
    monkeypatch.setattr(
        page_mod, "read_all_worktree_meta", lambda wd: (seen.append("meta"), ({}, {}))[1]
    )
    signals = page_mod._PageLoadSignals()
    captured = []
    signals.finished.connect(lambda p: captured.append(p))
    page_mod._PageLoadJob(str(tmp_path / "repo"), signals).run()

    assert set(seen) == {"info", "branches"}, f"首屏不应再调度 meta: {seen}"
    payload = captured[0]
    assert payload["ok"] is True
    assert payload["branches"] == ["main", "feat"]
    assert not hasattr(payload["info"].worktrees[1], "description")


def test_meta_job_emits_descriptions(page_mod, monkeypatch, qapp):
    monkeypatch.setattr(
        page_mod, "read_all_worktree_meta", lambda root: ({"repo-wt": "说明"}, {"repo-wt": "ai"})
    )
    signals = page_mod._MetaLoadSignals()
    captured = []
    signals.finished.connect(lambda p: captured.append(p))
    page_mod._MetaLoadJob("/repo", signals).run()
    assert captured == [({"repo-wt": "说明"}, {"repo-wt": "ai"})]


def test_apply_worktree_meta_repopulates_once(section_mod):
    wt_main = SimpleNamespace(path="/r/repo", is_main=True)
    wt = SimpleNamespace(path="/r/repo-wt", is_main=False)
    fake = SimpleNamespace(
        _repo_info=SimpleNamespace(worktrees=[wt_main, wt]),
        repopulate_calls=0,
    )

    def _pop():
        fake.repopulate_calls += 1

    fake._populate_rows = _pop
    section_mod.WorktreeSectionWidget.apply_worktree_meta(
        fake, {"repo-wt": "AI 说明"}, {"repo-wt": "ai"}
    )
    assert wt.description == "AI 说明"
    assert wt.creator == "ai"
    assert fake.repopulate_calls == 1
    # 同数据重复回填不重建（避免无意义行重建）
    section_mod.WorktreeSectionWidget.apply_worktree_meta(
        fake, {"repo-wt": "AI 说明"}, {"repo-wt": "ai"}
    )
    assert fake.repopulate_calls == 1


def test_on_meta_loaded_applies_only_current_request(page_mod):
    class _Section:
        def __init__(self):
            self.applied = []

        def apply_worktree_meta(self, descriptions, creators):
            self.applied.append((descriptions, creators))

    page = SimpleNamespace(_request_id=5, _section=_Section())
    page_mod.SystemWorktreePage._on_meta_loaded(page, 5, ({"repo-wt": "d"}, {"repo-wt": "ai"}))
    assert page._section.applied == [({"repo-wt": "d"}, {"repo-wt": "ai"})]
    # 过期请求（已切项目/工作目录）不得回填到当前 section
    page_mod.SystemWorktreePage._on_meta_loaded(page, 4, ({"repo-wt": "old"}, {}))
    assert len(page._section.applied) == 1


def test_repo_probed_schedules_meta_after_mount(page_mod):
    src = inspect.getsource(page_mod.SystemWorktreePage._on_repo_probed)
    assert "QTimer.singleShot(0" in src
    assert "_schedule_meta_load" in src
    assert "read_all_worktree_meta" not in src


def test_workdir_actions_follow_directory_and_git_probe(page_mod, qtbot, tmp_path, monkeypatch):
    from unittest.mock import Mock

    opener, copy, feedback = Mock(return_value=True), Mock(return_value=True), Mock()
    caps = {"file.open": {"open": opener}, "ui.clipboard.write": copy}
    monkeypatch.setattr(page_mod, "_caps", caps.get)
    monkeypatch.setattr(page_mod, "_show_infobar", feedback)
    card = page_mod.WorkdirCard("", None)
    qtbot.addWidget(card)
    card.show()
    assert card._open_dir.isHidden() and card._copy_dir.isHidden()
    assert card._git_tag.isHidden() and card._turns.isHidden()
    card.set_workdir(str(tmp_path))
    card.set_is_git(True)
    assert card._turns.isVisible()
    folder = tmp_path / "第二个 工作区"
    folder.mkdir()
    card.set_workdir(str(folder))
    assert card._turns.isHidden() and card._git_tag.isHidden()
    card.set_is_git(False)
    assert card._git_tag.isVisible()
    assert card._open_dir.isVisible() and card._copy_dir.isVisible()
    assert str(folder) in card._copy_dir.toolTip()
    card._open_dir.click()
    card._copy_dir.click()
    opener.assert_called_once_with(str(folder))
    copy.assert_called_once_with(str(folder))
    assert "已复制" in feedback.call_args.args[1]
    folder.rmdir()
    card._open_dir.click()
    assert "不存在" in feedback.call_args.args[1] and opener.call_count == 1
    caps.clear()
    card.set_workdir(str(tmp_path))
    card._open_dir.click()
    assert "无法打开" in feedback.call_args.args[1]
    card._copy_dir.click()
    assert "复制失败" in feedback.call_args.args[1]
    card.set_workdir("")
    assert card._git_tag.isHidden() and card._copy_dir.isHidden()


def test_delete_protects_local_changes_and_unmerged_commits(section_mod, tmp_path):
    import shutil
    import subprocess

    if not shutil.which("git"):
        pytest.skip("需要本地 Git")
    repo = tmp_path / "worktrees" / "repo"
    repo.mkdir(parents=True)
    child = repo / ".worktrees" / "trial"

    def git(directory, *args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
             "-c", "commit.gpgsign=false", *args], cwd=directory, text=True,
        ).strip()

    git(repo, "init", "-b", "main")
    git(repo, "commit", "--allow-empty", "-m", "initial")
    section_mod._create_worktree_job(str(repo), "trial", str(child), "main")
    (child / "note").write_bytes(b"keep")
    with pytest.raises(RuntimeError, match="未提交"):
        section_mod._delete_worktree_job(str(child), "trial")
    assert (child / "note").read_bytes() == b"keep"
    git(child, "add", "note")
    git(child, "commit", "-m", "pending")
    assert section_mod._delete_worktree_job(str(child), "trial")
    assert not child.exists() and git(repo, "show", "trial:note") == "keep"
    section_mod._create_worktree_job(str(repo), "merged", str(child), "main")
    assert section_mod._delete_worktree_job(str(child), "merged")
    assert git(repo, "branch", "--list", "merged") == ""
