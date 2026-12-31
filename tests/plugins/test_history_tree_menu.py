# -*- coding: utf-8 -*-
"""Exercise the real project submenu through QMenu's input path."""

from importlib import import_module

import pytest
from PyQt5.QtCore import QEvent, QPoint, Qt
from PyQt5.QtGui import QMouseEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QMenu, QWidget


@pytest.mark.parametrize("method", ["mouse", "keyboard"])
def test_remove_project_selects_last_submenu_action(qtbot, method):
    tree = import_module("plugins.history-manager.ui.tree_menu")
    parent = QWidget()
    qtbot.addWidget(parent)
    menu = tree.build_menu(parent, [{"label": "更多操作", "children": [
        {"label": "归档聊天", "index": 1},
        {"label": "移除项目", "index": 2, "danger": True},
    ]}])
    child = menu.actions()[0].menu()
    assert isinstance(child, QMenu)
    archive, remove = child.actions()
    triggered = []
    menu.triggered.connect(lambda action: triggered.append(action.data()))
    menu.popup(QPoint(50, 50))
    menu.setActiveAction(menu.actions()[0])
    qtbot.waitUntil(child.isVisible)
    child.setActiveAction(archive)

    if method == "mouse":
        pos = child.actionGeometry(remove).center()
        target = child.childAt(pos) or child
        # 离屏平台的全局光标可能已在目标处，直接投递移动事件，避免依赖前序窗口的位置。
        screen = child.mapToGlobal(pos)
        event = QMouseEvent(
            QEvent.MouseMove, target.mapFromGlobal(screen), screen, Qt.NoButton, Qt.NoButton, Qt.NoModifier
        )
        QApplication.sendEvent(target, event)
        assert child.activeAction() is remove
        QTest.mouseClick(target, Qt.LeftButton, pos=target.mapFromGlobal(child.mapToGlobal(pos)))
    else:
        QTest.keyClick(child, Qt.Key_Down)
        assert child.activeAction() is remove
        QTest.keyClick(child, Qt.Key_Return)

    assert triggered == [2]
    assert not child.isVisible()
    assert not menu.isVisible()
