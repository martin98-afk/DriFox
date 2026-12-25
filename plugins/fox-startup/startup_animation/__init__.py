"""小狐狸 · 探望。从图标中跃出，侧脸追星，卷尾跃回。"""

from math import cos, pi, sin, tau
from pathlib import Path
from typing import NamedTuple

from PyQt5.QtCore import QPointF, QRectF, Qt
from PyQt5.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QRadialGradient, QTransform

DURATION_MS = 5360
SIZE = (560, 500)
_LOGO = QImage(str(Path(__file__).resolve().parents[1] / "logo.png"))
if _LOGO.isNull():
    raise ValueError("缺少 DriFox 图标")


def _ease(t):
    t = min(1.0, max(0.0, t))
    return t**3 * (10 + t * (6 * t - 15))


def _mix(a, b, t):
    return a + (b - a) * t


def _gradient(x, y, end_x, end_y, *colors):
    brush = QLinearGradient(x, y, end_x, end_y)
    for i, color in enumerate(colors):
        brush.setColorAt(i / (len(colors) - 1), QColor(color))
    return brush


def _oval(p, brush, x, y, rx, ry):
    shape = QPainterPath()
    shape.addEllipse(QPointF(x, y), rx, ry)
    p.fillPath(shape, brush)


def _path(x, y, *curves):
    shape = QPainterPath(QPointF(x, y))
    for segment in curves:
        if len(segment) == 6:
            shape.cubicTo(*segment)
        elif len(segment) == 4:
            shape.quadTo(*segment)
        else:
            shape.lineTo(*segment)
    return shape


def _wash(p, x, y, w, h, color):
    p.save()
    p.translate(x, y)
    p.scale(w, h)
    fade = QRadialGradient(0, 0, 1)
    fade.setColorAt(0, QColor(color))
    fade.setColorAt(1, Qt.transparent)
    _oval(p, fade, 0, 0, 1, 1)
    p.restore()


_STAR = _path(
    0,
    -1,
    (0.2, -0.27, 0.27, -0.2, 1, 0),
    (0.27, 0.2, 0.2, 0.27, 0, 1),
    (-0.2, 0.27, -0.27, 0.2, -1, 0),
    (-0.27, -0.2, -0.2, -0.27, 0, -1),
)


def _star(p, x, y, size, angle=0, brush=QColor("#ffb13a")):
    p.save()
    p.translate(x, y)
    p.rotate(angle)
    p.scale(size, size)
    p.fillPath(_STAR, brush)
    p.restore()


def _profile(p, head, flick, blink, gaze, release, wave):
    # 直接使用 286 × 275 原标的坐标。肩颈与吻部共用关节点，抬头时白色颈毛也被牵动。
    def face(x, y):
        return head.map(QPointF(x, y))

    p.save()
    p.setTransform(head, True)
    p.translate(80, 48)
    p.rotate(0.55 * flick)
    p.translate(-80, -48)
    p.fillPath(
        _path(49, 44, (59, 22, 78, 6, 97, 0), (102, -2, 101, 4, 100, 10), (98, 20, 98, 36, 99, 51), (75, 65)),
        _gradient(84, 4, 76, 45, "#ff7b1f", "#ff6919", "#ed4f13"),
    )
    p.restore()

    mid = QPointF(170 + 14 * release, 167 + 12 * release + wave * 0.32)
    coat = QPainterPath(QPointF(33, 233))
    coat.cubicTo(QPointF(-5, 193), QPointF(-13, 123), face(25, 76))
    coat.cubicTo(face(33, 45), face(66, 26), face(98, 44))
    coat.cubicTo(face(132, 61), face(122, 88), face(156, 106))
    coat.quadTo(face(164, 110), face(157, 115))
    coat.cubicTo(face(140, 132), face(119, 123), face(100, 139))
    coat.cubicTo(face(102, 160), mid + QPointF(-48, 13), mid)
    coat.cubicTo(143, 216, 65, 257, 33, 233)
    p.fillPath(coat, _gradient(0, 66, 119, 226, "#ff7b22", "#ff7018", "#ff6719"))

    p.save()
    p.setClipPath(coat)
    bib = QPainterPath(face(157, 115))
    bib.cubicTo(face(129, 116), face(116, 96), face(83, 98))
    bib.cubicTo(face(38, 101), QPointF(17, 140), QPointF(23, 176))
    bib.quadTo(28, 212, 59, 229)
    bib.lineTo(76, 217)
    bib.cubicTo(QPointF(63, 187), face(72, 156), face(100, 139))
    bib.cubicTo(face(122, 124), face(149, 136), face(157, 115))
    p.fillPath(bib, _gradient(50, 93, 105, 217, "#ffffff", "#fff", "#fffaf3"))
    p.restore()

    p.save()
    p.setTransform(head, True)
    # 耳根留在额头上，只让耳尖跟随姿态摆动。
    tip_x = 51 + flick
    ear = _path(
        25,
        76,
        (22, 57, tip_x - 22, 30, tip_x - 4, 7),
        (tip_x, 2, tip_x + 2, 4, tip_x + 4, 9),
        (tip_x + 10, 28, 67, 45, 77, 55),
        (36, 82),
    )
    p.fillPath(ear, _gradient(45, 5, 50, 73, "#ff7420", "#ff7b22", "#ff7b22"))
    p.fillPath(_path(tip_x, 5, (tip_x + 5, 5, 63, 32, 74, 52), (62, 37, tip_x + 5, 17, tip_x, 5)), QColor("#7bbb4212"))
    # 眼角固定在原标的位置，眨眼只合拢上下眼睑。
    p.translate(105, 87)
    p.rotate(17)
    eye = _path(-12, -1, (-6, -7 + 3 * blink, 5, -8 + 4 * blink, 12, 0), (5, 7 - 8 * blink, -5, 7 - 8 * blink, -12, -1))
    p.fillPath(eye, QColor("#393535"))
    p.setClipPath(eye)
    p.setOpacity(1 - blink)
    _oval(p, QColor("#fffdf8"), 3 - 1.6 * gaze, -1 - 0.8 * gaze, 1.58, 1.55)
    p.restore()

    _tail(p, mid, release, wave)


