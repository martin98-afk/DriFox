"""项目抽屉分支菜单：本地分支与工作树共用列表。"""

import shutil
import subprocess
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QWidget

from tools.eol_guard import write_text_keep_eol

menu_mod = import_module("plugins.worktree-manager.ui.branch_menu")
section = import_module("plugins.worktree-manager.ui.worktree_section")


@pytest.fixture
def repo(tmp_path):
    if not shutil.which("git"):
        pytest.skip("需要 Git")

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false", *args],
            cwd=tmp_path,
            text=True,
        ).strip()

    git("init", "-q", "-b", "main")
    git("commit", "-q", "--allow-empty", "-m", "init")
    git("branch", "feature/free")
    git("branch", "topic")
    git("worktree", "add", "-q", str(tmp_path / ".worktrees" / "topic"), "topic")
    return git


def _host(root, *extra):
    return SimpleNamespace(
        _current_project="demo",
        _resolve_project_workdir=lambda: str(root),
        _switch_to_worktree=Mock(),
        _replace_additional_workspace=Mock(),
        backend=SimpleNamespace(memory_manager=SimpleNamespace(additional_workspaces=lambda *_: list(map(str, extra)))),
    )


@pytest.fixture
def open_menu(qtbot):
    # 菜单关闭时会自行销毁，由 qtbot 回收它的宿主，避免重复 close。
    anchor = QWidget()
    qtbot.addWidget(anchor)

    def open_for(host):
        menu = menu_mod.WorktreeMenu(anchor, host)
        menu.open()
        return menu

    return open_for


def _names(menu):
    return [menu.list.item(i).text() for i in range(menu.list.count())]


def test_search_and_switch_local_branch(qtbot, open_menu, repo, tmp_path, monkeypatch):
    """后台补齐分支后保留搜索词，回车就地切换，重开显示新的勾选项。"""
    host = _host(tmp_path)
    notices = Mock()
    changed = Mock()
    monkeypatch.setattr(section, "_show_infobar", notices)
    monkeypatch.setattr(menu_mod, "_notify_worktree_changed", changed)
    menu = open_menu(host)
    menu.search.setText("FREE")
    qtbot.waitUntil(lambda: menu.list.count() == 3, timeout=3000)
    assert _names(menu) == ["main", "topic", "feature/free"]
    assert menu.list.item(0).data(menu_mod._CHECK_ROLE)
    assert menu.list.item(1).data(Qt.ItemDataRole.UserRole) == str(tmp_path / ".worktrees" / "topic")
    assert menu.list.currentItem().text() == "feature/free"
    assert menu.list.item(0).isHidden() and menu.list.item(1).isHidden()
    assert repo("branch", "--show-current") == "main"
    menu.search.returnPressed.emit()
    qtbot.waitUntil(lambda: notices.called, timeout=3000)
    assert notices.call_args.kwargs["success"]
    assert repo("branch", "--show-current") == "feature/free"
    changed.assert_called_once()
    host._switch_to_worktree.assert_not_called()
    host._replace_additional_workspace.assert_not_called()

    reopened = open_menu(host)
    qtbot.waitUntil(lambda: reopened.list.count() == 3, timeout=3000)
    assert _names(reopened) == ["feature/free", "topic", "main"]
    assert reopened.list.currentItem().data(menu_mod._CHECK_ROLE)


@pytest.mark.parametrize("confirm", [False, True], ids=["enter-cancel", "button-create"])
def test_unmatched_branch_prefills_worktree(qtbot, open_menu, repo, tmp_path, monkeypatch, confirm):
    """搜索无结果时沿用分支名，在用户确认前不动仓库。"""
    from PyQt5.QtCore import QTimer

    from drifox_zero.sdk import SingleInputDialog

    host = QWidget()
    qtbot.addWidget(host)
    host.resize(900, 600)
    host.show()
    host._current_project = "demo"
    host._resolve_project_workdir = lambda: str(tmp_path)
    host._switch_to_worktree = Mock()
    monkeypatch.setattr(section, "_show_infobar", Mock())
    monkeypatch.setattr(menu_mod, "_notify_worktree_changed", Mock())
    menu = open_menu(host)
    menu.search.setText("  feature/Review  ")
    qtbot.waitUntil(lambda: menu.list.count() == 3)
    assert menu._empty.isVisible() and "回车" in menu._empty.text()
    target = tmp_path / ".worktrees" / "feature-Review"
    seen = []

    def inspect():
        dialog = host.findChild(SingleInputDialog)
        if dialog and dialog.isVisible():
            seen.append((dialog.input.text(), target.exists()))
            if confirm:
                qtbot.keyClick(dialog.input, Qt.Key_Return)
            else:
                dialog.reject()

    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(inspect)
    timer.start(250)
    if confirm:
        qtbot.mouseClick(menu.new_worktree, Qt.LeftButton)
    else:
        qtbot.keyClick(menu.search, Qt.Key_Return)
    qtbot.waitUntil(lambda: bool(seen))
    assert seen == [("feature/Review", False)]
    qtbot.waitUntil(lambda: not menu_mod._PENDING_CREATES, timeout=5000)
    if confirm:
        host._switch_to_worktree.assert_called_once_with(str(target))
        assert repo("-C", str(target), "branch", "--show-current") == "feature/Review"
    else:
        host._switch_to_worktree.assert_not_called()
        assert not target.exists() and not repo("branch", "--list", "feature/Review")
    assert repo("branch", "--show-current") == "main"


