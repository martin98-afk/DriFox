"""工作树异步查询不能在页面销毁后更新界面，切换工作区时也不能串结果。"""

from importlib import import_module
from unittest.mock import Mock

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtWidgets import QWidget

from tests.plugins.test_workspace_views import _project


@pytest.fixture
def worktree(qapp, tmp_path, monkeypatch):
    _, _, context = _project(tmp_path)
    module = import_module("plugins.worktree-manager.ui.worktree_page")
    pool = Mock()
    monkeypatch.setattr(module, "_PAGE_POOL", pool)
    parent = QWidget()
    page = module.SystemWorktreePage(parent)
    page.set_context_provider(lambda: context)
    page.refresh_data()
    yield parent, page, pool
    if not sip.isdeleted(parent):
        parent.deleteLater()


def destroy_page(parent, page):
    parent.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert sip.isdeleted(page)


def test_late_probe_disconnects_with_page(worktree):
    parent, page, _ = worktree
    signal = page._load_signals
    assert signal.receivers(signal.finished) == 1
    destroy_page(parent, page)
    assert signal.receivers(signal.finished) == 0
    signal.finished.emit({"ok": False, "reason": "not_git"})


def test_replaced_probe_ignores_old_results(worktree):
    _, page, _ = worktree
    old = page._load_signals
    page._workspace.setCurrentIndex(1)
    assert page._load_signals is not old
    old.finished.emit({"ok": False, "reason": "old"})
    assert "正在读取" in page._empty_hint.text()
    page._load_signals.finished.emit({"ok": False, "reason": "not_git"})
    assert "工作目录已生效" in page._empty_hint.text()


@pytest.mark.parametrize("start_meta", [True, False])
def test_pending_metadata_does_not_outlive_page(worktree, qapp, monkeypatch, start_meta):
    parent, page, pool = worktree
    monkeypatch.setattr(page, "_mount_section", lambda *args: setattr(page, "_section", Mock()))
    info = Mock(root=page._workspace.currentData())
    page._load_signals.finished.emit({"ok": True, "info": info})
    pool.start.reset_mock()
    meta = None
    if start_meta:
        qapp.processEvents()
        pool.start.assert_called_once()
        meta = page._meta_signals
        assert meta.receivers(meta.finished) == 1
    destroy_page(parent, page)
    qapp.processEvents()
    if meta is not None:
        assert meta.receivers(meta.finished) == 0
        meta.finished.emit(({}, {}))
    else:
        pool.start.assert_not_called()
