"""用临时仓库验证工作树创建、状态解析、当前目录与分支。"""

import importlib
import os
import shutil
import subprocess

import pytest

from plugins.assistant_hub.hooks.project_notes import _parse_branch_header
from plugins.foundation.utils.git_worktree import GitWorktreeDetector, _finish_worktree


@pytest.fixture(scope="module")
def create():
    return importlib.import_module("plugins.worktree-manager.ui.worktree_section")._create_worktree_job


@pytest.fixture
def git_repo(tmp_path, monkeypatch):
    if not shutil.which("git"):
        pytest.skip("当前环境没有 Git")
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("LC_ALL", "C")
    root = tmp_path / "项目 repo"
    root.mkdir()

    def git(*args, cwd=root):
        r = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15
        )
        assert r.returncode == 0, f"git {args} failed: {r.stderr}"
        return r.stdout.strip()

    git("init")
    git("symbolic-ref", "HEAD", "refs/heads/main")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "tester")
    git("commit", "--allow-empty", "-m", "init")
    return root, git


class TestCreateWorktree:
    @pytest.mark.parametrize("branch", ["feat-x", "feat/z"])
    def test_create_and_reopen_keeps_changes(self, git_repo, create, branch):
        root, git = git_repo
        target = root / ".worktrees" / branch.replace("/", "-")
        args = (str(root), branch, str(target), "main")
        assert create(*args, "新建说明") == (str(target), True)
        key = f"worktree.{target.name}"
        assert git("config", f"{key}.creator") == "human"
        assert git("config", f"{key}.description") == "新建说明"
        git("config", f"{key}.creator", "ai")
        assert git("symbolic-ref", "--short", "HEAD", cwd=target) == branch
        draft = target / "草稿.txt"
        draft.write_bytes(b"unsaved")
        assert create(*args, "替换说明") == (str(target), False)
        assert git("config", f"{key}.creator") == "ai"
        assert git("config", f"{key}.description") == "新建说明"
        assert draft.read_bytes() == b"unsaved"
        assert git("worktree", "list", "--porcelain").count("worktree ") == 2

    def test_existing_branch_reused(self, git_repo, create):
        root, git = git_repo
        git("branch", "dev2")
        before = git("rev-parse", "refs/heads/dev2")
        git("commit", "--allow-empty", "-m", "next")
        target = root / ".worktrees" / "dev2"
        assert create(str(root), "dev2", str(target), "main") == (str(target), True)
        assert git("rev-parse", "HEAD", cwd=target) == before
        assert git("rev-parse", "HEAD") != before

    def test_same_directory_different_branch_is_not_reused(self, git_repo, create):
        root, git = git_repo
        target = root / ".worktrees" / "feat-x"
        create(str(root), "feat/x", str(target), "main")
        with pytest.raises(RuntimeError):
            create(str(root), "feat-x", str(target), "main")
        assert git("symbolic-ref", "--short", "HEAD", cwd=target) == "feat/x"
        assert not git("branch", "--list", "feat-x")

    def test_foreign_checkout_is_not_reused(self, git_repo, create):
        root, git = git_repo
        other = root.parent / "other"
        git("clone", "--local", str(root), str(other))
        target = root / ".worktrees" / "feat"
        git("worktree", "add", "-b", "feat", str(target), cwd=other)
        with pytest.raises(RuntimeError):
            create(str(root), "feat", str(target), "main")
        assert "branch refs/heads/feat" not in git("worktree", "list", "--porcelain")
        assert not git("branch", "--list", "feat")


