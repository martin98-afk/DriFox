"""欢迎头像内的奔跑姿态，所有部位共用 200 × 200 的矢量坐标。"""

from math import cos, hypot, sin, sqrt
from typing import Callable

from PyQt5.QtCore import QPointF, Qt
from PyQt5.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen


def _coat(start: str, end: str) -> QLinearGradient:
    gradient = QLinearGradient(23, 75, 66, 122)
    gradient.setColorAt(0, QColor(start))
    gradient.setColorAt(1, QColor(end))
    return gradient


def _foot(p: QPainter, root: QPointF, stride: float, front: bool, far: bool, opening: float):
    """以躯干左侧为背，前进方向朝上，前肘、后膝向相反方向弯曲。"""
    phase = stride + (0.54 if far else -0.54) + (0.25 if front else -0.25)
    lead = 1 if front else -1
    reach = lead * (10 * cos(phase) - 4) + 5 * sin(phase)
    extension = 38 + 14 * cos(phase) + 5 * lead * sin(phase)
    toe = root + QPointF(extension, -reach) * opening
    line = toe - root
    length = max(1.0, hypot(line.x(), line.y()))
    bend = lead * sqrt(max(0, (25 * opening) ** 2 - (length / 2) ** 2)) * 0.85
    elbow = root + line * 0.5 + QPointF(-line.y(), line.x()) * (bend / length)
    ankle = elbow + (toe - elbow) * 0.7
    # 四肢外轮廓沿关节弯曲，并从肩、髋向腕部收窄。
    wide = (7 if front else 9) * opening
    slim = 3.3 * opening
    outline = QPainterPath(root + QPointF(0, -wide))
    outline.quadTo(elbow + QPointF(0, -wide), ankle + QPointF(0, -slim))
    outline.lineTo(ankle + QPointF(0, slim))
    outline.quadTo(elbow + QPointF(0, wide), root + QPointF(0, wide))
    outline.quadTo(root + QPointF(-2 * wide, 0), root + QPointF(0, -wide))
    p.fillPath(outline, QColor("#d95118" if far else "#ff8422"))
    paw = QPainterPath(ankle)
    paw.quadTo(toe, toe + QPointF(2, -3) * opening)
    p.setPen(QPen(QColor("#79301c" if far else "#a43b14"), 6.6 * opening, Qt.SolidLine, Qt.RoundCap))
    p.drawPath(paw)
    p.setPen(Qt.NoPen)


def draw_running_body(p: QPainter, layer: Callable, stride: float, opening: float, tail_tilt: float):
    """从蜷坐姿势伸出前后腿。头、肩、髋和尾尖依次跟随步伐。"""
    stretch = cos(stride)
    shoulder = QPointF(46 - 3 * sin(stride), 84 - 4 * stretch)
    hip = QPointF(47 + 4 * sin(stride), 116 + 4 * stretch)
    _foot(p, shoulder, stride, True, True, opening)
    _foot(p, hip, stride, False, True, opening)
    spine = QPainterPath(QPointF(45 + 30 * opening, 67 - 16 * opening))
    spine.cubicTo(25 - 20 * opening + 13 * opening * stretch, 91 - 36 * opening, 26, 132, 55, 154)
    spine.quadTo(72, 167, 99, 164)
    spine.lineTo(95, 142)
    spine.cubicTo(62 + 3 * opening, 128, 71 - 27 * opening, 110 - 12 * opening, 86 - 7 * opening, 99 - 48 * opening)
    spine.closeSubpath()
    p.fillPath(spine, _coat("#ff9426", "#f35012"))
    bib = QPainterPath(QPointF(58 - 13 * opening, 148 - 43 * opening))
    bib.cubicTo(39, 130 - 46 * opening, 40, 95 - 22 * opening, 64 + 14 * opening, 84 - 32 * opening)
    bib.lineTo(88 - 5 * opening, 96 - 34 * opening)
    bib.cubicTo(78 - 10 * opening, 107 - 34 * opening, 71 - 19 * opening, 116 - 35 * opening, 81 - 27 * opening, 127 - 31 * opening)
    bib.lineTo(92 - 38 * opening, 136 - 39 * opening)
    bib.lineTo(77 - 30 * opening, 153 - 50 * opening)
    p.fillPath(bib, QColor("#fff2db"))

    # 身后的尾巴从髋部扫向前方，脚掌在内圈越过尾根。
    p.save()
    p.translate(opening * (hip.x() - 50), opening * (hip.y() - 114))
    sweep = 8 * sin(stride - 1.15) - 12
    layer("tail", 77 - 19 * opening, 150 - 3 * opening, tail_tilt * (1 - opening) + sweep * opening,
          1 + 0.12 * opening, 1 + 0.12 * opening)
    p.restore()
    _foot(p, hip, stride, False, False, opening)
    _foot(p, shoulder, stride, True, False, opening)
