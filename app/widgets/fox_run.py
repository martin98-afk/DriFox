"""欢迎头像的连续轮廓。待机与追尾共用原画的贝塞尔控制点。"""

from math import cos, sin

from PyQt5.QtCore import QPointF
from PyQt5.QtGui import QColor, QGradient, QLinearGradient, QPainter, QPainterPath


def _gradient(x1, y1, x2, y2, *stops):
    gradient = QLinearGradient(x1, y1, x2, y2)
    gradient.setCoordinateMode(QGradient.ObjectBoundingMode)
    for position, color in stops:
        gradient.setColorAt(position, QColor(color))
    return gradient


_COAT = _gradient(0, 0, 0.8, 1, (0, "#ffad38"), (0.53, "#ff6716"), (1, "#e84510"))
_CREAM = _gradient(0, 0.6, 1, 0.2, (0, "#ffdec0"), (1, "#fffdf3"))
_TIP = _gradient(0.2, 0.8, 1, 0.4, (0, "#fff8e9"), (1, "#ffcd88"))
_TAIL = _gradient(0.1, 0.9, 1, 0.25, (0, "#ff5718"), (0.55, "#ff8f24"), (1, "#ffca55"))


def draw_back(p: QPainter, neck: QPointF, bend: float):
    """肩随头走，腰背向外弓起，臀部始终贴住尾根。"""

    def point(x, y):
        weight = min(1.0, max(0.0, (150 - y) / 75))
        return QPointF(x - bend * 4 * weight * (1 - weight), y) + neck * weight

    back = QPainterPath(point(45, 67))
    back.cubicTo(point(25, 91), point(26, 132), point(55, 154))
    back.quadTo(point(72, 167), point(99, 164))
    back.lineTo(point(95, 142))
    back.cubicTo(point(62, 128), point(71, 110), point(86, 99))
    back.lineTo(point(52, 74))
    p.fillPath(back, _COAT)

    chest = QPainterPath(point(58, 148))
    chest.cubicTo(point(45, 130), point(46, 95), point(64, 84))
    chest.lineTo(point(88, 96))
    chest.cubicTo(point(78, 107), point(71, 116), point(81, 127))
    chest.lineTo(point(92, 136))
    chest.lineTo(point(77, 153))
    p.fillPath(chest, _CREAM)

    haunch = QPainterPath(point(62, 145))
    haunch.quadTo(point(66, 129), point(88, 117))
    haunch.quadTo(point(86, 124), point(106, 130))
    haunch.lineTo(point(97, 146))
    p.fillPath(haunch, QColor("#f37117"))


def draw_tail(p: QPainter, stride: float, reach: float):
    """卷尾的波峰由尾根传向白色尾尖，内外两条曲线同步弯曲。"""
    # 尾根只轻轻起伏，白尾尖延迟半步向鼻尖卷起。
    sway = reach * sin(stride - 1.4)
    curl = reach * (1 + 0.35 * cos(stride - 2.8))
    root = QPointF(55, 150)
    inner = QPointF(115 - 3 * sway, 125 - 8 * reach + 4 * sway)
    end = QPointF(162 - 12 * curl, 94 - 25 * curl)
    outer = QPointF(146 + 4 * reach, 149 - 6 * reach + 3 * sway)

    tip = QPainterPath(inner)
    tip.quadTo(QPointF(148 + 5 * reach, 111 - 12 * curl), end)
    tip.cubicTo(QPointF(166 + 6 * curl, 114 - 18 * curl), outer + QPointF(14, -16), outer)

    tail = QPainterPath(root)
    tail.cubicTo(QPointF(75, 125 + 4 * sway), inner + QPointF(-19, 8), inner)
    tail.connectPath(tip)
    tail.cubicTo(outer + QPointF(-10, 12), QPointF(127, 167), QPointF(106, 169))
    tail.quadTo(QPointF(73, 172), root)
    p.fillPath(tail, _TAIL)

    tip.quadTo(outer + QPointF(-3, -12), inner + QPointF(15, 11))
    tip.lineTo(inner + QPointF(20, 5))
    tip.quadTo(inner + QPointF(12, 1), inner)
    p.fillPath(tip, _TIP)

    glint = QPainterPath(QPointF(57, 149))
    glint.quadTo(QPointF(73, 135 + 3 * sway), inner + QPointF(-16, 8))
    glint.quadTo(QPointF(72, 141 + 2 * sway), QPointF(63, 152))
    p.fillPath(glint, QColor(255, 209, 140, 148))