def _tail(p, mid, release, wave):
    # 卷尾在腰后展开。白色尾尖和橙色尾腹共用轮廓，分色线沿原标上缘运动。
    tip = QPointF(255 + 44 * release, 108 - 27 * release + wave)
    rim = QPointF(241 + 21 * release, 218 + wave * 0.16)
    root = QPointF(33, 233)
    cap = QPainterPath(mid)
    cap.cubicTo(mid + QPointF(39, -10), tip + QPointF(-15, 25), tip)
    cap.cubicTo(tip + QPointF(13, 57), rim + QPointF(18, -27), rim)
    tail = QPainterPath(root)
    tail.cubicTo(QPointF(68, 236), mid - QPointF(71, -18), mid)
    tail.connectPath(cap)
    tail.cubicTo(rim + QPointF(-44, 66), QPointF(93, 298), root)
    p.fillPath(tail, _gradient(58, 249, 230, 182, "#ff721d", "#ff7d27", "#ffca91"))
    cap.lineTo(rim + QPointF(-20, 13))
    cap.lineTo(rim + QPointF(-15, -25))
    cap.quadTo(mid + QPointF(35, 29), mid + QPointF(21, 26))
    cap.lineTo(mid + QPointF(36, 11))
    cap.quadTo(mid + QPointF(12, 7), mid)
    p.fillPath(cap, _gradient(197, 165, 251, 220, "#fff", "#fffbf6"))
    edge = QPainterPath(root)
    edge.cubicTo(QPointF(68, 236), mid - QPointF(71, -18), mid)
    edge.cubicTo(mid - QPointF(71, -15), QPointF(68, 233), root - QPointF(2, 2))
    p.fillPath(edge, QColor("#fffaf1"))


def _between(t, start, end):
    return _ease((t - start) / (end - start))


def _pulse(t, start, peak, end):
    return _between(t, start, peak) - _between(t, peak, end)


def _depth(t):
    return _between(t, 0.49, 1.81) - _between(t, 3.22, 4.72)


class _Pose(NamedTuple):
    pitch: float  # 头部俯仰角，单位为度。
    gaze: float
    blink: float
    flick: float
    wave: float
    release: float
    free: float


