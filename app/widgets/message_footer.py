"""助手回复页脚。操作与生成提示共用固定位置，动效只重绘该区域。"""

from math import cos, tau

from PyQt5.QtCore import QEasingCurve, QRectF, QSize, Qt, QVariantAnimation
from PyQt5.QtGui import QColor, QGradient, QIcon, QLinearGradient, QPainter
from PyQt5.QtWidgets import QHBoxLayout, QSizePolicy, QToolButton, QWidget

from app.utils.design_tokens import (
    Animations,
    Colors,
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
            self._phase = value % 1.0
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
        painter.setOpacity(remaining * remaining)

        # 隐藏按钮保留原尺寸，波形始终在操作区内居中，不移动右侧的模型和计时。
        cx, cy = self.width() / 2, self.height() / 2
        scale = min(1.0, self.height() / 34)
        step = 4.5 * scale
        radius = 1.35 * scale

        # 高光跟随主波峰由左向右扫过，重复渐变在周期边界保持连续。
        travel = 2 * self._phase
        span = step * 11
        start = cx + (travel - 0.5) * span
        gradient = QLinearGradient(start, 0, start + span, 0)
        gradient.setSpread(QGradient.RepeatSpread)
        gradient.setStops(
            [(0, self._trail), (0.28, self._ink), (0.5, self._glint), (0.82, self._ink), (1, self._trail)]
        )
        painter.setPen(Qt.NoPen)
        painter.setBrush(gradient)
        for i in range(-5, 6):
            # 叠加反向小波，收尾时从最后一帧向中线收拢。
            wave = 0.5 + 0.34 * cos(tau * (travel - i / 11))
            wave += 0.16 * cos(tau * (3 * self._phase + i / 6))
            height = 2 * radius + (14 - 2 * abs(i)) * scale * wave * remaining
            x = cx + i * step
            painter.drawRoundedRect(QRectF(x - radius, cy - height / 2, 2 * radius, height), radius, radius)
