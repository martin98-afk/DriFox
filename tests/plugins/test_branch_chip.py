# -*- coding: utf-8 -*-
"""BranchDetectTask 信号契约与失败标记单测（不打真实 git 子进程）。"""
import importlib
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

_PLUGIN_UI = Path(__file__).resolve().parents[2] / "plugins" / "worktree-manager" / "ui"


@pytest.fixture(scope="module")
def branch_mod():
    """与生产同款机制：ui/ 目录插 sys.path 后按顶层模块导入（branch_chip 无相对导入，安全）。"""
    if str(_PLUGIN_UI) not in sys.path:
        sys.path.insert(0, str(_PLUGIN_UI))
    importlib.invalidate_caches()
    return importlib.import_module("branch_chip")


def test_finished_signal_carries_workdir_and_ok(branch_mod):
    """信号必须为 (request_id, workdir, branch, ok) 四参；目录无效 → ok=False。"""
    sig = branch_mod.BranchDetectSignals()
    captured = []
    sig.finished.connect(lambda *a: captured.append(a))
    task = branch_mod.BranchDetectTask("D:/nonexistent-xyz", 7, sig)
    task.run()
    assert captured == [(7, "D:/nonexistent-xyz", "", False)]


def test_git_timeout_marks_not_ok(branch_mod):
    """git 超时/异常 → ok=False（而非空串 ok=True），缺陷1 前置契约。"""
    sig = branch_mod.BranchDetectSignals()
    captured = []
    sig.finished.connect(lambda *a: captured.append(a))
    with patch("plugins.foundation.utils.git_worktree.GitWorktreeDetector.detect_git", return_value="D:/fake"):
        with patch("branch_chip.subprocess.run", side_effect=TimeoutError()):
            task = branch_mod.BranchDetectTask("D:/fake", 1, sig)
            task.run()
    assert captured[0][3] is False
    assert captured[0][2] == ""


def test_chip_click_opens_menu_not_plugin_page(branch_mod, qapp, monkeypatch):
    """按下不触发；原地松开只弹工作树菜单，点「管理工作树」才打开工作树插件页。"""
    from PyQt5 import sip
    from PyQt5.QtCore import QPoint, Qt
    from PyQt5.QtTest import QTest

    calls = []
    monkeypatch.setattr(
        branch_mod, "_caps", lambda cap_id: (lambda name: calls.append(name)) if cap_id == "ui.card.show" else None
    )
    chip = branch_mod.BranchChip()
    chip.resize(120, 28)
    center = QPoint(60, 14)
    QTest.mousePress(chip, Qt.LeftButton, pos=center)
    assert calls == []
    QTest.mouseRelease(chip, Qt.LeftButton, pos=center)
    assert calls == [], "点击分支标签不得直接打开工作树插件页"
    menu = chip._worktree_menu
    assert menu is not None and menu.isVisible(), "应弹出工作树切换菜单"
    menu.manage.click()
    assert calls == ["worktree-manager"], "只有点「管理工作树」才打开工作树插件页"
    if not sip.isdeleted(menu):
        menu.close()
    chip.close()