def _pose(t):
    free = _between(t, 0.34, 0.75) - _between(t, 4.68, 5.08)
    settle = _between(t, 1.49, 1.87) - _between(t, 3.18, 3.79)
    gaze = _pulse(t, 1.78, 2.26, 2.68) - _pulse(t, 2.56, 2.96, 3.36)
    blink = _pulse(t, 1.54, 1.62, 1.71) + _pulse(t, 2.44, 2.53, 2.64) + _pulse(t, 3.27, 3.36, 3.46)
    phase, bound, _ = _homeward_bound(t)
    stride = _mix(tau * (t - 0.82) / 0.38, tau * (7.5 + phase), _between(t, 3.29, 3.62))
    moving = (1 - settle) * free
    pitch = -23 * _pulse(t, 1.86, 2.32, 2.76) + 10 * _pulse(t, 2.60, 3.04, 3.43)
    pitch += moving * (4 * sin(stride) - 9 - 12 * bound)
    flick = 12 * _pulse(t, 2.14, 2.28, 2.5) - 13 * _pulse(t, 2.92, 3.05, 3.28) - 14 * moving
    wave = 6 * sin(stride - 1) * moving + 11 * sin(5 * t) * settle
    release = moving * (0.54 + 0.29 * cos(stride) + 0.24 * bound)
    return _Pose(pitch, gaze, blink, flick, wave, release, free)


def _fox(p, pitch, gaze, blink, flick, wave, release, free):
    p.save()
    p.translate(7 * free, -20 * free)
    p.scale(0.5, 0.5)
    p.translate(-143, -137.5)
    head = QTransform()
    head.translate(67 + 8 * free + 14 * release - 6 * gaze, 91 - 5 * free - 8 * release)
    head.rotate(pitch)
    head.scale(1 + 0.07 * free - 0.095 * gaze, 1 + 0.07 * free)
    head.translate(-67, -91)
    _profile(p, head, flick, blink, gaze, release, wave)
    p.restore()


def _homeward_bound(t):
    """回程的节奏、伸展幅度和离地高度共用同一组起落时刻。"""
    if t < 3.94:
        index, start, end, height = 0, 3.49, 3.94, 28
    elif t < 4.39:
        index, start, end, height = 1, 3.94, 4.39, 19
    else:
        index, start, end, height = 2, 4.39, 5.07, 66
    phase = (t - start) / (end - start)
    # 平滑抛物线两端，留出蓄力与缓冲的时间。
    u = min(1.0, max(0.0, phase))
    h = 4 * u * (1 - u)
    stretch = h * h * (1.8 - 0.8 * h)
    return index + phase, stretch, height * stretch


def _position(t):
    depth = _depth(t)
    x = 46 * _pulse(t, 0.34, 0.84, 1.78) - 36 * depth - 107 * _between(t, 3.37, 4.24)
    # 最后一跃先伸展躯干，重心随后跟上，收身时鼻尖不会向后滑。
    x += 40 * _between(t, 4.26, 4.82) + 67 * _between(t, 4.55, 5.08)
    # 弹跳与前进分开取样，落地后短暂屈身，向远处腾跃时持续缩小。
    bounds = _pulse(t, 0.76, 0.94, 1.13) + _pulse(t, 1.13, 1.34, 1.55)
    _, _, retreat = _homeward_bound(t)
    height = 64 * _pulse(t, 0.35, 0.54, 0.76) + 22 * bounds + retreat
    squash = 0.085 * _pulse(t, 0.16, 0.32, 0.48) + 0.085 * _pulse(t, 0.65, 0.75, 0.86)
    squash += 0.09 * _pulse(t, 1.46, 1.62, 1.88) + 0.09 * _pulse(t, 3.23, 3.39, 3.62)
    squash += (
        0.05 * _pulse(t, 3.81, 3.94, 4.06) + 0.09 * _pulse(t, 4.24, 4.39, 4.55) + 0.048 * _pulse(t, 4.93, 5.07, 5.24)
    )
    scale = 0.9 + 1.49 * depth + 0.10 * _pulse(t, 1.91, 2.59, 3.45)
    floor = 9 + 166 * depth
    return x, floor, scale, height, squash


def _light(p, t, depth):
    # 远处的星光在靠近镜头时散焦，前景始终保持锐利。
    for i, (x, y) in enumerate(((-94, -72), (91, -15), (-85, 26))):
        p.save()
        p.setOpacity(p.opacity() * (1 - 0.63 * depth))
        p.translate(x * (1 + depth * 1.1), y * (1 + depth) + 6 * sin(t * 4 + i))
        radius = 4 + 2 * sin(t * 6 + i)
        _wash(p, 0, 0, radius * 4, radius * 4, "#53ffad40")
        # 焦点前移，远景高光扩散成虚焦光斑。
        _oval(p, QColor(255, 185, 69, round(depth * 38)), 0, 0, radius * (1 + depth), radius * (1 + depth))
        p.setOpacity(p.opacity() * (1 - 0.88 * depth))
        _star(p, 0, 0, radius, 18 * sin(t * 2 + i))
        p.restore()