def test_enter_while_branches_unavailable_does_not_create(qtbot, open_menu, repo, tmp_path, monkeypatch):
    jobs = []
    prompt = Mock()
    monkeypatch.setattr(menu_mod, "_prompt_new_worktree", prompt)
    monkeypatch.setattr(section, "_WORKTREE_POOL", SimpleNamespace(start=jobs.append))
    monkeypatch.setattr(section, "list_local_branches", lambda _: [])
    menu = open_menu(_host(tmp_path))
    menu.search.setText("feature/free")
    for pending in (True, False):
        if not pending:
            jobs[0].run()
        assert "回车" not in menu._empty.text()
        qtbot.keyClick(menu.search, Qt.Key_Return)
        assert menu.isVisible()
        prompt.assert_not_called()


def test_child_worktree_displays_local_branches_without_switching(qtbot, open_menu, repo, tmp_path, monkeypatch):
    host = _host(tmp_path / ".worktrees" / "topic")
    switch = Mock()
    monkeypatch.setattr(section, "_switch_branch_job", switch)
    menu = open_menu(host)
    qtbot.waitUntil(lambda: menu.list.count() == 3, timeout=3000)
    assert menu.list.currentItem().text() == "topic"
    menu.search.setText("free")
    item = menu.list.item(2)
    assert not item.isHidden() and "主仓库" in item.toolTip()
    assert not item.flags() & Qt.ItemFlag.ItemIsEnabled
    menu.search.returnPressed.emit()
    assert menu.isVisible()
    switch.assert_not_called()
    host._switch_to_worktree.assert_not_called()
    assert repo("branch", "--show-current") == "main"


def test_workspace_ignores_late_results_and_switches_only_selected_repo(open_menu, tmp_path, monkeypatch):
    root, extra = tmp_path / "main", tmp_path / "extra"
    root.mkdir()
    extra.mkdir()
    host = _host(root, extra)
    jobs = []
    monkeypatch.setattr(section, "_WORKTREE_POOL", SimpleNamespace(start=jobs.append))
    monkeypatch.setattr(
        menu_mod.GitWorktreeDetector,
        "get_repo_info",
        lambda path, **kw: SimpleNamespace(worktrees=[SimpleNamespace(path=path, branch="main", is_main=True)]),
    )
    monkeypatch.setattr(section, "list_local_branches", lambda path: ["main", "old" if path == str(root) else "new"])
    switch = Mock()
    monkeypatch.setattr(section, "_switch_branch_job", switch)
    monkeypatch.setattr(section, "_show_infobar", Mock())
    monkeypatch.setattr(menu_mod, "_notify_worktree_changed", Mock())
    menu = open_menu(host)
    menu._workspace.setCurrentIndex(1)
    jobs[1].run()
    jobs[0].run()
    assert _names(menu) == ["main", "new"]
    menu._choose(menu.list.item(1))
    jobs[2].run()
    switch.assert_called_once_with(str(extra), "new")
    host._switch_to_worktree.assert_not_called()
    host._replace_additional_workspace.assert_not_called()


def test_closed_menu_does_not_own_its_parent_or_callback(qapp, tmp_path):
    import gc
    from weakref import ref

    from PyQt5 import sip

    class Anchor(QWidget):
        def manage(self):
            pass

    anchor = Anchor()
    owner = ref(anchor)
    menu = menu_mod.WorktreeMenu(anchor, _host(tmp_path), on_manage=anchor.manage)
    menu.open()
    menu.close()
    # 在下一次事件循环处理 DeferredDelete 之前释放父控件。
    del anchor
    gc.collect()
    assert owner() is None
    assert sip.isdeleted(menu)