def test_worktree_menu_lists_worktrees_and_switches(branch_mod, qapp, monkeypatch, tmp_path):
    """弹窗列出已有工作树（主仓库在前、当前项打勾），点条目切换。"""
    from types import SimpleNamespace

    from PyQt5 import sip
    from PyQt5.QtCore import Qt

    menu_mod = importlib.import_module("branch_menu")
    main_dir = tmp_path / "repo"
    wt_dir = tmp_path / "wt-feature"
    main_dir.mkdir()
    wt_dir.mkdir()
    info = SimpleNamespace(
        worktrees=[
            SimpleNamespace(path=str(wt_dir), branch="feat/x", is_main=False, is_bare=False),
            SimpleNamespace(path=str(main_dir), branch="main", is_main=True, is_bare=False),
        ]
    )
    monkeypatch.setattr(menu_mod.GitWorktreeDetector, "get_repo_info", staticmethod(lambda *a, **k: info))
    switched = []
    host = SimpleNamespace(
        _current_project="DriFox-Servo",
        _resolve_project_workdir=lambda: str(main_dir),
        _switch_to_worktree=lambda path: switched.append(path),
    )
    menu = menu_mod.WorktreeMenu(None, host)
    menu.open()
    try:
        assert menu.list.count() == 2
        first, second = menu.list.item(0), menu.list.item(1)
        assert first.text() == "main" and first.data(menu_mod._CHECK_ROLE) is True
        assert second.text() == "feat/x" and second.data(menu_mod._CHECK_ROLE) is False
        assert second.data(Qt.UserRole) == str(wt_dir)
        assert menu.search.placeholderText() == "搜索 DriFox-Servo 分支"
        assert menu.new_worktree.text() == "新建子工作树" and menu.manage.text() == "管理工作树"
        assert menu.new_worktree.y() == menu.manage.y()
        assert menu.new_worktree.geometry().right() < menu.manage.x()
        assert menu.new_worktree.y() > menu.list.geometry().bottom()
        assert menu._group.isHidden()
        menu.search.setText("feat")
        assert first.isHidden() and not second.isHidden()
        assert menu.list.currentItem() is second, "过滤后选中应跟随可见匹配项"
        menu._choose(second)
        assert switched == [str(wt_dir)]
    finally:
        if not sip.isdeleted(menu):
            menu.close()


def test_worktree_menu_new_button_opens_prompt(branch_mod, qapp, monkeypatch, tmp_path):
    """点「新建子工作树」→ 关闭菜单并进入新建流程。"""
    from types import SimpleNamespace

    from PyQt5 import sip

    menu_mod = importlib.import_module("branch_menu")
    repo = tmp_path / "repo"
    repo.mkdir()
    info = SimpleNamespace(
        worktrees=[SimpleNamespace(path=str(repo), branch="dev", is_main=True, is_bare=False)]
    )
    monkeypatch.setattr(menu_mod.GitWorktreeDetector, "get_repo_info", staticmethod(lambda *a, **k: info))
    prompts = []
    monkeypatch.setattr(
        menu_mod, "_prompt_new_worktree", lambda host, root, branch, **opts: prompts.append((host, root, branch, opts))
    )
    host = SimpleNamespace(
        _current_project="DriFox-Servo",
        _resolve_project_workdir=lambda: str(repo),
        _switch_to_worktree=lambda path: None,
    )
    menu = menu_mod.WorktreeMenu(None, host)
    menu.open()
    try:
        menu.new_worktree.click()
        assert not menu.isVisible()
        qapp.processEvents()
        assert prompts == [(host, str(repo), "dev", {"additional": "", "suggested_branch": ""})]
    finally:
        if not sip.isdeleted(menu):
            menu.close()