def _bubble(p, free, depth):
    p.save()
    p.translate(39 + 70 * free, -35 - 37 * free)
    p.rotate(8 + 9 * free)
    p.scale(1 - 0.56 * free, 1 - 0.56 * free)
    if free > 0:
        _wash(p, 0, 0, 60, 60, QColor(255, 176, 77, round(46 * free)))
    p.setOpacity(p.opacity() * (1 - depth))
    box = QPainterPath()
    box.addRoundedRect(QRectF(-30, -28, 60, 56), 13, 13)
    p.fillPath(box, _gradient(0, -25, 0, 26, "#fff", "#fff4e8"))
    _star(p, 6, 0, 8, 0, QColor("#ff963e"))
    _star(p, -9, 10, 5, 0, QColor("#ffaa50"))
    p.restore()


def _handoff(p, blend):
    # 同一空间内合成预乘透明度。直接叠两层半透明图会让狐狸在交接时暗一下。
    if blend <= 0:
        p.drawImage(QRectF(-71.5, -68.75, 143, 137.5), _LOGO)
        return
    frame = QImage(352, 352, QImage.Format_ARGB32_Premultiplied)
    frame.fill(Qt.transparent)
    q = QPainter(frame)
    q.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
    q.translate(176, 176)
    q.scale(2, 2)
    q.setPen(Qt.NoPen)
    _bubble(q, 0, 0)
    _fox(q, *_pose(0))
    q.setCompositionMode(QPainter.CompositionMode_DestinationIn)
    q.fillRect(QRectF(-88, -88, 176, 176), QColor(0, 0, 0, round(255 * blend)))
    logo = _LOGO.convertToFormat(QImage.Format_ARGB32_Premultiplied)
    fade = QPainter(logo)
    fade.setCompositionMode(QPainter.CompositionMode_DestinationIn)
    fade.fillRect(logo.rect(), QColor(0, 0, 0, 255 - round(255 * blend)))
    fade.end()
    q.setCompositionMode(QPainter.CompositionMode_Plus)
    q.drawImage(QRectF(-71.5, -68.75, 143, 137.5), logo)
    q.end()
    p.drawImage(QRectF(-88, -88, 176, 176), frame)


def paint(p: QPainter, elapsed_ms: float):
    t = elapsed_ms / 1000
    p.translate(SIZE[0] / 2, SIZE[1] / 2)
    p.setPen(Qt.NoPen)
    x, floor, scale, height, squash = _position(t)
    depth = _depth(t)
    pose = _pose(t)
    free = pose.free
    blend = _between(t, 0.16, 0.34) - _between(t, 5.08, 5.27)
    _wash(p, x, floor + 16 * (1 - depth), scale * (86 - 0.5 * height), scale * 10, "#462b1710")
    _wash(p, x, floor + 17 * (1 - depth), scale * (46 - 0.3 * height), scale * 5, "#482e160c")
    if free > 0:
        p.save()
        p.setOpacity(free)
        _light(p, t, depth)
        p.restore()
    # 用图标的双星引导视线，眼神、俯仰和耳尖依次响应。
    focus = _between(t, 1.23, 1.81) - _between(t, 3.06, 3.61)
    if focus > 0:
        glance = _pulse(t, 1.62, 2.16, 2.58) - _pulse(t, 2.52, 2.89, 3.43)
        px = x + 121 + 18 * glance + 14 * sin(5 * t)
        py = -84 - 74 * glance
        p.save()
        p.setOpacity(focus)
        _wash(p, px, py, 26, 26, "#42ffb343")
        _star(p, px, py, 10 + 3 * sin(7 * t), 19 * sin(4 * t), QColor("#ffac47"))
        _star(p, px + 17, py - 16, 4, 0, QColor("#ffe3a2"))
        p.restore()
    p.translate(x, floor - height)
    p.scale(scale * (1 + 0.65 * squash), scale * (1 - squash))
    p.translate(0, -47)
    if blend < 1:
        _handoff(p, blend)
        return

    # 从狐狸的局部坐标平滑过渡到远处固定的气泡，回跳时气泡归位。
    p.save()
    p.translate(-x * free / scale, (height + 47 * (scale - 0.9) - 166 * depth) * free / scale)
    p.scale(0.9 / scale, 0.9 / scale)
    _bubble(p, free, depth)
    p.restore()
    # 狐狸随起跳抬头，远景气泡保持朝向。
    p.rotate(12 * _pulse(t, 3.32, 3.69, 4.09) - 8 * _pulse(t, 4.39, 4.61, 4.95))
    _fox(p, *pose)
