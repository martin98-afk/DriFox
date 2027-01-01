"""在原窗口画输入卡片边框和新对话波纹。按需修改颜色、速度和位置。"""

from PyQt5.QtCore import QPointF, QRectF, Qt
from PyQt5.QtGui import QColor, QPainter, QPen

ACCENT = "#779af7"
RADIUS = 15
FPS = 12


def border(p, ctx):
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QColor("#26ba96" if ctx["busy"] else ACCENT), 2))
    p.drawRoundedRect(QRectF(ctx["rect"]).adjusted(2, 2, -2, -2), RADIUS, RADIUS)


def waves(p, ctx):
    if not ctx["welcome"]:
        return
    p.setRenderHint(QPainter.Antialiasing)
    area = ctx["rect"]
    center = QPointF(area.width() / 2, area.height() * 0.19)
    for i in range(3):
        phase = (ctx["elapsed"] / 3 + i / 3) % 1
        color = QColor(ACCENT)
        color.setAlpha(round(154 * (1 - phase)))
        p.setPen(QPen(color, 2))
        radius = 8 + phase * min(90, area.height() * 0.13)
        p.drawEllipse(center, radius, radius)


def register_ui(registry):
    surfaces = registry["ui.surfaces"]
    surfaces("register", entry_id="edge", target="composer", paint=border)
    surfaces("register", entry_id="rings", target="chat", paint=waves, fps=FPS, when="welcome")
