"""多窗格局部重绘与工作区菜单。计时不作为机器相关的通过条件。"""

from statistics import median
from time import perf_counter, sleep

import pytest
from PyQt5.QtCore import QPoint, QRect
from PyQt5.QtGui import QImage, QRegion
from PyQt5.QtWidgets import QWidget

pytestmark = pytest.mark.perf


def test_panel_clipped_repaint(qtbot):
    from plugins.qt_frontend.widgets.tab_manager_window import _ThemedPanel

    panel = _ThemedPanel()
    qtbot.addWidget(panel)
    panel.resize(1040, 820)
    panel.set_corner_radii((0, 8, 8, 0))
    panel.set_border_sides((True, True, True, False))
    image = QImage(panel.size(), QImage.Format_ARGB32_Premultiplied)
    image.fill(0)
    for name, rect in (("内区", QRect(10, 70, 300, 30)), ("右上角", QRect(740, 0, 300, 30))):
        dirty = QRegion(rect)
        samples = []
        for _ in range(25):
            start = perf_counter()
            for _ in range(100):
                panel.render(image, QPoint(), dirty, QWidget.DrawChildren)
            samples.append(1000 * (perf_counter() - start))
        print(f"面板{name}重绘 100 次 中位 {median(samples[3:]):.3f} ms")


def test_workspace_first_paint(qtbot, monkeypatch, tmp_path):
    from plugins.qt_frontend.widgets import workspace_selector

    def slow_branch(path):
        sleep(0.012)
        return "example"

    monkeypatch.setattr(workspace_selector, "_workspace_branch", slow_branch)
    paths = [str(tmp_path / f"demo-{i}") for i in range(6)]
    picker = workspace_selector.WorkspaceSelector()
    qtbot.addWidget(picker)
    picker.set_paths("demo", paths)
    picker.show()
    opening, completed = [], []
    for _ in range(8):
        start = perf_counter()
        picker.showPopup()
        menu = picker._menu
        assert menu.projects.count() == 6 and not menu.grab().isNull()
        opening.append(1000 * (perf_counter() - start))
        qtbot.waitUntil(lambda: "· example" in menu.projects.item(5).text())
        completed.append(1000 * (perf_counter() - start))
        picker.hidePopup()
    print(f"工作区菜单首屏抓图 {median(opening[1:]):.2f} ms，分支就绪 {median(completed[1:]):.2f} ms")


def test_model_search_changes(qtbot, qapp):
    from PyQt5.QtWidgets import QScrollArea

    from plugins.qt_frontend.widgets.model_list_edit_dialog import ModelListEditorWidget

    view = QScrollArea()
    qtbot.addWidget(view)
    view.setWidgetResizable(True)
    view.resize(820, 460)
    names = [f"Atlas-{i}" for i in range(4000)]
    editor = ModelListEditorWidget(names)
    view.setWidget(editor)
    view.show()
    samples = []
    for query in ("atlas-3", "atlas-39", "atlas-392", "atlas-3", "") * 8:
        qapp.processEvents()
        start = perf_counter()
        editor.searchEdit.setText(query)
        view.grab()
        samples.append(1000 * (perf_counter() - start))
        assert not editor.listWidget.item(392).isHidden()
        assert editor.listWidget.item(1).isHidden() == bool(query)
    print(f"4000 个模型连续筛选含抓图 中位 {median(samples[5:]):.3f} ms")
