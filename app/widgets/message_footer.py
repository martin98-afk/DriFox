"""助手回复页脚。操作与生成提示共用固定位置，动效只重绘该区域。"""

from PyQt5.QtCore import QEasingCurve, QPointF, QSize, Qt, QVariantAnimation
from PyQt5.QtGui import QFont, QFontMetrics, QIcon, QPainter
from PyQt5.QtWidgets import QHBoxLayout, QSizePolicy, QToolButton, QWidget

from app.utils.design_tokens import (
    Animations,
    Colors,
    _get_global_font,
    qcolor_from_token,
    scale_font_size,
    scale_icon_size,
)
from app.widgets.simple_hover_tooltip import install_hover_tooltip


class _FooterButton(QToolButton):
    """直接绘制图标和悬停底色，避免与消息入场的透明度效果嵌套。"""

    def __init__(self, icon, tooltip, parent):
        super().__init__(parent)
        self.setIcon(icon)
        self.setCursor(Qt.PointingHandCursor)
        glyph = scale_icon_size(16)
        self.setIconSize(QSize(glyph, glyph))
        side = max(28, glyph + 12)
        self.setFixedSize(side, side)
        policy = self.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.setSizePolicy(policy)
        self.setAccessibleName(tooltip)
        install_hover_tooltip(self, tooltip, delay_ms=200)
        self._hover = 0.0
        self._fade = None

    def _set_hover(self, value):
        self._hover = value
        self.update()

    def _hover_to(self, target):
        if self._fade is not None:
            self._fade.stop()
        if not self.isVisible() or not Animations.motion_enabled():
            self._set_hover(target)
            return
        if self._fade is None:
            self._fade = QVariantAnimation(self)
            self._fade.setDuration(Animations.HOVER_MS)
            self._fade.setEasingCurve(QEasingCurve.OutCubic)
            self._fade.valueChanged.connect(self._set_hover)
        self._fade.setStartValue(self._hover)
        self._fade.setEndValue(target)
        self._fade.start()

    def enterEvent(self, event):
        super().enterEvent(event)
        self._hover_to(1.0)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self._hover_to(0.0)

    def hideEvent(self, event):
        super().hideEvent(event)
        self._hover_to(0.0)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        opacity = self.parentWidget().action_opacity
        painter.setOpacity(opacity)
        color = qcolor_from_token(Colors.TEXT_PRIMARY)
        color.setAlpha(32 if self.isDown() else round(19 * self._hover))
        painter.setBrush(color)
        painter.setPen(qcolor_from_token(Colors.TEXT_ACCENT) if self.hasFocus() else Qt.NoPen)
        painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 6, 6)
        painter.setOpacity(opacity * (0.72 + 0.28 * self._hover))
        rect = self.rect()
        rect.setSize(self.iconSize())
        rect.moveCenter(self.rect().center())
        self.icon().paint(painter, rect, Qt.AlignCenter, QIcon.Normal if self.isEnabled() else QIcon.Disabled)


class FooterActions(QWidget):
    """只在可见的流式回复中呼吸。结束时交叉淡入按钮，隐藏及减少动效时直接落定。"""

    def __init__(self, parent):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.setAccessibleName("回复操作")
        self.streaming = False
        self.action_opacity = 1.0
        self._pulse = 1.0
        self._animation = None
        self.refresh_style()

    def refresh_style(self):
        font = QFont(_get_global_font())
        font.setPixelSize(scale_font_size(10))
        self.setFont(font)
        self.setMinimumWidth(QFontMetrics(font).horizontalAdvance("生成中") + 22)
        self.update()

    def add_button(self, icon, tooltip):
        button = _FooterButton(icon, tooltip, self)
        self.layout().addWidget(button)
        return button

    def set_streaming(self, active, *, animate=True):
        if self.streaming == active:
            if not animate and self._animation is not None:
                self._sync_motion(False)
            return
        self.streaming = active
        self.setAccessibleName("生成中" if active else "回复操作")
        for i in range(self.layout().count()):
            self.layout().itemAt(i).widget().setVisible(not active)
        self._sync_motion(animate)

    def _sync_motion(self, animate):
        if self._animation is not None:
            self._animation.stop()
        self._pulse = 1.0
        self.action_opacity = 0.0 if self.streaming else 1.0
        self.update()
        if not animate or not self.isVisible() or not Animations.motion_enabled():
            return
        if self._animation is None:
            self._animation = QVariantAnimation(self)
            self._animation.valueChanged.connect(self._frame)
        anim = self._animation
        anim.setLoopCount(-1 if self.streaming else 1)
        anim.setDuration(1500 if self.streaming else 180)
        anim.setEasingCurve(QEasingCurve.InOutSine)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        self._frame(0.0)
        anim.start()

    def _frame(self, value):
        if self.streaming:
            self._pulse = 0.35 + 0.65 * abs(2 * value - 1)
        else:
            self.action_opacity = value
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        if self.streaming:
            self._sync_motion(True)

    def hideEvent(self, event):
        self._sync_motion(False)
        super().hideEvent(event)

    def paintEvent(self, event):
        if self.action_opacity >= 1.0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        accent = qcolor_from_token(Colors.TEXT_ACCENT)
        painter.setOpacity((1.0 - self.action_opacity) * self._pulse)
        painter.setPen(Qt.NoPen)
        painter.setBrush(accent)
        painter.drawEllipse(QPointF(11, self.height() / 2), 4, 4)
        painter.setOpacity(1.0 - self.action_opacity)
        painter.setPen(accent)
        painter.drawText(self.rect().adjusted(20, 0, 0, 0), Qt.AlignLeft | Qt.AlignVCenter, "生成中")