def test_prompt_new_worktree_creates_and_switches(branch_mod, qapp, monkeypatch, tmp_path):
    """输入分支名 → 后台建树（.worktrees/<名>）→ 写 human 标 → 切到新工作树。"""
    import os
    from types import SimpleNamespace

    from PyQt5.QtCore import QObject, pyqtSignal

    menu_mod = importlib.import_module("branch_menu")
    repo = tmp_path / "repo"
    repo.mkdir()
    calls = []

    class _Sig(QObject):
        finished = pyqtSignal(object)
        failed = pyqtSignal(str)

    class _Worker:
        def __init__(self, fn, *args):
            self.fn = fn
            self.args = args
            self.signals = _Sig()

    class _Pool:
        def start(self, worker):
            calls.append(("pool_start", worker))

    def _fake_job(root, branch, wt_dir, base):
        calls.append(("job", root, branch, wt_dir, base))
        os.makedirs(wt_dir, exist_ok=True)
        return wt_dir

    section = SimpleNamespace(
        _WorktreeTaskWorker=_Worker,
        _WORKTREE_POOL=_Pool(),
        _create_worktree_job=_fake_job,
        write_worktree_creator=lambda wt_dir, who: calls.append(("creator", wt_dir, who)),
        _invalidate_repo_cache=lambda root: calls.append(("invalidate", root)),
        _show_infobar=lambda *a, **k: calls.append(("infobar", a, k)),
        _brief=lambda msg: msg,
    )
    monkeypatch.setattr(menu_mod, "_load_worktree_section", lambda: section)
    monkeypatch.setattr(menu_mod, "_invalidate_branch_cache", lambda: calls.append(("branch_cache",)))

    monkeypatch.setattr(menu_mod, "_notify_worktree_changed", lambda summary: calls.append(("changed", summary)))

    import drifox_zero.sdk as sdk

    class _Dialog:
        def __init__(self, **kwargs):
            calls.append(("dialog", kwargs))
            self.input = SimpleNamespace(text=lambda: "DriFox/new")

        def exec_(self):
            return 1

    monkeypatch.setattr(sdk, "SingleInputDialog", _Dialog)
    switched = []
    host = SimpleNamespace(
        _current_project="DriFox-Servo",
        _switch_to_worktree=lambda path: switched.append(path),
    )
    menu_mod._prompt_new_worktree(host, str(repo), "dev")
    workers = [c[1] for c in calls if c[0] == "pool_start"]
    assert len(workers) == 1
    worker = workers[0]
    worker.signals.finished.emit(worker.fn())
    target = os.path.join(str(repo), ".worktrees", "DriFox-new")
    assert ("job", str(repo), "DriFox/new", target, "HEAD") in calls
    assert ("creator", target, "human") in calls
    assert switched == [target]

    assert ("changed", f"created {target}") in calls
    assert menu_mod._PENDING_CREATES == []


def test_chip_drag_release_does_not_trigger(branch_mod, qapp, monkeypatch):
    """按下后拖动再松开（或松开在控件外）不算点击。"""
    from PyQt5.QtCore import QPoint, Qt
    from PyQt5.QtTest import QTest

    calls = []
    monkeypatch.setattr(
        branch_mod, "_caps", lambda cap_id: (lambda name: calls.append(name)) if cap_id == "ui.card.show" else None
    )
    chip = branch_mod.BranchChip()
    chip.resize(120, 28)
    center = QPoint(60, 14)
    QTest.mousePress(chip, Qt.LeftButton, pos=center)
    QTest.mouseRelease(chip, Qt.LeftButton, pos=QPoint(90, 14))
    assert calls == []
    QTest.mousePress(chip, Qt.LeftButton, pos=center)
    QTest.mouseRelease(chip, Qt.LeftButton, pos=QPoint(-40, -40))
    assert calls == []


