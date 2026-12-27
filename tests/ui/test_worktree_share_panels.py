"""工作树和分享记录在主窗口中的入口与停靠位置。"""

from pathlib import Path

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QWidget


@pytest.mark.ui
def test_branch_opens_left_and_share_history_opens_right(ui_app, qtbot):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    tm, win = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not win._initialization_in_progress, timeout=15000)
    registry = UIPluginRegistry.get_instance()
    plugins = Path(__file__).resolve().parents[2] / "plugins"
    for name in ("worktree-manager", "share-history"):
        assert registry.ensure_plugin_loaded(name, plugins / name)

    tm.set_workbench_visible(False)
    registry.hide_floating_card_globally("worktree-manager")
    tm._tab_panel.set_collapsed(True)
    tm._on_sidebar_toggled(True, animate=False)
    try:
        # 标题栏已装配的控件必须跟随直接卸载与重装，不依赖文件监视器再次广播。
        old_chip = win._branch_widget
        assert old_chip is not None
        registry.unload_plugin("worktree-manager")
        assert win._branch_widget is None and old_chip.isHidden()
        assert registry.ensure_plugin_loaded("worktree-manager", plugins / "worktree-manager")
        chip = win._branch_widget
        assert chip is not None and chip is not old_chip
        assert win._branch_widget_info is registry.get_titlebar_widget("branch")
        qtbot.mouseClick(chip, Qt.LeftButton)
        menu = next(
            (m for m in chip.findChildren(QWidget) if m.objectName() == "branchMenuPopup" and m.isVisible()),
            None,
        )
        assert menu is not None, "点击分支标签应弹出工作树切换菜单"
        page = registry.get_floating_card_widget("worktree-manager")
        assert page is None or not page.isVisible(), "点击分支标签不得直接打开工作树插件页"
        qtbot.mouseClick(menu.manage, Qt.LeftButton)
        qtbot.waitUntil(
            lambda: (p := registry.get_floating_card_widget("worktree-manager")) is not None
            and p.isVisible()
            and tm._global_left_wrapper.width() > 60
        )
        page = registry.get_floating_card_widget("worktree-manager")
        assert tm._global_left_wrapper.isAncestorOf(page)
        assert page._current_project == win._current_project
        assert not tm.is_workbench_visible()
        assert page._title.isVisible()
        qtbot.mouseClick(page._close_btn, Qt.LeftButton)
        qtbot.waitUntil(lambda: not page.isVisible())

        assert "share-history" not in registry.get_floating_cards()
        assert tm.open_workbench_tab("share-history")
        assert tm.workbench_panel.current_tab_id() == "share-history"
        assert not tm.workbench_panel.has_card_tab("share-history")
        share = tm.workbench_panel._plugin_widgets["share-history"]
        qtbot.waitUntil(lambda: share.isVisible() and share._refresh_btn.isEnabled())
    finally:
        tm.set_workbench_visible(False)
        registry.hide_floating_card_globally("worktree-manager")
