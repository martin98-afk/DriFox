# plugins/qt_frontend/widgets/stop_button.py
"""发送/停止二合一按钮 — QPainter 自绘，发送图标 + 停止呼吸动效"""

import math
from typing import Optional

from PyQt5.QtCore import QPointF, QRectF, Qt, QVariantAnimation, pyqtSignal
from PyQt5.QtGui import (
    QColor,
    QIcon,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PyQt5.QtWidgets import QWidget
from ..utils.app_icon import AppIcon
from ..utils.design_tokens import Animations, Colors, opaque_surface_color, qcolor_from_token, readable_text_on

from ..utils.motion import LoopTimer, retarget
from .composer_buttons import HoverMotion


def _morph_rays(count):
    """每条射线的方向和到单位正方形的距离只与顶点数有关。"""
    rays = []
    for i in range(count):
        angle = math.tau * i / count - math.pi / 2
        x, y = math.cos(angle), math.sin(angle)
        rays.append((x, y, 1 / max(abs(x), abs(y))))
    return tuple(rays)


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
    _before_save_tip: str | None = None

    # 呼吸周期参数
    CYCLE_MS = 2500
    SCALE_AMPLITUDE = 0.14  # 缩放幅度 ±14%
    # [PERF] 33ms(30fps) → 50ms(20fps)：2.5s 周期的呼吸 + 32 顶点形变用 30fps
    # 属过采样（肉眼在慢速正弦上分辨不出），重绘量直接降 40%。相位推进按
    # FRAME_INTERVAL_MS 换算，角速度与周期完全不变。
    FRAME_INTERVAL_MS = 50
    MORPH_VERTICES = 32  # 多边形顶点数（越多越平滑）
    _RAYS = _morph_rays(MORPH_VERTICES)
    GLOW_STRENGTH = 0.55  # 辉光最大强度因子

    # 停止方块优先白色，浅色按钮与箭头共用可读前景。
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
        self._fade.valueChanged.connect(self._set_activation)
        self._init_mode_motion()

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
            from ..utils.theme_manager import theme_manager

            theme_manager.register_refresh_target(self)
            self.refresh_theme()
        except Exception:
            pass

    def _init_mode_motion(self):
        self._stop_level = float(self.is_stop_mode())
        self._mode_motion = QVariantAnimation(self)
        self._mode_motion.valueChanged.connect(self._set_stop_level)
        self._surface = None
        self._surface_key = None

    def refresh_live(self, *, undo):
        """绘制方法已替换，主题和尺寸相同也必须重新合成。回滚时恢复上次成功的画面。"""
        if "_mode_motion" not in self.__dict__:
            self._init_mode_motion()
        for name in ("_surface", "_surface_key", "_send_icons", "_square_color"):
            undo.callback(setattr, self, name, getattr(self, name))
        self._surface_key = None
        self._send_icons = {}
        self.refresh_theme()

    def refresh_theme(self):
        """主题切换时清除图标缓存"""
        self._square_color = QColor(self.SQUARE_COLOR)
        self._send_icons.clear()
        self._surface = None
        self.update()

    # ── 模式切换 ──────────────────────────────────────

    def set_send_mode(self):
        """切换到发送模式"""
        if not self.is_stop_mode():
            return
        self._mode = self.MODE_SEND
        self._timer.stop()
        self._transition_mode()
        self.set_send_enabled(self._send_enabled)

    def set_stop_mode(self):
        """切换到停止模式并启动呼吸动画"""
        if self.is_stop_mode():
            return
        self.set_saving_images(False)
        self._mode = self.MODE_STOP
        self._fade.stop()
        self._activation = 1.0
        self._timer.start()
        self._transition_mode()

    def set_saving_images(self, waiting: bool):
        """保存提示仅覆盖发送图标外圈，停止操作优先，沿用同一计时器。"""
        if waiting == (self._before_save_tip is not None) or self.is_stop_mode():
            return
        if waiting:
            self._before_save_tip = self.toolTip()
            self.setToolTip("正在保存图片，完成后发送")
            if Animations.motion_enabled():
                self._timer.start()
        else:
            self._timer.stop()
            self.setToolTip(self._before_save_tip or "")
            self._before_save_tip = None
        self.update()

    def _transition_mode(self):
        # 点击语义立刻切换，只有图标过渡。停止后快速重发沿用当前呼吸相位。
        target = float(self.is_stop_mode())
        duration = Animations.HOVER_MS if self.isVisible() else 0
        if not retarget(self._mode_motion, self._stop_level, target, duration=duration, epsilon=1 / 255):
            self._set_stop_level(target)
        self.update()

    def _set_stop_level(self, value):
        self._stop_level = value
        self.update()

    def set_send_enabled(self, enabled: bool):
        """设置发送模式下按钮是否可用"""
        if self.is_stop_mode():
            self._send_enabled = enabled
            return
        target = float(enabled)
        if self._mode_motion.state() == self._mode_motion.Running and not Animations.motion_enabled():
            self._mode_motion.stop()
            self._set_stop_level(0.0)
        if self._send_enabled == enabled and (
            self._activation == target or (self._fade.state() == self._fade.Running and Animations.motion_enabled())
        ):
            return
        self._send_enabled = enabled
        duration = Animations.FAST_MS if self.isVisible() else 0
        if not retarget(self._fade, self._activation, target, duration=duration, epsilon=1 / 255):
            self._set_activation(target)

    def hideEvent(self, a0):
        self._fade.stop()
        self._mode_motion.stop()
        self._stop_level = float(self.is_stop_mode())
        self._surface = None
        self._activation = float(self.is_stop_mode() or self._send_enabled)
        super().hideEvent(a0)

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
        hover = round(255 * self._hover.progress)
        start = opaque_surface_color(Colors.SEND_BTN_HOVER_START, hover, Colors.SEND_BTN_START)
        end = opaque_surface_color(
            Colors.SEND_BTN_HOVER_END or Colors.SEND_BTN_HOVER_START,
            hover,
            Colors.SEND_BTN_END or Colors.SEND_BTN_START,
        )
        if start.hslSaturation() > 45 and self._stop_level < 1:
            # 少量偏移让同色系的起止色在小圆面上仍能分辨。
            amount = 1 - self._stop_level
            start.setHsl((start.hslHue() - round(10 * amount)) % 360, start.hslSaturation(), start.lightness())
            end.setHsl((end.hslHue() + round(21 * amount)) % 360, end.hslSaturation(), end.lightness())
        return start, end

    def paintEvent(self, event):
        # 静止箭头和停止态底板只保留一帧。先在独立画布合成，缩短窗口绘制设备占用时间。
        Colors.refresh()
        ratio = self.devicePixelRatioF()
        key = (
            self.width(), self.height(), ratio, self._mode, self._send_enabled,
            self._stop_level, self._hover.progress, self._activation,
            Animations.motion_enabled(), Colors.SEND_BTN_START, Colors.SEND_BTN_END, Colors.SEND_BTN_HOVER_START,
            Colors.SEND_BTN_HOVER_END, Colors.TEXT_PRIMARY, Colors.CARD_BG, Colors.INPUT_FOCUS_BG_END,
        )
        if self._surface is None or self._surface_key != key:
            surface = QPixmap(math.ceil(self.width() * ratio), math.ceil(self.height() * ratio))
            surface.setDevicePixelRatio(ratio)
            surface.fill(Qt.transparent)
            layer = QPainter(surface)
            try:
                self._paint_surface(layer)
            finally:
                layer.end()
            self._surface = surface
            self._surface_key = key

        painter = QPainter(self)
        try:
            painter.drawPixmap(0, 0, self._surface)
            level = self._stop_level
            if level:
                painter.setRenderHint(QPainter.Antialiasing)
                painter.setOpacity(level * self._activation)
                self._draw_stop_square(painter, self.width() / 2, self.height() / 2)
            elif self._before_save_tip is not None:
                # 复用已缓存的底板和箭头，只有细弧随相位变化。减少动效时保留静态标记。
                painter.setRenderHint(QPainter.Antialiasing)
                painter.setPen(QPen(self._square_color, 1.6, Qt.SolidLine, Qt.RoundCap))
                angle = 90 - math.degrees(self._phase_scale) * 2 if Animations.motion_enabled() else 90
                painter.drawArc(QRectF(self.rect()).adjusted(4, 4, -4, -4), round(angle * 16), -115 * 16)
        finally:
            painter.end()

    def _paint_surface(self, painter):
        painter.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        center_x, center_y = w / 2, h / 2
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
                return
            painter.setOpacity(self._activation)

        start_color, end_color = self._get_bg_colors()
        grad = QLinearGradient(QPointF(0, 0), QPointF(w, h))
        grad.setColorAt(0.0, start_color)
        grad.setColorAt(1.0, end_color)
        painter.fillPath(bg_path, grad)

        # 仅在激活和悬停过渡时扫过一道高光，静止时不启动循环计时器。
        progress = self._activation if self._activation < 1 else self._hover.progress
        if self._stop_level == 0 and 0 < progress < 1 and Animations.motion_enabled():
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

        mid = opaque_surface_color(start_color.name(), 128, end_color.name())
        ink = readable_text_on(mid.name(), self.SQUARE_COLOR, 4.5)
        self._square_color = QColor(ink)
        if self._stop_level < 1:
            # 箭头先退场，避免两种符号长时间重叠。
            painter.setOpacity(self._activation * (1 - self._stop_level) ** 2)
            self._draw_send_icon(painter, center_x, center_y - lift - 3 * self._stop_level, ink)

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
        half = base_size * scale * (0.72 + 0.28 * self._stop_level) / 2.0

        # 1. 径向辉光脉冲（先画，在形状下层）
        if self._square_color.lightness() > 128:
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
        path = QPainterPath()
        for i, (cos_a, sin_a, square) in enumerate(self._RAYS):
            r = half * (square + (1 - square) * t)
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
            from ..utils.theme_manager import theme_manager

            theme_manager.unregister_refresh_target(self)
        except Exception:
            pass
