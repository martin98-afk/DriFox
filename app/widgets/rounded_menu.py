# -*- coding: utf-8 -*-
"""圆角弹窗菜单基类。

macOS 下 QMenu 默认走原生 NSMenu：QSS 的圆角、字号、行高、选中底色都不
生效，同一个 get_popup_menu_style 在标题栏自绘菜单与普通 QAction 菜单上会
呈现两种外观。这里在构造时强制无边框 + 透明底，并在 resize 时套 10px 圆角
遮罩，让所有弹窗菜单统一走 Qt 自绘路径。
"""
from typing import Optional

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QPainterPath, QRegion
from PySide6.QtWidgets import QMenu, QWidget


class RoundedMenu(QMenu):
    RADIUS = 10

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setWindowFlags(
            self.windowFlags() | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WA_TranslucentBackground)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # 原生矩形底会露出直角；同时裁掉四角的绘制与命中区域。
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()), self.RADIUS, self.RADIUS)
        self.setMask(QRegion(path.toFillPolygon().toPolygon()))
