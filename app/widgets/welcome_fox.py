"""欢迎首页的矢量狐狸。只在控件可见时重绘，动画不参与布局。"""

from math import cos, exp, pi, sin
from typing import cast

from PyQt5.QtCore import QElapsedTimer, QPointF, Qt, QTimer, pyqtBoundSignal
from PyQt5.QtGui import QPainter
from PyQt5.QtSvg import QSvgRenderer
from PyQt5.QtWidgets import QAbstractButton

from app.utils.design_tokens import Animations
from app.widgets.fox_run import draw_back, draw_tail

# 坐标与原画统一，按各部位的旋转中心独立绘制。
_ART = b"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200">
<defs>
<linearGradient id="fxBody" x1="0" y1="0" x2=".8" y2="1"><stop stop-color="#ffad38"/><stop offset=".53" stop-color="#ff6716"/><stop offset="1" stop-color="#e84510"/></linearGradient>
<linearGradient id="fxEar" x1=".2" y1="0" x2=".7" y2="1"><stop stop-color="#ff8224"/><stop offset="1" stop-color="#eb4109"/></linearGradient>
<linearGradient id="fxBubble" x1=".6" y1="0" x2=".4" y2="1"><stop stop-color="#fff"/><stop offset="1" stop-color="#fff1df"/></linearGradient>
<radialGradient id="fxAura"><stop stop-color="#ff9d28" stop-opacity=".24"/><stop offset="1" stop-color="#ff9d28" stop-opacity="0"/></radialGradient>
<radialGradient id="fxShadow"><stop stop-color="#ff7819" stop-opacity=".3"/><stop offset="1" stop-color="#fc812a" stop-opacity="0"/></radialGradient>
</defs>
<g id="aura">
<circle cx="100" cy="99" r="95" fill="url(#fxAura)"/>
</g>
<g id="shadow">
<ellipse cx="98" cy="183" rx="50" ry="5" fill="url(#fxShadow)"/>
</g>
<g id="farEar">
<path d="M59 60Q64 41 83 36Q79 47 81 65Z" fill="url(#fxEar)"/>
</g>
<g id="ear">
<path d="M41 76C38 63 42 45 52 33Q59 52 71 60Z" fill="url(#fxBody)"/><path d="M46 66Q45 57 51 46L57 62Z" fill="#ffb057"/>
</g>
<g id="face">
<path fill="url(#fxBody)" d="M32 107C29 79 46 53 65 54C86 54 89 73 98 82Q104 89 113 90Q105 100 96 99C81 98 71 86 59 93Q44 100 46 124L37 115Z"/>
<path fill="#fff5df" d="M55 96Q64 84 80 91Q98 99 111 92Q103 100 84 102L62 107L47 113Q49 103 55 96Z"/>
<ellipse cx="69" cy="85" rx="5" ry="2" fill="#ed4808" opacity=".5"/>
<path d="M107 89Q112 87 115 90Q115 93 111 94Z" fill="#47241a"/>
</g>
<g id="eye">
<ellipse cx="78" cy="78" rx="4.3" ry="5.1" fill="#412619"/><circle cx="79.3" cy="76.3" r="1.45" fill="white"/>
</g>
<g id="bubble">
<path fill="url(#fxBubble)" stroke="#ffb458" stroke-opacity=".56" stroke-width="1.25" d="M130 32H155Q169 32 169 46V69Q169 84 154 84H136Q124 90 114 89L119 79Q113 75 113 68V47Q113 32 130 32Z"/>
<path fill="#ffaf35" transform="translate(131 70) scale(.4)" d="M0 -12C1.7 -3.2 3.2 -1.7 12 0C3.2 1.7 1.7 3.2 0 12C-1.7 3.2 -3.2 1.7 -12 0C-3.2 -1.7 -1.7 -3.2 0 -12Z"/>
</g>
<g id="star">
<path fill="#ff821b" transform="translate(144 60)" d="M0 -12C1.7 -3.2 3.2 -1.7 12 0C3.2 1.7 1.7 3.2 0 12C-1.7 3.2 -3.2 1.7 -12 0C-3.2 -1.7 -1.7 -3.2 0 -12Z"/>
</g>
</svg>"""


class WelcomeFox(QAbstractButton):
    IDLE_MS = 33
    INTERACTIVE_MS = 16
    FADE_OUT_MS = 160
    TURN_MS = 1840
    FADE_IN_MS = 220
    SPIN_MS = FADE_OUT_MS + TURN_MS + FADE_IN_MS

    def __init__(self, parent):
        super().__init__(parent)
        self.setAccessibleName("让小狐狸顺时针跑一圈")
        self.setObjectName("welcomeEmptyIcon")
        self.setFixedSize(128, 128)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._svg = QSvgRenderer(_ART, self)
        names = ("aura", "shadow", "star", "farEar", "ear", "face", "eye", "bubble")
        self._bounds = {name: self._svg.boundsOnElement(name) for name in names}
        self._clock = QElapsedTimer()
        self._clock.start()
        self._spin = QElapsedTimer()
        self._hover = 0.0
        self._last_tick = 0.0
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(self.IDLE_MS)
        self._timer.timeout.connect(self._tick)
        cast(pyqtBoundSignal, self.clicked).connect(self._start_spin)

    def _start_spin(self):
        # 连点不打断追尾动作，跑完一圈再回到待机姿势。
        if self._timer.isActive() and (not self._spin.isValid() or self._spin.elapsed() >= self.SPIN_MS):
            self._spin.start()
            # 高刷屏仅在点击反馈期间加密采样，空闲时恢复正常节奏。
            screen = self.screen()
            hz = min(120.0, max(60.0, screen.refreshRate())) if screen else 60.0
            self._timer.setInterval(int(1000 / hz))
            self.update()

    @staticmethod
    def _spin_angle(progress: float) -> float:
        # 前后各用四分之一的时间平滑加减速，中间匀速，避免过快掠过。
        ramp = 0.25
        edge = min(progress, 1 - progress)
        if edge < ramp:
            distance = (edge - ramp / pi * sin(pi * edge / ramp)) / 2
        else:
            distance = edge - ramp / 2
        angle = 360 * distance / (1 - ramp)
        return angle if progress <= 0.5 else 360 - angle

    @classmethod
    def _spin_pose(cls, ms: float) -> tuple[float, float]:
        """返回跑动进度与气泡透明度。气泡只在狐狸正立时淡入淡出。"""
        turn_ms = ms - cls.FADE_OUT_MS
        if turn_ms < 0:
            return 0.0, (1 + cos(pi * ms / cls.FADE_OUT_MS)) / 2
        if turn_ms < cls.TURN_MS:
            return turn_ms / cls.TURN_MS, 0.0
        fade = min(1.0, (turn_ms - cls.TURN_MS) / cls.FADE_IN_MS)
        return 1.0, (1 - cos(pi * fade)) / 2

    def sync_motion(self):
        if self.isVisible() and Animations.motion_enabled():
            if not self._timer.isActive():
                self._last_tick = self._clock.nsecsElapsed() / 1e6
                self._timer.start(self.IDLE_MS)
        else:
            self._timer.stop()
            self._hover = 0.0
            self._spin.invalidate()
        self.update()

    def showEvent(self, a0):
        super().showEvent(a0)
        self.sync_motion()

    def hideEvent(self, a0):
        self._timer.stop()
        self._spin.invalidate()
        self._hover = 0.0
        super().hideEvent(a0)

    def enterEvent(self, a0):
        super().enterEvent(a0)
        if self._timer.isActive() and not self._spin.isValid():
            self._timer.setInterval(self.INTERACTIVE_MS)

    def leaveEvent(self, a0):
        super().leaveEvent(a0)
        if self._timer.isActive() and not self._spin.isValid():
            self._timer.setInterval(self.INTERACTIVE_MS)

    def _tick(self):
        now = self._clock.nsecsElapsed() / 1e6
        weight = 1 - exp(-(now - self._last_tick) / 105)
        self._last_tick = now
        self._hover += (float(self.underMouse()) - self._hover) * weight
        if self._spin.isValid() and self._spin.elapsed() >= self.SPIN_MS:
            self._spin.invalidate()
        # 呼吸相位按实际时间计算。只在悬停过渡和追尾时提高采样率。
        if not self._spin.isValid():
            interval = self.INTERACTIVE_MS if abs(float(self.underMouse()) - self._hover) > 0.01 else self.IDLE_MS
            if self._timer.interval() != interval:
                self._timer.setInterval(interval)
        self.update()

    def paintEvent(self, e):
        active = self._timer.isActive()
        elapsed = self._clock.nsecsElapsed() / 1e6 if active else 0
        spin_ms = self._spin.nsecsElapsed() / 1e6 if active and self._spin.isValid() else self.SPIN_MS
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.scale(self.width() / 200, self.height() / 200)
        self._draw(p, elapsed, spin_ms)
        p.end()

    def _draw(self, p: QPainter, elapsed: float, spin_ms: float):
        t = elapsed % 5000 / 5000
        phase = t * 2 * pi
        wave = cos(phase)
        progress, opacity = self._spin_pose(spin_ms)
        arc = sin(pi * progress) ** 2

        def pose(x, y, angle=0.0, sx=1.0, sy=1.0):
            p.translate(x, y)
            p.rotate(angle)
            p.scale(sx, sy)
            p.translate(-x, -y)

        def layer(name, x=0, y=0, angle=0.0, sx=1.0, sy=1.0):
            p.save()
            pose(x, y, angle, sx, sy)
            self._svg.render(p, name, self._bounds[name])
            p.restore()

        layer("aura")
        layer("shadow", 98, 183, sx=0.85 + wave * 0.14 - arc * 0.24)

        # 同一条缓入缓出曲线沿脊背传递，尾尖比头部晚 90 毫秒收回。
        def stretch(delay_ms=0):
            local = (spin_ms - self.FADE_OUT_MS - delay_ms) / self.TURN_MS
            edge = max(0.0, min(local, 1 - local))
            return (1 - cos(pi * min(1.0, edge / 0.30))) / 2

        reach = stretch()
        tail_reach = stretch(90)

        # 追尾时光点留在外围，避免遮住耳尖。
        turn = self._spin_angle(progress)
        spread = 1 + 0.15 * reach
        for i, (x, y) in enumerate(((24, 72), (178, 123), (95, 23))):
            shimmer = 0.34 + 0.18 * sin(phase * 2 + i * 2.1) - reach * 0.07
            p.save()
            pose(100, 100, 16 * arc, spread, spread)
            p.translate(x, y)
            p.scale(shimmer, shimmer)
            p.rotate(phase * 180 / pi)
            p.translate(-144, -60)
            layer("star")
            p.restore()

        # 气泡淡出时先轻轻蓄力，转完后沿同一条曲线卸力，保留待机的呼吸节奏。
        tuck = (1 - opacity) * (1 - reach)
        stride = 3 * turn * pi / 180
        scale = 1 + self._hover * 0.04 * (1 - reach) - 0.055 * reach
        p.save()
        p.translate(0, (wave * 5 - 1 + sin(phase * 2)) * (1 - reach))
        pose(100, 100, turn, scale, scale)
        pose(100, 160, 0, 1 + 0.018 * tuck, 1 - 0.04 * tuck)

        # 头先前探，弓背和耳朵依次跟上。步幅按走过的弧长计算。
        neck = QPointF(reach * (12 + 6 * cos(stride)) - 2 * tuck, reach * (-5 + 3 * sin(stride)) + 3 * tuck)
        draw_back(p, neck, reach * (7 + 4 * cos(stride - 1.1)))
        p.save()
        p.translate(neck)
        tilt = 4 * (wave - 1) - 3 * self._hover + 1.8 * sin(phase * 2)
        pose(58, 100, tilt * (1 - reach) + 4 * tuck + reach * (-9 + 5 * sin(stride - 0.4)))
        ear_height = 1 - 0.14 * reach
        layer("farEar", 68, 61, -reach * (8 + 4 * sin(stride - 0.6)), sy=ear_height)
        flick = max(0.0, 1 - abs(t - 0.6) * 12)
        ear = -15 * flick * sin(phase * 12 + 0.3)
        layer("ear", 56, 66, ear * (1 - reach) - reach * (16 + 7 * sin(stride - 0.8)), sy=ear_height)
        layer("face")
        blink = min(1.0, min(abs(t - 0.14), abs(t - 0.74)) * 48)
        layer("eye", 78, 78, sy=1 - (1 - reach) * (1 - max(0.1, blink)))
        p.restore()
        tail = 6 * cos(phase + 0.5) + 2.5 * sin(phase * 3) - 2
        pose(77, 150, tail * (1 - tail_reach) + 3 * tuck)
        draw_tail(p, stride, tail_reach)
        p.restore()

        if opacity <= 0:
            return
        p.save()
        p.setOpacity(opacity)
        p.translate(6 + sin(phase) * 2, -8 + 4 * cos(phase + 0.65) + 4 * (1 - opacity))
        bubble_scale = 0.84 + 0.16 * opacity
        pose(119, 81, 0, bubble_scale, bubble_scale)
        pose(139, 61, 2 + wave * 5)
        layer("bubble")
        pulse = cos(t * 4 * pi)
        layer("star", 144, 60, 90 * (1 - wave), 1 - pulse * 0.18, 1 - pulse * 0.18)
        p.restore()
