# app/widgets/stop_button.py
"""发送/停止二合一按钮 — QPainter 自绘，发送图标 + 停止呼吸动效"""

import math
from typing import Optional

from PyQt5.QtCore import QEasingCurve, QPointF, Qt, QVariantAnimation, pyqtSignal
from PyQt5.QtGui import (
    QColor,
    QIcon,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QRadialGradient,
)
from PyQt5.QtWidgets import QWidget
from app.utils.app_icon import AppIcon
from app.utils.design_tokens import Animations, Colors, opaque_surface_color, qcolor_from_token, readable_text_on

from app.utils.motion import LoopTimer
from app.widgets.composer_buttons import HoverMotion


class SendStopButton(QWidget):
    """发送/停止二合一按钮

    一个控件替代 TransparentToolButton + AnimatedStopButton 两个按钮。

    两种模式：
    - 发送模式 (MODE_SEND)：主题色圆底 + AppIcon.SEND 图标
    - 停止模式 (MODE_STOP)：主题色圆底 + 缩放呼吸方块
    """

    clicked = pyqtSignal()

    MODE_SEND = 0
    MODE_STOP = 1

    # 呼吸周期参数
    CYCLE_MS = 2500
    SCALE_AMPLITUDE = 0.14  # 缩放幅度 ±14%
    # [PERF] 33ms(30fps) → 50ms(20fps)：2.5s 周期的呼吸 + 32 顶点形变用 30fps
    # 属过采样（肉眼在慢速正弦上分辨不出），重绘量直接降 40%。相位推进按
    # FRAME_INTERVAL_MS 换算，角速度与周期完全不变。
    FRAME_INTERVAL_MS = 50
    MORPH_VERTICES = 32  # 多边形顶点数（越多越平滑）
    GLOW_STRENGTH = 0.55  # 辉光最大强度因子

    # 停止方块颜色（深浅主题统一用白色）
    SQUARE_COLOR = "#FFFFFF"

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setFixedSize(34, 34)
        self.setCursor(Qt.PointingHandCursor)
        self.setMouseTracking(True)

        # 状态
        self._mode = self.MODE_SEND
        self._send_enabled = True  # 发送模式下是否可用（有文本）
        self._hover = HoverMotion(self)
        self._activation = 1.0
        self._fade = QVariantAnimation(self)
        self._fade.setDuration(Animations.FAST_MS)
        self._fade.setEasingCurve(QEasingCurve(Animations.EASE_OUT))
        self._fade.valueChanged.connect(self._set_activation)

        # 动画状态 — 两个独立连续累计的相位（弧度），保证 sin() 回绕点连续
        self._phase_scale = 0.0  # 缩放相位，每个 CYCLE_MS 走 2π
        self._phase_shape = 0.0  # 形状相位，比缩放稍慢
        # 用 LoopTimer 统一门控：按钮不可见 / 系统「减少动态效果」时跳过回调，
        # 不再让 20fps 的呼吸重绘空转（流式期间它一直在屏幕角落跑）。
        self._timer = LoopTimer(self, self.FRAME_INTERVAL_MS, self._advance)

        # 颜色
        self._square_color = QColor(self.SQUARE_COLOR)
        self._send_icons: dict[str, QIcon] = {}

        # 注册主题刷新
        self._register_theme()

    # ── 主题 ──────────────────────────────────────────

    def _register_theme(self):
        try:
            from app.utils.theme_manager import theme_manager

            theme_manager.register_refresh_target(self)
            self.refresh_theme()
        except Exception:
            pass

    def refresh_theme(self):
        """主题切换时清除图标缓存"""
        self._square_color = QColor(self.SQUARE_COLOR)
        self._send_icons.clear()
        self.update()

    # ── 模式切换 ──────────────────────────────────────

    def set_send_mode(self):
        """切换到发送模式"""
        self._mode = self.MODE_SEND
        self._timer.stop()
        self._phase_scale = 0.0
        self._phase_shape = 0.0
        self.update()

    def set_stop_mode(self):
        """切换到停止模式并启动呼吸动画"""
        self._mode = self.MODE_STOP
        self._fade.stop()
        self._activation = 1.0
        self._phase_scale = 0.0
        self._phase_shape = 0.0
        self._timer.start()
        self.update()

    def set_send_enabled(self, enabled: bool):
        """设置发送模式下按钮是否可用"""
        target = float(enabled)
        if self._send_enabled == enabled and (self._activation == target or self._fade.state() == self._fade.Running):
            return
        self._send_enabled = enabled
        self._fade.stop()
        if self.isVisible() and Animations.motion_enabled() and not self.is_stop_mode():
            self._fade.setStartValue(self._activation)
            self._fade.setEndValue(target)
            self._fade.start()
        else:
            self._set_activation(target)

    def _set_activation(self, value: float):
        self._activation = value
        self.update()

    def is_stop_mode(self) -> bool:
        return self._mode == self.MODE_STOP

    # ── 动画 ──────────────────────────────────────────

    def _advance(self):
        """每帧推进两个相位；回绕到 [0, 2π) 时 sin 值天然连续"""
        delta = self.FRAME_INTERVAL_MS / self.CYCLE_MS * 2 * math.pi
        self._phase_scale += delta
        self._phase_shape += delta * 0.7  # 形状相位比缩放稍慢
        if self._phase_scale >= 2 * math.pi:
            self._phase_scale -= 2 * math.pi
        if self._phase_shape >= 2 * math.pi:
            self._phase_shape -= 2 * math.pi
        self.update()

    # ── 事件 ──────────────────────────────────────────

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)

    # ── 绘制 ──────────────────────────────────────────

    def _get_bg_colors(self):
        """从当前主题取色。悬停时亮部滑向箭头，灰阶主题保留原来的明暗。"""
        Colors.refresh()
        hover = round(255 * self._hover.progress)
        start = opaque_surface_color(Colors.SEND_BTN_HOVER_START, hover, Colors.SEND_BTN_START)
        end = opaque_surface_color(
            Colors.SEND_BTN_HOVER_END or Colors.SEND_BTN_HOVER_START,
            hover,
            Colors.SEND_BTN_END or Colors.SEND_BTN_START,
        )
        if start.hslSaturation() > 45 and not self.is_stop_mode():
            # 少量偏移让同色系的起止色在小圆面上仍能分辨。
            start.setHsl((start.hslHue() - 10) % 360, start.hslSaturation(), start.lightness())
            end.setHsl((end.hslHue() + 21) % 360, end.hslSaturation(), end.lightness())
        return start, end

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        w, h = self.width(), self.height()
        center_x, center_y = w / 2, h / 2
        start_color, end_color = self._get_bg_colors()
        bg_path = QPainterPath()
        # 保持点击范围，悬停时圆面上浮并让出一圈高光。
        active = self.is_stop_mode() or self._send_enabled
        lift = self._hover.progress if active and Animations.motion_enabled() else 0.0
        radius = min(center_x, center_y) - 2.0 + lift
        bg_path.addEllipse(QPointF(center_x, center_y), radius, radius)

        if not self.is_stop_mode() and self._activation < 1:
            # 空草稿只留中性灰色，开始输入时平滑过渡到主题色。
            muted = opaque_surface_color(Colors.TEXT_PRIMARY, 18, Colors.CARD_BG.format(alpha=255))
            arrow = opaque_surface_color(Colors.TEXT_PRIMARY, 130, muted.name())
            painter.fillPath(bg_path, muted)
            self._draw_send_icon(painter, center_x, center_y, arrow.name())
            if not self._activation:
                painter.end()
                return
            painter.setOpacity(self._activation)

        grad = QLinearGradient(QPointF(0, 0), QPointF(w, h))
        grad.setColorAt(0.0, start_color)
        grad.setColorAt(1.0, end_color)
        painter.fillPath(bg_path, grad)

        # 仅在激活和悬停过渡时扫过一道高光，静止时不启动循环计时器。
        progress = self._activation if self._activation < 1 else self._hover.progress
        if not self.is_stop_mode() and 0 < progress < 1 and Animations.motion_enabled():
            offset = (progress * 1.8 - 0.6) * w
            shine = QLinearGradient(offset, 0, offset + 0.44 * w, 0.16 * h)
            shine.setColorAt(0.0, QColor(255, 255, 255, 0))
            shine.setColorAt(0.5, QColor(255, 255, 255, 55))
            shine.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.fillPath(bg_path, shine)

        # 深色按钮与深色卡片相近时，以主题文字色勾出一圈细边，区分空草稿。
        if abs(start_color.lightness() - qcolor_from_token(Colors.INPUT_FOCUS_BG_END).lightness()) < 36:
            rim = qcolor_from_token(Colors.TEXT_PRIMARY)
            rim.setAlpha(85)
            painter.setPen(rim)
            painter.drawPath(bg_path)

        # 2. 根据模式绘制内容
        if self._mode == self.MODE_SEND:
            mid = opaque_surface_color(start_color.name(), 128, end_color.name())
            self._draw_send_icon(painter, center_x, center_y - lift, readable_text_on(mid.name(), "#ffffff", 4.5))
        else:
            self._draw_stop_square(painter, center_x, center_y)

        painter.end()

    def _draw_send_icon(self, painter: QPainter, cx: float, cy: float, foreground: str):
        """绘制 AppIcon.SEND 发送图标（透明度由 paintEvent 统一控制）"""
        icon = self._send_icons.get(foreground)
        if icon is None:
            icon = AppIcon.SEND.icon(color=QColor(foreground))
            self._send_icons[foreground] = icon
        icon_size = 20
        painter.save()
        painter.translate(cx - icon_size / 2, cy - icon_size / 2)
        icon.paint(painter, 0, 0, icon_size, icon_size, Qt.AlignCenter, QIcon.Normal)
        painter.restore()

    def _draw_stop_square(self, painter: QPainter, cx: float, cy: float):
        """多边形呼吸停止动画

        两层效果：
        1. 径向辉光脉冲 — 背后扩散/收缩的白色光晕
        2. 多边形变形 — 32 顶点在「方形 ↔ 八角 ↔ 正圆」之间平滑过渡
        """
        scale = 1.0 + self.SCALE_AMPLITUDE * math.sin(self._phase_scale)
        base_size = 17
        half = base_size * scale / 2.0

        # 1. 径向辉光脉冲（先画，在形状下层）
        self._draw_glow_pulse(painter, cx, cy, half)

        # 2. 多边形变形：t=0 方形 → t=0.5 八角 → t=1 正圆
        t = (math.sin(self._phase_shape) + 1.0) / 2.0
        morph_path = self._build_morph_path(half, t)

        painter.save()
        painter.translate(cx, cy)
        painter.fillPath(morph_path, self._square_color)
        painter.restore()

    def _build_morph_path(self, half: float, t: float) -> QPainterPath:
        """构建方形→正圆平滑变形路径（坐标相对于中心）。

        原理：对每个顶点，计算方形半径和圆形半径，在二者间插值。
        方形半径公式：half / max(|cos θ|, |sin θ|)
        圆形半径公式：half
        """
        n = self.MORPH_VERTICES
        path = QPainterPath()

        for i in range(n):
            angle = 2.0 * math.pi * i / n - math.pi / 2.0  # 从 12 点钟开始
            cos_a = math.cos(angle)
            sin_a = math.sin(angle)

            # 该角度上方形边界的距离
            denom = max(abs(cos_a), abs(sin_a))
            square_r = half / denom if denom > 0.001 else half * 1.42
            circle_r = half

            r = circle_r + (square_r - circle_r) * (1.0 - t)

            x = r * cos_a
            y = r * sin_a
            if i == 0:
                path.moveTo(x, y)
            else:
                path.lineTo(x, y)

        path.closeSubpath()
        return path

    def _draw_glow_pulse(self, painter: QPainter, cx: float, cy: float, half: float):
        """径向辉光脉冲 — 中心最亮、边缘透明，呼吸节奏与方块同步。"""
        pulse = (math.sin(self._phase_scale + math.pi / 2.0) + 1.0) / 2.0  # 0..1，与缩放相位差90°
        glow_radius = half * (1.2 + pulse * 0.8)  # 辉光半径 1.2x~2.0x
        center_alpha = int(255 * self.GLOW_STRENGTH * pulse)
        edge_alpha = 0

        gradient = QRadialGradient(QPointF(cx, cy), glow_radius)
        gradient.setColorAt(0.0, QColor(255, 255, 255, center_alpha))
        gradient.setColorAt(0.3, QColor(255, 255, 255, int(center_alpha * 0.45)))
        gradient.setColorAt(0.6, QColor(255, 255, 255, int(center_alpha * 0.12)))
        gradient.setColorAt(1.0, QColor(255, 255, 255, edge_alpha))

        painter.setBrush(gradient)
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(QPointF(cx, cy), glow_radius, glow_radius)

    def __del__(self):
        try:
            from app.utils.theme_manager import theme_manager

            theme_manager.unregister_refresh_target(self)
        except Exception:
            pass
