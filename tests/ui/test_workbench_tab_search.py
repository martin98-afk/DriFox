"""通过工作台真实菜单检验长页签列表的明暗主题、输入焦点和键盘反馈。"""

import pytest
from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.qt import isDarkTheme
from plugins.qt_frontend.utils import theme_mode
from plugins.qt_frontend.utils.theme_refresh import ThemeRefreshCoordinator

pytestmark = pytest.mark.ui


def test_workbench_find_tab_in_both_themes(ui_app, qtbot, ui_capture):
    host = ui_app["tm"]
    qtbot.waitUntil(lambda: not ui_app["chat_window"]._initialization_in_progress, timeout=30000)
    panel = host.workbench_panel
    size, shown, mode = host.size(), host.is_workbench_visible(), theme_mode.current_mode()
    previous = panel.current_tab_id()
    menu = panel._more_tabs_menu
    labels = [
        "使用指南",
        "模型用量概览",
        "工作区设置",
        "项目计划.md",
        "项目周报 · 12 月",
        "项目里程碑",
        "项目实施报告.pdf",
        "项目数据.csv",
        "项目迭代计划",
        "项目验收",
        "项目部署说明",
    ]
    tabs = [f"review-{i}" for i in range(len(labels))]

    def apply_mode(value):
        epoch = ThemeRefreshCoordinator.get_appearance_epoch()
        theme_mode.set_mode(value, save=False)
        qtbot.waitUntil(lambda: ThemeRefreshCoordinator.get_appearance_epoch() > epoch)

    try:
        host.resize(1200, 820)
        host.set_workbench_visible(True, animate=False)
        for key, label in zip(tabs, labels, strict=True):
            panel.open_card_tab(key, label, QWidget())
        for value in ("light", "dark"):
            apply_mode(value)
            assert isDarkTheme() == (value == "dark")
            panel.set_current_tab_by_id(tabs[-1], user=True)
            button = panel._more_tabs_button
            menu.popup(button.mapToGlobal(QPoint(0, button.height())))
            search = menu._search
            qtbot.waitUntil(lambda: search.isVisible() and search.hasFocus())
            assert not search.text()
            search.setText("无结果")
            assert menu._empty.isVisible() and menu._empty.geometry() == menu._list.rect()
            ui_capture(menu, f"tab-empty-{value}")
            qtbot.keyClick(search, Qt.Key_Escape)
            search.setText("项目")
            qtbot.keyClick(search, Qt.Key_Up)
            assert menu._list.currentItem().data(Qt.UserRole) == tabs[-2]
            assert menu._window_bounds().contains(menu.geometry())
            ui_capture(menu, f"tab-search-{value}")
            qtbot.keyClick(search, Qt.Key_Return)
            assert menu.isHidden() and panel.current_tab_id() == tabs[-2]
    finally:
        menu.hide()
        for key in reversed(tabs):
            panel.close_card_tab(key)
        if previous:
            panel.set_current_tab_by_id(previous)
        host.set_workbench_visible(shown, animate=False)
        host.resize(size)
        apply_mode(mode)
