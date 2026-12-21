# -*- coding: utf-8 -*-
"""历史页右键菜单重入回归：切标签/连续右键时只保留一个菜单，过期选择不回传。"""

from __future__ import annotations

from importlib import import_module
from types import SimpleNamespace

import pytest


class _FakeMenu:
    """可控的假菜单：exec_ 期间可插入一次重入（模拟嵌套事件循环里再次右键）。"""

    def __init__(self, on_exec=None, *, picked=None, chosen=None):
        self.closed = False
        self._on_exec = on_exec
        self.picked_index = picked
        self._chosen = chosen

    def exec_(self, point):
        if self._on_exec is not None:
            self._on_exec()
        return self._chosen

    def close(self):
        self.closed = True


def test_reentry_keeps_only_latest_menu_and_drops_stale_choice(monkeypatch):
    """旧菜单 exec_ 期间又来一次 rpc_menu：旧菜单被关，旧选择不回传。"""
    web = import_module("plugins.history-manager.ui.history_web_page")
    emitted = []
    menus = []

    page = SimpleNamespace(
        _active_menu=None,
        view=None,
        mapToGlobal=lambda pt: pt,
        emit=lambda event, payload=None: emitted.append((event, payload)),
    )
    calls = []

    def reentry():
        web.HistoryPage.rpc_menu(page, id=2, x=0, y=0, width=100, items=[{"label": "项2", "index": 1}])

    def build(_parent, _items):
        # 第一次返回带重入的旧菜单，第二次（重入）返回新菜单。
        if not calls:
            menu = _FakeMenu(on_exec=reentry, picked=0)
        else:
            menu = _FakeMenu(picked=1)
        calls.append(menu)
        menus.append(menu)
        return menu

    monkeypatch.setattr(import_module("plugins.history-manager.ui.tree_menu"), "build_menu", build)
    web.HistoryPage.rpc_menu(page, id=1, x=0, y=0, width=100, items=[{"label": "项1", "index": 0}])

    assert menus[0].closed is True, "旧菜单应在重入时被关闭"
    assert menus[1].closed is False, "新菜单不应被关闭"
    # 只有最新菜单（id=2）回传一次；旧菜单的选择（id=1）因被抢占而丢弃
    assert emitted == [("menu-choice", {"id": 2, "index": 1})]
    assert page._active_menu is None


def test_single_menu_reports_choice_and_clears(monkeypatch):
    """无重入时菜单正常回传，且引用被清空。"""
    web = import_module("plugins.history-manager.ui.history_web_page")
    emitted = []
    menu = _FakeMenu(picked=3)
    monkeypatch.setattr(
        import_module("plugins.history-manager.ui.tree_menu"),
        "build_menu",
        lambda parent, items: menu,
    )
    page = SimpleNamespace(
        _active_menu=None,
        view=None,
        mapToGlobal=lambda pt: pt,
        emit=lambda event, payload=None: emitted.append((event, payload)),
    )
    web.HistoryPage.rpc_menu(page, id=7, x=0, y=0, width=100, items=[{"label": "项", "index": 3}])
    assert emitted == [("menu-choice", {"id": 7, "index": 3})]
    assert page._active_menu is None