def test_deleted_menu_does_not_receive_pending_branches(open_menu, tmp_path, monkeypatch):
    from PyQt5 import sip

    jobs = []
    monkeypatch.setattr(section, "_WORKTREE_POOL", SimpleNamespace(start=jobs.append))
    monkeypatch.setattr(
        menu_mod.GitWorktreeDetector,
        "get_repo_info",
        lambda path, **kw: SimpleNamespace(worktrees=[SimpleNamespace(path=path, branch="main", is_main=True)]),
    )
    monkeypatch.setattr(section, "list_local_branches", lambda _: ["main", "late"])
    menu = open_menu(_host(tmp_path))
    assert len(jobs) == 1
    sip.delete(menu)
    assert jobs[0].signals.receivers(jobs[0].signals.finished) == 0
    jobs[0].run()


@pytest.mark.parametrize("fail", [False, True])
def test_finished_worktree_task_drops_delivery_after_signal_destruction(qapp, fail):
    from PyQt5 import sip

    def job():
        sip.delete(worker.signals)
        if fail:
            raise OSError("git failed")
        return ["main"]

    worker = section._WorktreeTaskWorker(job)
    worker.run()


def test_only_local_heads_when_detached_and_tag_has_same_name(repo, tmp_path):
    """分支和标签同名时不带 heads/ 前缀，也不混入 detached HEAD 的描述。"""
    repo("tag", "feature/free")
    repo("update-ref", "refs/remotes/origin/other", "HEAD")
    repo("switch", "-q", "--detach")
    assert section.list_local_branches(str(tmp_path)) == ["feature/free", "main", "topic"]


@pytest.mark.parametrize("removed", [False, True], ids=["dirty-conflict", "deleted-branch"])
def test_failed_switch_preserves_uncommitted_file(qtbot, open_menu, repo, tmp_path, monkeypatch, removed):
    """列表打开后分支被删除，也不能把同名文件当成 checkout 的路径。"""
    tracked = tmp_path / "example"
    write_text_keep_eol(tracked, "original")
    repo("add", "example")
    repo("commit", "-qm", "add example")
    write_text_keep_eol(tracked, "unsaved")
    if removed:
        repo("branch", "example")
    notices = Mock()
    monkeypatch.setattr(section, "_show_infobar", notices)
    changed = Mock()
    monkeypatch.setattr(menu_mod, "_notify_worktree_changed", changed)
    menu = open_menu(_host(tmp_path))
    target = "example" if removed else "feature/free"
    qtbot.waitUntil(lambda: target in _names(menu), timeout=3000)
    if removed:
        repo("branch", "-d", "example")
    menu._choose(menu.list.item(_names(menu).index(target)))
    qtbot.waitUntil(lambda: notices.called, timeout=3000)
    assert tracked.read_text() == "unsaved"
    assert repo("branch", "--show-current") == "main"
    assert not notices.call_args.kwargs["success"]
    changed.assert_not_called()
    assert not menu_mod._PENDING_SWITCHES


def test_switch_refreshes_draft_chip_before_first_message(qtbot, repo, tmp_path, monkeypatch):
    """首条消息前只有草稿窗口，菜单关闭后仍需刷新抽屉里的真实分支标签。"""
    from PyQt5.QtWidgets import QLabel

    service_mod = import_module("plugins.worktree-manager.ui.service")
    chip_mod = import_module("plugins.worktree-manager.ui.branch_chip")
    bridge = import_module("plugins.worktree-manager.ui.change_bridge").get_bridge()
    service = service_mod.WorktreeService()

    class DraftWindow(QWidget):
        _current_project = "demo"

        def __init__(self):
            super().__init__()
            self._project_avatar = QLabel(self)
            self._branch_widget = chip_mod.BranchChip("main", self, service)

        def _resolve_project_workdir(self):
            return str(tmp_path)

    host = DraftWindow()
    qtbot.addWidget(host)
    chip = host._branch_widget
    service._branch_cache_set(str(tmp_path), "main")
    manager = SimpleNamespace(_windows=[], _draft_window=host)
    monkeypatch.setattr(service_mod, "_resolve_tab_manager", lambda: manager)
    monkeypatch.setattr(section, "_show_infobar", Mock())
    receiver = service_mod._SwitchReceiver(service)
    bridge.changed.connect(receiver.on_worktree_changed)
    try:
        chip._open_worktree_menu()
        menu = chip._worktree_menu
        qtbot.waitUntil(lambda: "feature/free" in _names(menu), timeout=3000)
        menu._choose(menu.list.item(_names(menu).index("feature/free")))
        qtbot.waitUntil(lambda: chip.text() == "feature/free", timeout=3000)
        assert repo("branch", "--show-current") == "feature/free"
        assert "feature/free" in chip.toolTip()
        assert "feature/free" in host._project_avatar.toolTip()
        assert service._branch_cache_get(str(tmp_path)) == "feature/free"
        assert not manager._windows
    finally:
        bridge.changed.disconnect(receiver.on_worktree_changed)
        service.invalidate_branch_cache()
