"""侧栏、工作台和项目菜单的同步耗时，含布局和离屏首帧。"""

from statistics import median
from time import perf_counter_ns

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtWidgets import QVBoxLayout, QWidget

from plugins.qt_frontend.widgets.project_tray import ProjectTray, _ProjectMenu
from tests.widgets.test_workbench_tab_drag import _make_panel

pytestmark = pytest.mark.perf


def _measure(qapp, name, action, reset, rounds=16):
    times = []
    for _ in range(rounds + 2):
        reset()
        qapp.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        start = perf_counter_ns()
        action()
        times.append((perf_counter_ns() - start) / 1e6)
        qapp.processEvents()
    samples = sorted(times[2:])
    print(f"{name} P50 {median(samples):.2f} ms  P95 {samples[round(0.95 * (rounds - 1))]:.2f} ms")


def test_more_tabs_menu(qapp, qtbot):
    host, panel, _ = _make_panel()
    qtbot.addWidget(host)
    host.resize(900, 600)
    panel.setGeometry(0, 0, 720, 540)
    for i in range(77):
        panel.open_card_tab(str(i), f"工作台文档 {i} · 预览", QWidget())
    host.show()
    menu = panel._more_tabs_menu

    def populate():
        panel._populate_more_menu()
        menu.resize(menu.sizeHint())
        menu.grab()

    _measure(qapp, "80 页签菜单", populate, menu.hide)
    assert len(panel._tab_ids) == 80
    print(f"菜单子控件 {len(menu.findChildren(QWidget))}")


def test_project_search(qapp, qtbot):
    names = [f"设计项目 {i:04}" for i in range(2000)]
    tray = ProjectTray(names[0], lambda: names, None)
    qtbot.addWidget(tray)
    tray.show()

    def open_menu():
        popup = _ProjectMenu(tray)
        popup.show()
        popup.grab()
        popup.close()

    _measure(qapp, "打开 2000 个项目", open_menu, lambda: None)
    menu = _ProjectMenu(tray)
    menu.show()

    def search():
        menu.search.setText("199")
        menu.grab()

    _measure(qapp, "2000 个项目过滤", search, menu.search.clear)
    assert menu.projects.currentItem().text() == "设计项目 0199"
    _measure(qapp, "清空项目过滤", lambda: (menu.search.clear(), menu.grab()), search)
    menu.close()


def test_command_navigation(qapp, qtbot):
    from plugins.qt_frontend.widgets.cards.floating.command_card import CommandCard

    host = QWidget()
    qtbot.addWidget(host)
    host.resize(760, 550)
    card = CommandCard()
    QVBoxLayout(host).addWidget(card)
    card._all_items = [
        {"type": kind, "name": f"{kind}-{i:04}", "description": "查询项目历史记录"}
        for kind in ("command", "skill", "agent")
        for i in range(1000)
    ]
    host.show()
    card.load_items("")
    card.show()
    assert len(card._filtered_items) == 3000
    qapp.processEvents()

    def move_next():
        card.select_next()
        card.grab()

    def jump():
        card.select_group(1)
        card.grab()

    _measure(qapp, "命令下一项", move_next, card.select_prev)
    assert card._selected_index == 1
    card.select_prev()
    _measure(qapp, "命令跨组", jump, lambda: card.select_group(-1))
    assert card._selected_index == 1000
    card.dismiss()


def test_local_branch_population(qapp, qtbot, monkeypatch, tmp_path):
    """隔离 Git 执行时间，只测分支到达主线程后装入菜单和筛选的成本。"""
    from importlib import import_module
    from types import SimpleNamespace

    module = import_module("plugins.worktree-manager.ui.branch_menu")
    section = import_module("plugins.worktree-manager.ui.worktree_section")
    anchor = QWidget()
    qtbot.addWidget(anchor)
    host = SimpleNamespace(_current_project="demo", _resolve_project_workdir=lambda: str(tmp_path))
    current = dict(main=True, branch="main", label="main", path=str(tmp_path), current=True)
    jobs = []
    branches = [f"feature/view-{i:04d}" for i in range(2000)]
    monkeypatch.setattr(module, "_collect_worktrees", lambda path: ([current], path, path))
    monkeypatch.setattr(section, "_WORKTREE_POOL", SimpleNamespace(start=jobs.append))
    monkeypatch.setattr(section, "list_local_branches", lambda _: branches)
    menu = module.WorktreeMenu(anchor, host)
    menu.show()

    def populate():
        jobs.pop().run()
        menu.grab()

    _measure(qapp, "补齐 2000 个分支", populate, menu._load_workspace)
    assert menu.list.count() == 2001
    menu.close()
