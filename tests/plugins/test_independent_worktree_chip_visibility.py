# -*- coding: utf-8 -*-
"""独立工作树复选框显隐：无 git 初始化 / 临时会话自动隐藏。"""

import importlib
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5.QtWidgets import QWidget

_PLUGIN_UI = Path(__file__).resolve().parents[2] / "plugins" / "worktree-manager" / "ui"
_MODULE_NAME = "ui_plugin_worktree_manager_chip_vis"


@pytest.fixture(scope="module")
def plugin_module():
    """按生产同款机制加载插件模块（相对导入可用），返回 ui/__init__ 模块对象。"""
    assert (_PLUGIN_UI / "__init__.py").exists(), "插件 ui/__init__.py 缺失"
    if str(_PLUGIN_UI) not in sys.path:
        sys.path.insert(0, str(_PLUGIN_UI))
    spec = importlib.util.spec_from_file_location(_MODULE_NAME, _PLUGIN_UI / "__init__.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[_MODULE_NAME] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def git_flag(monkeypatch):
    """可控 git 探测结果：state["git"] 决定 detect_git 是否命中仓库。"""
    from plugins.foundation.utils.git_worktree import GitWorktreeDetector

    state = {"git": False, "dirs": []}

    def _detect(path):
        state["dirs"].append(str(path))
        return "/repo" if state["git"] else None

    monkeypatch.setattr(GitWorktreeDetector, "detect_git", staticmethod(_detect))
    return state


def _chip_cls():
    return importlib.import_module(f"{_MODULE_NAME}.independent_worktree_chip").IndependentWorktreeChip


def _host(workdir, *, temp=False):
    return SimpleNamespace(
        _is_temp_scope=temp,
        _current_project="P",
        _current_workdir={"P": str(workdir)},
        _resolve_project_workdir=lambda: str(workdir),
        session_manager=None,
    )


def test_hidden_without_git(qtbot, plugin_module, git_flag, tmp_path):
    """项目未 git 初始化：独立工作树选项自动隐藏。"""
    chip = _chip_cls()(_host(tmp_path))
    qtbot.addWidget(chip)
    assert chip.isHidden()


def test_visible_with_git(qtbot, plugin_module, git_flag, tmp_path):
    """git 仓库内的普通会话：选项显示。"""
    git_flag["git"] = True
    parent = QWidget()
    qtbot.addWidget(parent)
    chip = _chip_cls()(_host(tmp_path), parent)
    assert not chip.isHidden()


def test_hidden_in_temp_scope(qtbot, plugin_module, git_flag, tmp_path):
    """临时会话（临时对话页 / 草稿临时态）：即使目录在 git 内也隐藏。"""
    git_flag["git"] = True
    parent = QWidget()
    qtbot.addWidget(parent)
    chip = _chip_cls()(_host(tmp_path, temp=True), parent)
    assert chip.isHidden()


def test_visibility_follows_state_change(qtbot, plugin_module, git_flag, tmp_path):
    """git 状态 / 临时态变化后再刷新会跟随显隐。"""
    host = _host(tmp_path)
    parent = QWidget()
    qtbot.addWidget(parent)
    chip = _chip_cls()(host, parent)
    assert chip.isHidden()

    git_flag["git"] = True
    chip.on_tray_refresh()
    assert not chip.isHidden()

    host._is_temp_scope = True
    chip.on_tray_refresh()
    assert chip.isHidden()

    host._is_temp_scope = False
    chip.on_tray_refresh()
    assert not chip.isHidden()


def test_update_branch_refreshes_composer_entries(plugin_module, git_flag):
    """工作目录同步（update_branch）后重算托盘条目显隐。"""
    svc = plugin_module.WorktreeService()
    notify = Mock()
    parent = SimpleNamespace(notify_entries_refresh=notify)
    tray = SimpleNamespace(parentWidget=lambda: parent)
    mw = SimpleNamespace(_project_tray=tray, _branch_widget=None)
    svc.update_branch(mw)
    notify.assert_called_once()


def test_unpublished_workdir_does_not_query_backend(qtbot, plugin_module, git_flag, tmp_path):
    host = _host(tmp_path)
    host._current_workdir = {"other": str(tmp_path)}
    host._resolve_project_workdir = Mock(side_effect=AssertionError("tray display must not query Worker"))
    parent = QWidget()
    qtbot.addWidget(parent)
    chip = _chip_cls()(host, parent)
    assert chip.isHidden()
    host._current_workdir["P"] = str(tmp_path)
    git_flag["git"] = True
    chip.on_tray_refresh()
    assert not chip.isHidden()
    host._resolve_project_workdir.assert_not_called()
