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
    with patch("app.utils.git_worktree.GitWorktreeDetector.detect_git", return_value="D:/fake"):
        with patch("branch_chip.subprocess.run", side_effect=TimeoutError()):
            task = branch_mod.BranchDetectTask("D:/fake", 1, sig)
            task.run()
    assert captured[0][3] is False
    assert captured[0][2] == ""


def test_chip_click_triggers_on_release_not_press(branch_mod, qapp, monkeypatch):
    """按下不触发；原地松开才展开工作树（标题栏拖窗会被误当点击）。"""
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
    assert calls == ["worktree-manager"]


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