class TestParseBranchHeader:
    def test_plain(self):
        out = _parse_branch_header("## dev")
        assert out["branch"] == "dev"
        assert out["ahead"] == 0 and out["behind"] == 0

    def test_upstream(self):
        out = _parse_branch_header("## dev...origin/dev")
        assert out["branch"] == "dev"

    def test_ahead_only(self):
        out = _parse_branch_header("## dev...origin/dev [ahead 2]")
        assert out["ahead"] == 2 and out["behind"] == 0

    def test_behind_only(self):
        """历史缺陷：单独 [behind N] 形态丢失 behind"""
        out = _parse_branch_header("## dev...origin/dev [behind 3]")
        assert out["behind"] == 3 and out["ahead"] == 0

    def test_ahead_and_behind(self):
        out = _parse_branch_header("## dev...origin/dev [ahead 1, behind 2]")
        assert out["ahead"] == 1 and out["behind"] == 2

    def test_dotted_branch(self):
        """历史缺陷：点号分支名被截断为 release/1"""
        out = _parse_branch_header("## release/1.2.3...origin/release/1.2.3")
        assert out["branch"] == "release/1.2.3"

    def test_no_commits(self):
        """历史缺陷：空仓库头行未处理，branch 解析为 'No'"""
        out = _parse_branch_header("## No commits yet on main")
        assert out["branch"] == "main"

    def test_detached(self):
        out = _parse_branch_header("## HEAD (detached at abc1234)")
        assert out["is_detached"] is True
        assert "abc1234" in out["branch"]

    def test_real_detached(self, git_repo):
        _, git = git_repo
        git("checkout", "--detach")
        header = git("status", "--porcelain=v1", "--branch").splitlines()[0]
        assert _parse_branch_header(header)["is_detached"] is True


class TestListWorktrees:
    @pytest.mark.parametrize("with_counts", [False, True])
    def test_current_follows_working_directory(self, git_repo, with_counts):
        root, git = git_repo
        wt = root / ".worktrees" / "feat"
        git("worktree", "add", "-b", "feat", str(wt))
        subdir = wt / "src"
        subdir.mkdir()
        main = GitWorktreeDetector.get_repo_info(str(root), with_counts=with_counts)
        linked = GitWorktreeDetector.get_repo_info(str(subdir), with_counts=with_counts)
        assert main is not None and linked is not None
        assert linked.is_worktree and linked.current_branch == "feat"
        assert [(w.branch, w.is_main, w.is_current) for w in linked.worktrees] == [
            ("main", True, False),
            ("feat", False, True),
        ]
        assert [w.branch for w in main.worktrees if w.is_current] == ["main"]
        assert [w.branch for w in linked.worktrees if not w.is_current] == ["main"]

    @pytest.mark.parametrize("with_counts", [False, True])
    @pytest.mark.parametrize("mode", ["removed", "missing_link", "locked"])
    def test_prunable_is_distinct_from_bare(self, git_repo, with_counts, mode):
        root, git = git_repo
        wt = root / ".worktrees" / "gone"
        git("worktree", "add", "-b", "gone", str(wt))
        if mode == "locked":
            git("worktree", "lock", str(wt))
        if mode == "missing_link":
            (wt / ".git").unlink()
        else:
            shutil.rmtree(wt)
        porcelain = git("worktree", "list", "--porcelain")
        rows = GitWorktreeDetector.list_worktrees(str(root), with_counts=with_counts)
        gone = next(w for w in rows if w.branch == "gone")
        assert not gone.is_bare
        assert gone.is_prunable == ("\nprunable" in porcelain)

    def test_bare_repository(self, git_repo):
        root, git = git_repo
        bare = root.parent / "bare.git"
        git("clone", "--bare", "--local", str(root), str(bare))
        rows = GitWorktreeDetector.list_worktrees(str(bare))
        assert len(rows) == 1
        assert rows[0].is_main and rows[0].is_bare and not rows[0].is_prunable

    def test_first_block_is_current_by_default(self):
        rows = []
        _finish_worktree(rows, {"path": "/main", "branch": "refs/heads/main"})
        _finish_worktree(rows, {"path": "/wt", "branch": "refs/heads/feat"})
        assert [(w.is_main, w.is_current) for w in rows] == [(True, True), (False, False)]
