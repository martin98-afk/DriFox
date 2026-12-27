# -*- coding: utf-8 -*-
"""圆角弹窗菜单基类。

macOS 下 QMenu 默认走原生 NSMenu：QSS 的圆角、字号、行高、选中底色都不
生效，同一个 get_popup_menu_style 在标题栏自绘菜单与普通 QAction 菜单上会
呈现两种外观。这里在构造时强制无边框 + 透明底，并在 resize 时套 10px 圆角
遮罩，让所有弹窗菜单统一走 Qt 自绘路径。
"""

from typing import Optional

from PyQt5 import sip
from PyQt5.QtCore import QRectF, Qt, QVariantAnimation
from PyQt5.QtGui import QPainter, QPainterPath, QRegion
from PyQt5.QtWidgets import QMenu, QWidget


class RoundedMenu(QMenu):
    RADIUS = 10

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setWindowFlags(self.windowFlags() | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # 原生矩形底会露出直角；同时裁掉四角的绘制与命中区域。
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()), self.RADIUS, self.RADIUS)
        self.setMask(QRegion(path.toFillPolygon().toPolygon()))


class ActionMenu(RoundedMenu):
    """单次操作菜单。原生 QAction 负责选中与触发，左侧短线只提供位置反馈。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        from ..utils.appearance import get_font_family_css, get_unified_font
        from ..utils.design_tokens import get_popup_menu_style

        self.setFont(get_unified_font(13))
        offset = "right" if self.isRightToLeft() else "left"
        self.setStyleSheet(
            get_popup_menu_style(min_width=140)
            + f"QMenu::item {{ {get_font_family_css()} }} QMenu::icon {{ {offset}: 10px; }}"
        )
        self._mark_y = None
        self._mark_x = 0
        self._slide = None
        self.hovered.connect(self._track)

    def exec_once(self, pos):
        """嵌套事件循环退出后释放菜单和动作闭包。触发动作也可能销毁父窗口。"""
        try:
            return self.exec_(pos)
        finally:
            if not sip.isdeleted(self):
                self.deleteLater()

    def _track(self, action):
        from ..utils.motion import Animations, retarget

        rect = self.actionGeometry(action)
        target = float(rect.center().y())
        x = rect.right() - 5 if self.isRightToLeft() else rect.left() + 3
        if self._slide is not None:
            if self._slide.state() and self._slide.endValue() == target and x == self._mark_x:
                return
            self._slide.stop()
        # 只连接邻行，跨列、跳转和首次进入直接落位。
        if x != self._mark_x:
            self._mark_y = None
            self._mark_x = x
        if self._mark_y is not None and abs(target - self._mark_y) <= rect.height() + 1 and self.isVisible():
            if self._slide is None:
                self._slide = QVariantAnimation(self)
                self._slide.valueChanged.connect(self._move_mark)
            if retarget(
                self._slide,
                self._mark_y,
                target,
                duration=round(Animations.HOVER_MS * abs(target - self._mark_y) / max(1, rect.height())),
                curve=Animations.EASE_HOVER,
            ):
                return
        self._move_mark(target)

    def _move_mark(self, y):
        old = self._mark_y
        self._mark_y = y
        start = y if old is None else old
        self.update(self._mark_x - 1, int(min(start, y)) - 10, 5, int(abs(y - start)) + 21)

    def hideEvent(self, event):
        if self._slide is not None:
            self._slide.stop()
        self._mark_y = None
        super().hideEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        action = self.activeAction()
        if action is None or not action.isEnabled() or action.isSeparator():
            return
        from ..utils.design_tokens import Colors, qcolor_from_token

        rect = self.actionGeometry(action)
        y = self._mark_y if self._slide is not None and self._slide.state() else rect.center().y()
        x = rect.right() - 5 if self.isRightToLeft() else rect.left() + 3
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(qcolor_from_token(Colors.TEXT_ACCENT))
        painter.drawRoundedRect(QRectF(x, y - 7, 3, 14), 1.5, 1.5)
