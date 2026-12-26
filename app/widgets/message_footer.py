"""消息页脚。操作与生成提示共用固定位置，动效只重绘该区域。"""

from math import cos, tau

from PyQt5.QtCore import QAbstractAnimation, QEasingCurve, QRectF, QSize, Qt, QVariantAnimation
from PyQt5.QtGui import QColor, QGradient, QIcon, QLinearGradient, QPainter
from PyQt5.QtWidgets import QHBoxLayout, QSizePolicy, QToolButton, QWidget

from app.utils.design_tokens import (
    Animations,
    Colors,
    qcolor_from_token,
    scale_font_size,
    scale_icon_size,
)
from app.utils.motion import retarget
from app.widgets.simple_hover_tooltip import install_hover_tooltip, set_initial_hover_text


def footer_font_size() -> int:
    """常规字号跟随界面，大字号每增加 3px 页脚增加 2px。"""
    size = scale_font_size(10)
    return size - max(0, size - 10) // 3


class _FooterButton(QToolButton):
    """直接绘制图标和悬停底色，避免与消息入场的透明度效果嵌套。"""

    def __init__(self, icon, tooltip, parent):
        super().__init__(parent)
        self.setIcon(icon)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_size()
        policy = self.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.setSizePolicy(policy)
        self.setAccessibleName(tooltip)
        set_initial_hover_text(self, tooltip)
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
        if not self.isVisible() or not self.isEnabled() or not Animations.motion_enabled():
            if self._fade is not None:
                self._fade.stop()
            self._set_hover(target if self.isVisible() and self.isEnabled() else 0.0)
            return
        if self._fade is None:
            self._fade = QVariantAnimation(self)
            self._fade.valueChanged.connect(self._set_hover)
        if not retarget(
            self._fade, self._hover, target, duration=Animations.HOVER_MS, curve=Animations.EASE_HOVER, epsilon=1 / 255
        ):
            self._set_hover(target)

    def enterEvent(self, a0):
        # 历史卡片批量创建，只有实际悬停的按钮需要过滤器。补给它首次进入事件。
        if handler := install_hover_tooltip(self, delay_ms=200):
            handler.eventFilter(self, a0)
        super().enterEvent(a0)
        self._hover_to(1.0)

    def leaveEvent(self, a0):
        super().leaveEvent(a0)
        self._hover_to(0.0)

    def hideEvent(self, a0):
        super().hideEvent(a0)
        self._hover_to(0.0)

    def paintEvent(self, a0):
        parent = self.parentWidget()
        if parent is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        opacity = parent.action_opacity
        painter.setOpacity(opacity)
        # 与输入工具按钮共用主题强调色，按下只收紧图标，不改变点击区域或布局。
        if self._hover or self.isDown() or self.hasFocus():
            accent = qcolor_from_token(Colors.TEXT_ACCENT)
            painter.setPen(accent if self.hasFocus() else Qt.PenStyle.NoPen)
            accent.setAlpha(38 if self.isDown() else round(23 * self._hover))
            painter.setBrush(accent)
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5), 7, 7)
        painter.setOpacity(opacity * (0.72 + 0.28 * self._hover))
        rect = self.rect()
        rect.setSize(self.iconSize())
        rect.moveCenter(self.rect().center())
        if self.isDown() and Animations.motion_enabled():
            rect.adjust(1, 1, -1, -1)
        self.icon().paint(
            painter, rect, Qt.AlignmentFlag.AlignCenter, QIcon.Mode.Normal if self.isEnabled() else QIcon.Mode.Disabled
        )


class UserFooterActions(QWidget):
    """用户操作栏只改变绘制透明度，保留整行几何，避免嵌套卡片入场效果。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setAccessibleName("提问操作")
        layout = self._row = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        policy = self.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.setSizePolicy(policy)
        self.action_opacity = 0.0
        self._reveal = QVariantAnimation(self)
        self._reveal.valueChanged.connect(self._set_opacity)

    def add_button(self, icon, tooltip):
        button = _FooterButton(icon, tooltip, self)
        button.setIconSize(QSize(16, 16))
        button.setFixedSize(26, 26)
        self._row.addWidget(button)
        return button

    def _set_opacity(self, value):
        self.action_opacity = value
        self.update()

    def set_revealed(self, visible):
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, not visible)
        if visible:
            self.show()
        target = float(visible)
        duration = round(Animations.HOVER_MS * abs(target - self.action_opacity)) if self.isVisible() else 0
        if not retarget(
            self._reveal,
            self.action_opacity,
            target,
            duration=duration,
            curve=Animations.EASE_HOVER,
            epsilon=1 / 255,
            on_finished=None if visible else self.hide,
        ):
            self._set_opacity(target)
            if not visible:
                self.hide()

    def hideEvent(self, a0):
        self._reveal.stop()
        self.action_opacity = 0.0
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        super().hideEvent(a0)


class FooterActions(QWidget):
    """生成中显示流动波形，结束时从当前帧淡入按钮。隐藏与减少动效时停用动画。"""

    def __init__(self, parent):
        super().__init__(parent)
        layout = self._row = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.setAccessibleName("回复操作")
        self.streaming = False
        self.action_opacity = 1.0
        self._phase = 0.0
        self._wave_clipped = False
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
        for button in self.findChildren(_FooterButton):
            button.refresh_size()
        self.update()

    def add_button(self, icon, tooltip):
        button = _FooterButton(icon, tooltip, self)
        self._row.addWidget(button)
        return button

    def set_streaming(self, active, *, animate=True):
        if self.streaming == active:
            if not animate and self._animation is not None:
                self._sync_motion(False)
            return
        self.streaming = active
        self.setAccessibleName("生成中" if active else "回复操作")
        for button in self.findChildren(_FooterButton):
            button.setVisible(not active)
        self._sync_motion(animate)

    def _sync_motion(self, animate):
        self._wave_clipped = False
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
            # 滚出聊天区时 Qt 不会发送 hideEvent。离屏暂停，在下一次可见绘制时续播。
            anim = self._animation
            if anim is not None and anim.state() == QAbstractAnimation.State.Running and self.visibleRegion().isEmpty():
                self._wave_clipped = True
                anim.pause()
                return
            self._phase = value % 1.0
            # 11 根波柱最远到中心外 23.85 像素，半高至多 8.35。外扩抗锯齿边缘，
            # 只使波形所在矩形失效，保留其余操作区及透明背景。收尾仍刷新完整按钮。
            self.update(self.width() // 2 - 26, self.height() // 2 - 11, 53, 23)
        else:
            self.action_opacity = value
            self.update()

    def showEvent(self, a0):
        super().showEvent(a0)
        if self.streaming:
            self._sync_motion(True)

    def hideEvent(self, a0):
        self._sync_motion(False)
        super().hideEvent(a0)

    def paintEvent(self, a0):
        if self._wave_clipped and self._animation is not None and not self.visibleRegion().isEmpty():
            self._wave_clipped = False
            if Animations.motion_enabled():
                self._animation.resume()
            else:
                self._animation.stop()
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
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(gradient)
        for i in range(-5, 6):
            # 叠加反向小波，收尾时从最后一帧向中线收拢。
            wave = 0.5 + 0.34 * cos(tau * (travel - i / 11))
            wave += 0.16 * cos(tau * (3 * self._phase + i / 6))
            height = 2 * radius + (14 - 2 * abs(i)) * scale * wave * remaining
            x = cx + i * step
            painter.drawRoundedRect(QRectF(x - radius, cy - height / 2, 2 * radius, height), radius, radius)
