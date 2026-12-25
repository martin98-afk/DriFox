"""欢迎首页的矢量狐狸。只在控件可见时重绘，动画不参与布局。"""

from math import cos, exp, pi, sin

from PyQt5.QtCore import QElapsedTimer, Qt, QTimer
from PyQt5.QtGui import QPainter
from PyQt5.QtSvg import QSvgRenderer
from PyQt5.QtWidgets import QAbstractButton

from app.utils.design_tokens import Animations
from app.widgets.fox_run import draw_running_body

# 坐标与原画统一，按各部位的旋转中心独立绘制。
_ART = b"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200">
<defs>
<linearGradient id="fxBody" x1="0" y1="0" x2=".8" y2="1"><stop stop-color="#ffad38"/><stop offset=".53" stop-color="#ff6716"/><stop offset="1" stop-color="#e84510"/></linearGradient>
<linearGradient id="fxEar" x1=".2" y1="0" x2=".7" y2="1"><stop stop-color="#ff8224"/><stop offset="1" stop-color="#eb4109"/></linearGradient>
<linearGradient id="fxTail" x1=".1" y1=".9" x2="1" y2=".25"><stop stop-color="#ff5718"/><stop offset=".55" stop-color="#ff8f24"/><stop offset="1" stop-color="#ffca55"/></linearGradient>
<linearGradient id="fxTip" x1="0" y1=".6" x2="1" y2=".2"><stop stop-color="#ffdec0"/><stop offset="1" stop-color="#fffdf3"/></linearGradient>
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
<g id="body">
<path fill="url(#fxBody)" d="M45 67C25 91 26 132 55 154Q72 167 99 164L95 142C62 128 71 110 86 99L52 74Z"/>
<path fill="url(#fxTip)" d="M58 148C39 130 40 95 64 84L88 96C78 107 71 116 81 127L92 136L77 153Z"/>
<path fill="#f37117" d="M62 145Q66 129 88 117Q86 124 106 130L97 146Z"/>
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
<g id="tail">
<path fill="url(#fxTail)" d="M55 150C75 125 96 134 122 122C139 114 154 104 162 94C169 132 144 166 106 169Q73 172 55 150Z"/>
<path fill="url(#fxTip)" d="M115 125Q148 111 162 94C166 114 160 133 146 149Q143 137 130 136L135 130Q127 126 115 125Z"/>
<path d="M57 149Q73 135 99 133Q72 141 63 152Z" fill="#ffd18c" opacity=".58"/>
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
    FADE_OUT_MS = 160
    TURN_MS = 1840
    FADE_IN_MS = 220
    SPIN_MS = FADE_OUT_MS + TURN_MS + FADE_IN_MS

    def __init__(self, parent):
        super().__init__(parent)
        self.setAccessibleName("让小狐狸顺时针跑一圈")
        self.setObjectName("welcomeEmptyIcon")
        self.setFixedSize(128, 128)
        self.setCursor(Qt.PointingHandCursor)
        self._svg = QSvgRenderer(_ART, self)
        self._clock = QElapsedTimer()
        self._clock.start()
        self._spin = QElapsedTimer()
        self._hover = 0.0
        self._last_tick = 0.0
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        self.clicked.connect(self._start_spin)

    def _start_spin(self):
        # 连点不重置角度，确保这一圈完整落回原位。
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
        """返回转身进度与气泡透明度。气泡只在狐狸正立时淡入淡出。"""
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
                self._timer.start(16)
        else:
            self._timer.stop()
            self._hover = 0.0
            self._spin.invalidate()
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        self.sync_motion()

    def hideEvent(self, event):
        self._timer.stop()
        self._spin.invalidate()
        self._hover = 0.0
        super().hideEvent(event)

    def _tick(self):
        now = self._clock.nsecsElapsed() / 1e6
        weight = 1 - exp(-(now - self._last_tick) / 105)
        self._last_tick = now
        self._hover += (float(self.underMouse()) - self._hover) * weight
        if self._spin.isValid() and self._spin.elapsed() >= self.SPIN_MS:
            self._spin.invalidate()
            self._timer.setInterval(16)
        self.update()

    def paintEvent(self, event):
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

        def pose(x, y, angle=0, sx=1, sy=1):
            p.translate(x, y)
            p.rotate(angle)
            p.scale(sx, sy)
            p.translate(-x, -y)

        def layer(name, x=0, y=0, angle=0, sx=1, sy=1):
            p.save()
            pose(x, y, angle, sx, sy)
            self._svg.render(p, name, self._svg.boundsOnElement(name))
            p.restore()

        layer("aura")
        layer("shadow", 98, 183, sx=0.85 + wave * 0.14 - arc * 0.24)

        # 追尾时光点留在外围，避免遮住耳尖。
        turn = self._spin_angle(progress)
        for i, (x, y) in enumerate(((24, 72), (178, 123), (95, 23))):
            shimmer = 0.34 + 0.18 * sin(phase * 2 + i * 2.1) + arc * 0.18
            p.save()
            pose(100, 100, 16 * arc)
            p.translate(x, y)
            p.scale(shimmer, shimmer)
            p.rotate(phase * 180 / pi)
            p.translate(-144, -60)
            layer("star")
            p.restore()

        # 只在头像内部沿圆周前进，四步一圈。头、耳、尾尖与四肢错开节拍。
        p.save()
        opening = (1 - cos(pi * min(1.0, min(progress, 1 - progress) / 0.145))) / 2
        scale = 1 + self._hover * 0.04 * (1 - opening)
        p.translate(0, (wave * 5 - 1 + sin(phase * 2)) * (1 - opening))
        pose(100, 100, turn, scale, scale)
        tilt = 4 * (wave - 1) - 3 * self._hover + 1.8 * sin(phase * 2)
        tail = 6 * cos(phase + 0.5) + 2.5 * sin(phase * 3) - 2
        stride = 4 * turn * pi / 180
        if opening > 0:
            draw_running_body(p, layer, stride, opening, tail)
        else:
            layer("body")

        # 共用原头像的脸部和耳朵，跑动中向前探头，收步时回到同一套待机姿势。
        p.save()
        p.translate(opening * (12 + 6 * cos(stride)), opening * (-27 + 3 * sin(stride - 0.6)))
        size = 1 - opening * 0.31
        pose(58, 100, tilt * (1 - opening))
        pose(66, 78, opening * (-9 + 5 * sin(stride)), size, size)
        layer("farEar")
        flick = max(0.0, 1 - abs(t - 0.6) * 12)
        ear = -15 * flick * sin(phase * 12 + 0.3)
        layer("ear", 56, 66, ear * (1 - opening) - opening * (13 + 7 * sin(stride - 0.6)))
        layer("face")
        blink = min(1.0, min(abs(t - 0.14), abs(t - 0.74)) * 48)
        layer("eye", 78, 78, sy=max(0.1, blink, opening))
        p.restore()
        if opening == 0:
            layer("tail", 77, 150, tail)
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
