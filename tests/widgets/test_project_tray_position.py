"""项目与分支浮层定位：始终与触发按钮左边缘对齐，不随欢迎页标题偏移。"""

from PyQt5.QtCore import QPoint
from PyQt5.QtWidgets import QLabel, QListWidget, QPushButton, QVBoxLayout, QWidget

from plugins.qt_frontend.widgets.project_tray import position_tray_menu


def _build_scene(qapp, qtbot, anchor_y):
    host = QWidget()
    host.resize(1200, 900)
    qtbot.addWidget(host)
    title = QLabel("今天想从哪里开始？", host)
    title.setObjectName("welcomeEmptyTitle")
    title.move(520, 120)
    title.show()

    anchor = QPushButton("项目", host)
    anchor.move(420, anchor_y)
    anchor.resize(140, 32)
    anchor.show()

    menu = QWidget()
    qtbot.addWidget(menu)
    panel = QVBoxLayout(menu)
    items = QListWidget(menu)
    panel.addWidget(items)
    host.show()
    return host, anchor, menu, items


def test_project_and_branch_menus_align_left_edge_when_opening_up(qapp, qtbot):
    host, anchor, menu, items = _build_scene(qapp, qtbot, anchor_y=700)
    anchor_left = anchor.mapToGlobal(QPoint()).x()
    position_tray_menu(menu, anchor, items, 34, 284, host)
    assert menu.y() + menu.height() < anchor.mapToGlobal(QPoint()).y(), "应向上弹出"
    assert menu.x() == anchor_left


def test_project_and_branch_menus_align_left_edge_when_opening_down(qapp, qtbot):
    host, anchor, menu, items = _build_scene(qapp, qtbot, anchor_y=60)
    anchor_left = anchor.mapToGlobal(QPoint()).x()
    position_tray_menu(menu, anchor, items, 34, 284, host)
    assert menu.y() > anchor.mapToGlobal(QPoint()).y(), "应向下弹出"
    assert menu.x() == anchor_left
