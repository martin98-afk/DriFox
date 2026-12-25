"""助手回复页脚。操作与生成提示共用固定位置，动效只重绘该区域。"""

from math import cos, tau

from PyQt5.QtCore import QEasingCurve, QRectF, QSize, Qt, QVariantAnimation
from PyQt5.QtGui import QBrush, QColor, QFont, QFontMetrics, QGradient, QIcon, QLinearGradient, QPainter, QPen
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


def footer_font_size() -> int:
    """常规字号跟随界面，大字号每增加 3px 页脚增加 2px。"""
    size = scale_font_size(10)
    return size - max(0, size - 10) // 3


class _FooterButton(QToolButton):
    """直接绘制图标和悬停底色，避免与消息入场的透明度效果嵌套。"""

    def __init__(self, icon, tooltip, parent):
        super().__init__(parent)
        self.setIcon(icon)
        self.setCursor(Qt.PointingHandCursor)
        self.refresh_size()
        policy = self.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.setSizePolicy(policy)
        self.setAccessibleName(tooltip)
        install_hover_tooltip(self, tooltip, delay_ms=200)
        self._hover = 0.0
        self._fade = None

    def refresh_size(self):
        # 图形跟随页脚文字，保留原按钮的点击面积。
        glyph = max(12, footer_font_size())
        self.setIconSize(QSize(glyph, glyph))
        side = max(28, scale_icon_size(16) + 12)
        self.setFixedSize(side, side)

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
    """生成中显示流动波形，结束时从当前帧淡入按钮。隐藏与减少动效时停用动画。"""

    def __init__(self, parent):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.setAccessibleName("回复操作")
        self.streaming = False
        self.action_opacity = 1.0
        self._phase = 0.0
        self._animation = None
        self.refresh_style()

    def refresh_style(self):
        font = QFont(_get_global_font())
        font.setPixelSize(footer_font_size())
        self.setFont(font)
        self._label_width = QFontMetrics(font).horizontalAdvance("生成中")
        self.setMinimumWidth(self._label_width + 22)
        # 主题色决定主色相，纯黑白主题用蓝紫色。只在主题变更时计算颜色。
        accent = qcolor_from_token(Colors.TEXT_ACCENT)
        hue = accent.hslHue() if accent.hslSaturation() > 45 else 220
        dark = qcolor_from_token(Colors.TEXT_PRIMARY).lightness() > 128

        def tone(offset):
            h = (hue + offset) % 360
            lightness = 185 if dark else (85 if 45 <= h <= 185 else 118)
            return QColor.fromHsl(h, 212, lightness)

        self._ink = tone(0)
        self._trail = tone(43)
        self._glint = tone(-24)
        for i in range(self.layout().count()):
            self.layout().itemAt(i).widget().refresh_size()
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
        if self.streaming:
            self._phase = 0.0
        self.action_opacity = 0.0 if self.streaming else 1.0
        self.update()
        if not animate or not self.isVisible() or not Animations.motion_enabled():
            return
        if self._animation is None:
            self._animation = QVariantAnimation(self)
            self._animation.valueChanged.connect(self._frame)
        anim = self._animation
        anim.setLoopCount(-1 if self.streaming else 1)
        anim.setDuration(2100 if self.streaming else 180)
        # 循环相位匀速推进，波峰在首尾自然接续。仅收尾使用缓动。
        anim.setEasingCurve(QEasingCurve.Linear if self.streaming else QEasingCurve.InOutSine)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        self._frame(0.0)
        anim.start()

    def _frame(self, value):
        if self.streaming:
            self._phase = value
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
        remaining = 1.0 - self.action_opacity
        painter.setOpacity(remaining)

        # 波形和文字共用一束移动高光。渐变两端同色，跨周期时无跳色。
        span = self._label_width + 42
        start = (self._phase - 0.5) * span
        gradient = QLinearGradient(start, 0, start + span, 0)
        gradient.setSpread(QGradient.RepeatSpread)
        gradient.setStops([(0, self._ink), (0.32, self._trail), (0.50, self._glint), (0.75, self._ink)])
        brush = QBrush(gradient)
        painter.setPen(Qt.NoPen)
        painter.setBrush(brush)
        center = self.height() / 2
        scale = min(1.0, self.font().pixelSize() / 14)
        # 两组错相波叠加，外侧较短。收尾时从最后一帧收拢，避免先复位再淡出。
        for i in range(-2, 3):
            wave = 0.5 + 0.36 * cos(tau * (2 * self._phase - i * 0.16))
            wave += 0.14 * cos(tau * (3 * self._phase + i * 0.09))
            height = 3 + (12 - 2.5 * abs(i)) * scale * wave * remaining
            x = 10 + i * 3.3
            painter.drawRoundedRect(QRectF(x - 1.1, center - height / 2, 2.2, height), 1.1, 1.1)
        painter.setPen(QPen(brush, 1))
        painter.drawText(self.rect().adjusted(21, 0, 0, 0), Qt.AlignLeft | Qt.AlignVCenter, "生成中")