def test_worktree_scroll_shows_sidebar_background(qapp):
    from PyQt5.QtGui import QColor
    from PyQt5.QtWidgets import QVBoxLayout, QWidget

    page_cls = importlib.import_module("plugins.worktree-manager.ui.worktree_page").SystemWorktreePage
    sidebar = QWidget()
    sidebar.setObjectName("testSidebar")
    page = page_cls(sidebar)
    QVBoxLayout(sidebar).addWidget(page)
    sidebar.resize(320, 480)
    sidebar.show()
    try:
        for color in ("#272333", "#e5ebf1"):
            sidebar.setStyleSheet(f"QWidget#testSidebar {{ background-color: {color}; }}")
            qapp.processEvents()
            image = sidebar.grab().toImage()
            assert image.pixelColor(image.width() // 2, image.height() * 3 // 4) == QColor(color)
    finally:
        sidebar.close()
        sidebar.deleteLater()


def test_worktree_menu_in_sub_worktree_can_switch_back_to_main(branch_mod, qapp, monkeypatch, tmp_path):
    """当前在子工作树（主仓库下 .worktrees 内嵌）时：只勾子工作树，点主仓库条目切回。"""
    from types import SimpleNamespace

    from PyQt5 import sip
    from PyQt5.QtCore import Qt

    menu_mod = importlib.import_module("branch_menu")
    main_dir = tmp_path / "repo"
    wt_dir = main_dir / ".worktrees" / "feat-x"
    wt_dir.mkdir(parents=True)
    info = SimpleNamespace(
        worktrees=[
            SimpleNamespace(path=str(wt_dir), branch="feat/x", is_main=False, is_bare=False),
            SimpleNamespace(path=str(main_dir), branch="dev", is_main=True, is_bare=False),
        ]
    )
    monkeypatch.setattr(menu_mod.GitWorktreeDetector, "get_repo_info", staticmethod(lambda *a, **k: info))
    switched = []
    host = SimpleNamespace(
        _current_project="DriFox-Servo",
        _resolve_project_workdir=lambda: str(wt_dir),
        _switch_to_worktree=lambda path: switched.append(path),
    )
    menu = menu_mod.WorktreeMenu(None, host)
    menu.open()
    try:
        assert menu.list.count() == 2
        items = [menu.list.item(i) for i in range(menu.list.count())]
        main_item = next(it for it in items if it.text() == "dev")
        wt_item = next(it for it in items if it.text() == "feat/x")
        assert wt_item.data(menu_mod._CHECK_ROLE) is True, "当前在子工作树时勾子工作树"
        assert main_item.data(menu_mod._CHECK_ROLE) is False, "主仓库不应被内嵌路径前缀误判为当前"
        assert menu.list.currentItem() is wt_item, "打开菜单时默认选中应与勾（当前工作树）一致"
        assert main_item.data(Qt.UserRole) == str(main_dir)
        menu._choose(main_item)
        assert switched == [str(main_dir)], "点主仓库条目应切回主仓库"
    finally:
        if not sip.isdeleted(menu):
            menu.close()


def test_worktree_menu_remembers_workspace_choice(branch_mod, qapp, monkeypatch, tmp_path):
    """切到附加工作区后关闭重开：顶部工作区选择器保持原选择；选工作树替换后记住新路径。"""
    from types import SimpleNamespace

    from PyQt5.QtWidgets import QWidget

    menu_mod = importlib.import_module("branch_menu")
    root = tmp_path / "main"
    extra = tmp_path / "extra"
    root.mkdir()
    extra.mkdir()
    info = SimpleNamespace(
        worktrees=[
            SimpleNamespace(path=str(root), branch="dev", is_main=True, is_bare=False),
            SimpleNamespace(path=str(extra), branch="feat/x", is_main=False, is_bare=False),
        ]
    )
    monkeypatch.setattr(menu_mod.GitWorktreeDetector, "get_repo_info", lambda path, **k: info)
    replaced = []
    host = SimpleNamespace(
        _current_project="Demo",
        _resolve_project_workdir=lambda: str(root),
        backend=SimpleNamespace(
            memory_manager=SimpleNamespace(additional_workspaces=lambda project, workdir: [str(extra)])
        ),
        _switch_to_worktree=lambda path: None,
        _replace_additional_workspace=lambda project, source, target: replaced.append((project, source, target))
        or True,
    )
    anchor = QWidget()
    menu = menu_mod.WorktreeMenu(anchor, host)
    menu.open()
    assert menu._workspace.count() == 2 and menu._workspace.currentIndex() == 0
    menu._workspace.setCurrentIndex(1)
    menu.close()
    menu2 = menu_mod.WorktreeMenu(anchor, host)
    menu2.open()
    try:
        assert menu2._workspace.currentIndex() == 1, "重开菜单应保持上次选中的工作区"
        assert menu2.list.currentItem().text() == "feat/x", "列表默认选中当前工作树"
        root_item = next(
            menu2.list.item(i) for i in range(menu2.list.count()) if menu2.list.item(i).text() == "dev"
        )
        menu2._choose(root_item)
        assert replaced == [("Demo", str(extra), str(root))]
        assert anchor._branch_menu_workspace == str(root), "替换附加工作区后重开应停在该工作区"
    finally:
        menu2.close()
        anchor.close()

