"""项目抽屉切换分支后，当前页面直接更新分支标签。"""

import shutil
import subprocess
from pathlib import Path

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest

from app.plugins.registries.ui_plugin_registry import UIPluginRegistry


@pytest.mark.ui
@pytest.mark.skipif(not shutil.which("git"), reason="需要 Git")
@pytest.mark.parametrize("draft", [True, False], ids=["draft", "tab"])
def test_welcome_branch_switch_refreshes_chip(ui_app, qtbot, tmp_path, monkeypatch, draft, request):
    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false", *args],
            cwd=tmp_path,
            text=True,
        ).strip()

    git("init", "-qb", "main")
    git("commit", "-q", "--allow-empty", "-m", "init")
    git("branch", "feature/drawer")
    window = ui_app["chat_window"]
    tm = ui_app["tm"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    registry = UIPluginRegistry.get_instance()
    if not registry.is_loaded("worktree-manager"):
        plugin = Path(__file__).resolve().parents[2] / "plugins/worktree-manager"
        assert registry.load_plugin("worktree-manager", plugin)
        request.addfinalizer(lambda: registry.unload_plugin("worktree-manager"))
    window._create_new_session()
    window._show_initial_welcome()
    window._install_titlebar_widgets()
    monkeypatch.setitem(window._current_workdir, window._current_project, str(tmp_path))
    window._update_branch()
    chip = window._branch_widget
    qtbot.waitUntil(lambda: chip.isVisible() and chip.text() == "main", timeout=5000)
    assert chip.parentWidget() is window._project_tray
    if draft:
        # 未发出首条消息的窗口不在正式标签列表里。
        monkeypatch.setattr(tm, "_draft_window", window)
        monkeypatch.setattr(tm, "_draft_active", True)
        monkeypatch.setattr(tm, "_windows", [])
    QTest.mouseClick(chip, Qt.MouseButton.LeftButton)
    menu = chip._worktree_menu
    menu.search.setText("feature/drawer")
    qtbot.waitUntil(lambda: menu.list.currentItem() is not None and menu.list.currentItem().text() == "feature/drawer")
    QTest.keyClick(menu.search, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: chip.text() == "feature/drawer", timeout=5000)
    assert git("branch", "--show-current") == "feature/drawer"
    assert "feature/drawer" in chip.toolTip()
    assert "feature/drawer" in window._project_avatar.toolTip()
    assert chip.isVisible()
    assert window._resolve_project_workdir() == str(tmp_path)
