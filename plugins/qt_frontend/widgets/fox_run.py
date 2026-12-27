"""欢迎头像的连续轮廓。待机与追尾共用原画的贝塞尔控制点。"""

from math import cos, sin

from PyQt5.QtCore import QPointF
from PyQt5.QtGui import QColor, QGradient, QLinearGradient, QPainter, QPainterPath, QTransform


def _gradient(x1, y1, x2, y2, *stops):
    gradient = QLinearGradient(x1, y1, x2, y2)
    gradient.setCoordinateMode(QGradient.ObjectBoundingMode)
    for position, color in stops:
        gradient.setColorAt(position, QColor(color))
    return gradient


_COAT = _gradient(0, 0, 0.8, 1, (0, "#ffad38"), (0.53, "#ff6716"), (1, "#e84510"))
_EAR = _gradient(0.2, 0, 0.7, 1, (0, "#ff8224"), (1, "#eb4109"))
_CREAM = _gradient(0, 0.6, 1, 0.2, (0, "#ffdec0"), (1, "#fffdf3"))
_TIP = _gradient(0.2, 0.8, 1, 0.4, (0, "#fff8e9"), (1, "#ffcd88"))
_TAIL = _gradient(0.1, 0.9, 1, 0.25, (0, "#ff5718"), (0.55, "#ff8f24"), (1, "#ffca55"))


def draw_ears(p: QPainter, far: float, near: float, flick: float):
    """耳根留在头后，耳尖顺风后掠，内耳跟随外缘一起弯曲。"""
    back = QPainterPath(QPointF(59, 60))
    back.quadTo(64 - 17 * far, 41 + 13 * far, 83 - 44 * far, 36 + 2 * far)
    back.quadTo(79 - 14 * far, 47 - 6 * far, 81, 65)
    p.fillPath(back, _EAR)

    p.save()
    p.translate(56, 66)
    p.rotate(flick)
    p.translate(-56, -66)
    ear = QPainterPath(QPointF(41, 76))
    ear.cubicTo(38 - 9 * near, 63 + 4 * near, 42 - 16 * near, 45 + 15 * near, 52 - 29 * near, 33 + 16 * near)
    ear.quadTo(59 - 17 * near, 52 + 6 * near, 71, 60)
    p.fillPath(ear, _COAT)
    inner = QPainterPath(QPointF(46 - 6 * near, 66 + 3 * near))
    inner.quadTo(45 - 10 * near, 57 + 7 * near, 51 - 19 * near, 46 + 11 * near)
    inner.lineTo(57 - 2 * near, 62)
    p.fillPath(inner, QColor("#ffb057"))
    p.restore()


def _rotate(angle: float) -> QTransform:
    return QTransform().translate(100, 100).rotate(angle).translate(-100, -100)


def draw_back(p: QPainter, neck: QPointF, bend: float, lead: float):
    """肩随头走，腰背向外弓起，臀部始终贴住尾根。"""

    shoulder = _rotate(lead)

    def point(x, y):
        weight = min(1.0, max(0.0, (150 - y) / 75))
        base = QPointF(x, y)
        offset = shoulder.map(base + neck) - base
        return base + offset * weight - QPointF(bend * 4 * weight * (1 - weight), 0)

    back = QPainterPath(point(45, 67))
    back.cubicTo(point(25, 91), point(26, 132), point(55, 154))
    back.quadTo(point(72, 167), point(99, 164))
    back.lineTo(point(95, 142))
    back.cubicTo(point(62, 128), point(71, 110), point(80, 95))
    back.lineTo(point(52, 74))
    p.fillPath(back, _COAT)

    chest = QPainterPath(point(58, 148))
    chest.cubicTo(point(45, 130), point(46, 95), point(64, 84))
    chest.lineTo(point(87, 96))
    chest.cubicTo(point(78, 107), point(71, 116), point(81, 127))
    chest.lineTo(point(92, 136))
    chest.lineTo(point(77, 153))
    p.fillPath(chest, _CREAM)

    haunch = QPainterPath(point(61, 150))
    haunch.quadTo(point(66, 129), point(88, 117))
    haunch.quadTo(point(86, 124), point(106, 130))
    haunch.lineTo(point(97, 146))
    p.fillPath(haunch, QColor("#f37117"))


def draw_tail(p: QPainter, stride: float, reach: float, lag: float = 0.0):
    """卷尾的波峰由尾根传向白色尾尖，内外两条曲线同步弯曲。"""
    # 尾根固定，尾腹和白尾尖沿圆弧逐段滞后。内外轮廓和毛色分界共用关节。
    middle = _rotate(-0.48 * lag)
    tip_turn = _rotate(-lag)
    sway = reach * sin(stride - 1.4)
    curl = reach * (1 + 0.35 * cos(stride - 2.8))
    extension = lag * reach * 0.4
    root = QPointF(55, 150)
    inner = middle.map(QPointF(115 - 3 * sway + extension * 0.75, 125 - 8 * reach + 4 * sway))
    tip_base = QPointF(162 - 12 * curl + extension, 94 - 25 * curl)
    outer_base = QPointF(146 + 4 * reach + extension * 0.4, 149 - 6 * reach + 3 * sway)
    end = tip_turn.map(tip_base)
    outer = middle.map(outer_base)

    tip = QPainterPath(inner)
    # 连接点两侧使用同一切线，避免快速甩出和回弹时轮廓打折。
    inside = QPointF(19 - 8 * reach, -8 - 7 * reach)
    outside = middle.map(outer_base + QPointF(14, -16)) - outer
    tip.cubicTo(inner + inside, tip_turn.map(tip_base + QPointF(-9 + 9 * reach, 11 + 18 * reach)), end)
    tip.cubicTo(
        tip_turn.map(QPointF(166 + 6 * curl + extension, 114 - 18 * curl)),
        outer + outside,
        outer,
    )

    tail = QPainterPath(root)
    tail.cubicTo(QPointF(75, 125 + 4 * sway), inner - inside, inner)
    tail.connectPath(tip)
    tail.cubicTo(outer - outside * (0.75 + 0.65 * reach), QPointF(127 + extension, 167), QPointF(106, 169))
    tail.quadTo(QPointF(73, 172), root)
    p.fillPath(tail, _TAIL)

    tip.quadTo(outer + QPointF(-3, -12), inner + QPointF(15, 11 - 7 * reach))
    tip.lineTo(inner + QPointF(20, 5 - 9 * reach))
    tip.quadTo(inner + QPointF(12, 1 - 4 * reach), inner)
    p.fillPath(tip, _TIP)

    glint = QPainterPath(QPointF(57, 149))
    glint.quadTo(QPointF(73, 135 + 3 * sway), inner - inside + QPointF(2, 1))
    glint.quadTo(QPointF(72, 141 + 2 * sway), QPointF(63, 152))
    p.fillPath(glint, QColor(255, 209, 140, 148))
