"""侧栏、工作台和项目菜单的同步耗时，含布局和离屏首帧。"""

from statistics import median
from time import perf_counter_ns

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtWidgets import QScrollArea, QWidget

from app.widgets.project_tray import ProjectTray, _ProjectMenu
from app.widgets.workspace_tree import KIND_PROJECT, KIND_SESSION, TreeNodeSpec, WorkspaceTree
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


def test_expand_history_group(qapp, qtbot):
    viewport = QScrollArea()
    qtbot.addWidget(viewport)
    viewport.resize(290, 620)
    tree = WorkspaceTree()
    viewport.setWidgetResizable(True)
    viewport.setWidget(tree)
    specs = [TreeNodeSpec("project", KIND_PROJECT, "DriFox", is_project=True, subtitle="50 个会话")]
    specs.extend(
        TreeNodeSpec(
            str(i), KIND_SESSION, f"第 {i} 个长会话 · 流式回复", indent=24, record={"session_id": str(i)},
            subtitle="更新本地文件，检查渲染和滚动位置。" * 3, subtitle_time="2 小时前",
        )
        for i in range(50)
    )
    tree.rebuild(specs)
    viewport.show()
    qapp.processEvents()

    def expand():
        tree._on_header_toggled("project")
        tree.layout().activate()
        viewport.grab()

    def collapse():
        if tree.expansion_state().get("project"):
            tree._on_header_toggled("project")

    _measure(qapp, "展开 50 条历史", expand, collapse)
    assert len(tree._rows) == 50
    print(f"树子控件 {len(tree.findChildren(QWidget))}")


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
    menu = _ProjectMenu(tray)
    menu.show()

    def search():
        menu.search.setText("199")
        menu.grab()

    _measure(qapp, "2000 个项目过滤", search, menu.search.clear)
    assert menu.projects.currentItem().text() == "设计项目 0199"
    menu.close()
