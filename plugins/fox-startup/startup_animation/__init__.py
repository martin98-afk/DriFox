"""小狐狸 · 探望。从图标中跃出，跑近张望，转身跑远。"""

from math import cos, pi, sin, tau
from pathlib import Path

from PyQt5.QtCore import QPointF, QRectF, Qt
from PyQt5.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QRadialGradient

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


def _open(path, folded, amount):
    # 两个姿态使用相同的曲线节点，直接插值控制点，避免头像切换时出现重影。
    if amount < 1:
        for i in range(path.elementCount()):
            a, b = folded.elementAt(i), path.elementAt(i)
            path.setElementPositionAt(i, _mix(a.x, b.x, amount), _mix(a.y, b.y, amount))
    return path


def _wash(p, x, y, w, h, color):
    p.save()
    p.translate(x, y)
    p.scale(w, h)
    fade = QRadialGradient(0, 0, 1)
    fade.setColorAt(0, QColor(color))
    fade.setColorAt(1, Qt.transparent)
    _oval(p, fade, 0, 0, 1, 1)
    p.restore()


_CREAM = _gradient(0, 7, 0, 41, "#fffefa", "#fff4df", "#ffd39b")
_GINGER = _gradient(0, -38, 0, 29, "#ffb433", "#ff8020", "#f25113")
_EAR = _gradient(0, -48, 0, -7, "#ff7e18", "#ff9d27", "#f34a0e")
_EYE = _gradient(0, -7, 0, 7, "#301a20", "#542517", "#aa501c")
_FLAME = _gradient(0, -33, 0, 29, "#ffb22f", "#ff7a19", "#e94b10")
_INK = QColor("#412023")
_WHITE = QColor("#fff")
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


def _ear(p, sign, side, front, flick, open_up):
    # 两耳在正面展开，侧面有近大远小的透视差。
    p.save()
    p.translate(sign * _mix(13, 23 - 5 * side, open_up), _mix(-9, -13, open_up))
    p.scale(sign, 1)
    p.rotate(open_up * (10 - 26 * sign * side + sign * flick))
    p.scale(1 - 0.18 * side * sign * open_up, 1 - 0.1 * side * sign * open_up)
    ear = _path(-19, -8, (-15, -24, 5, -45, 10, -43), (15, -42, 21, -12, 13, 9), (0, 14))
    if open_up < 1:
        if sign < 0:
            rest = _path(-14, -4, (-11, -15, -6, -34, -5, -34), (0, -29, 14, -16, 12, 6), (1, 8))
        else:
            rest = _path(-18, -16, (-16, -23, -5, -34, 0, -35), (0, -31, -2, -18, -1, -11), (-4, -7))
        _open(ear, rest, open_up)
    p.fillPath(ear, _EAR)
    p.setClipPath(ear)
    inside = _path(-12, -9, (-9, -17, 2, -33, 8, -35), (10, -29, 12, -15, 9, -7), (3, -12), (4, -4))
    p.setOpacity(p.opacity() * open_up * front * (1 - (0.91 * side if sign > 0 else 0)))
    p.fillPath(inside, _gradient(0, -36, 0, -3, "#a3331d", "#fb7241", "#ffd27c"))
    tuft = _path(-11, -9, (-6, -18, -2, -21), (-2, -15), (6, -21, 8, -20), (5, -11), (10, -13), (7, -4))
    p.fillPath(tuft, QColor("#ffe2a9"))
    p.restore()


def _eye(p, size, blink, gaze, direction):
    p.save()
    p.scale(size, size)
    # 笑眼在眨眼最低点仍有连续的上眼线。
    lid = _ease((blink - 0.54) / 0.42)
    if lid:
        p.save()
        p.setOpacity(p.opacity() * lid)
        p.fillPath(_path(-6, 1, (-2, -3, 3, -3, 6, 1), (3, -1, -3, -1, -6, 1)), _INK)
        p.restore()
    p.setOpacity(p.opacity() * (1 - lid))
    p.scale(1, 1 - 0.9 * blink)
    _oval(p, _EYE, 0, 0, 6.35, 8.35)
    _oval(p, QColor("#2b191c"), gaze, -1, 5.25, 6.74)
    _oval(p, _WHITE, direction * 1.45 + gaze, -3.95, 2.38, 2.38)
    _oval(p, QColor("#ffdd9b"), -direction * 2.3 + gaze, 4.35, 1.23, 1.16)
    p.restore()


def _head(p, yaw, blink, attention, flick, free):
    # 从两只耳朵中间转向。偏头时鼻尖先动，眼睛与耳根保持头部体积。
    p.save()
    direction = 1 if cos(yaw) >= 0 else -1
    side = abs(cos(yaw))
    p.scale(direction, 1)
    rear = _ease(-sin(yaw) / 0.82)
    front = 1 - rear
    flick *= direction
    _ear(p, 1, side, front, flick, free)
    _ear(p, -1, side, front, flick, free)
    snout = side**3 * front
    nx, ny = 45 * side, 12 - 2 * side
    skull = _path(
        -39,
        1,
        (-37, -22, -20, -34, 0, -34),
        (20 + 3 * snout, -34, 37 - 5 * snout, -22 + snout, 39 - snout, 1 + 4 * snout),
        (40, 3 + 3 * snout, 42 + 3 * snout, 6, 46 + snout, 8 + 2 * snout),
        (44 + 2 * snout, 16, 39, 20, 31, 23),
        (36, 23),
        (24, 31, 11, 33, 0, 33),
        (-11, 33, -24, 31, -36, 23),
        (-31, 23),
        (-39, 20, -44, 16, -46, 8),
        (-42, 6, -40, 3, -39, 1),
    )
    if free < 1:
        rest = _path(
            -25,
            -6,
            (-18, -22, -11, -25, 0, -25),
            (14, -25, 21, -10, 28, 1),
            (32, 6, 36, 9, 42, 12),
            (38, 17, 31, 18, 24, 20),
            (22, 20),
            (18, 21, 10, 23, 4, 28),
            (-9, 36, -16, 40, -23, 41),
            (-24, 41),
            (-30, 34, -35, 23, -34, 15),
            (-32, 5, -29, -1, -25, -6),
        )
        _open(skull, rest, free)
    p.fillPath(skull, _GINGER)
    if free < 1:
        p.save()
        p.setOpacity(1 - free)
        p.fillPath(skull, QColor("#ff781e"))
        p.restore()
    p.save()
    p.setClipPath(skull)
    _wash(p, 0, -23, 34, 17, "#4dffdc69")
    p.save()
    p.translate(100 * rear, 0)
    p.rotate(-23 * rear)
    chin = _path(
        -47,
        6,
        (-26 + 14 * side, -4, -16 + 31 * side, 7, nx, ny),
        (nx + (16 * (1 - side)), 7, 26 + 17 * side, -4, 47 + 14 * side, 6),
        (54, 43),
        (-15, 54),
        (-57 + 28 * rear, 32 - 18 * rear, -47, 6),
    )
    if free < 1:
        rest = _path(
            -26, 38, (-16, -20, 22, 17, 42, 12), (44, 12, 46, 12, 48, 13), (36, 48), (-20, 48), (-24, 43, -26, 38)
        )
        _open(chin, rest, free)
    p.fillPath(chin, _CREAM)
    p.restore()
    visibility = 1 - _ease((rear - 0.37) / 0.35)
    p.setOpacity(free * visibility)
    # 软腮红、暖色眉斑与眼睛共用脸部朝向。
    for sign in (-1, 1):
        far = sign > 0
        eye_x = (17 + 23 * side if far else -17 + 29 * side) + 36 * rear
        scale = 1 - _ease((side - 0.48) / 0.43) if far else 1
        if scale < 0.01:
            continue
        _wash(p, eye_x + sign * 6, 7, 10, 5, "#84ff8050")
        p.save()
        p.translate(eye_x - 3 * sign, -14 - 2 * side)
        p.rotate(16 * sign)
        _oval(p, QColor("#73ffedaf"), 0, 0, 4.5 * scale, 1.9)
        p.restore()
        p.save()
        p.setOpacity(visibility)
        p.translate(_mix(15, eye_x, free), _mix(-1.5, -1.7 - 2 * side, free))
        p.rotate(21 * (1 - free))
        _eye(p, scale * (1 - 0.22 * side), blink * free + 0.48 * (1 - free), attention * min(side * 4, 1), direction)
        p.restore()
    p.restore()
    p.save()
    p.setOpacity(p.opacity() * _ease(free) * (1 - _ease(rear / 0.55)))
    p.translate(_mix(41, nx + 4 * rear, free), _mix(12, ny, free))
    p.rotate(-10 * side)
    smile = _path(-7, 4, (-6, 8, -2, 9, 0, 6), (2, 9, 6, 8, 7, 4), (5, 7, 2, 7, 0, 4), (-2, 7, -5, 7, -7, 4))
    p.save()
    p.scale(1 - 0.5 * side, 1 - 0.8 * side)
    p.translate(-4 * side, 0)
    p.fillPath(smile, _INK)
    p.restore()
    p.fillPath(_path(-4, -1, (-4, -4, 4, -4, 4, -1), (4, 1, 1, 3, 0, 3), (-1, 3, -4, 1, -4, -1)), _INK)
    _oval(p, QColor("#e79b74"), -0.8 * direction, -1.72, 1.3, 0.54)
    p.restore()
    p.restore()


def _tail(p, width, rise, wave, open_up):
    # 同一条闭合轮廓由图标的包裹姿态展开，保留原画白色尾尖的折角。
    x, y = width, -rise + wave
    a = 0.61 * x - 7 * open_up
    b = 0.55 * y - 12 * open_up
    c = 0.84 * x + 5 * open_up
    d = -1 + open_up * (0.13 * y + 3)
    y = min(y, b - 15 * open_up)
    cap = _path(a, b, (a + 18, b - 6, x - 6, y + 19, x, y), (x + 5, y + 21, c + 10, d - 10, c, d))
    tail = _path(-5, 0, (16, 6 - open_up * 11, a - 21, b + 6, a, b))
    tail.connectPath(cap)
    tail.cubicTo(c - 16, 23, 20, 36, -5, 0)
    p.fillPath(tail, _gradient(13, 17, x, y, "#ed4910", "#ff8c17", "#ffd14f"))
    cap.lineTo(c + 1, d - 15)
    cap.quadTo(c - 6, d - 12, a + 9, b + 15)
    cap.lineTo(a + 17, b + 6)
    cap.quadTo(a + 9, b + 5, a, b)
    p.fillPath(cap, _gradient(0, y, 0, d + 6, "#fff", "#fff4df", "#ffdda7"))


def _paw(p, x, y, reach, lift, near):
    p.save()
    p.translate(x, y)
    p.rotate(-reach * 55)
    p.scale(1, 1 - lift * 0.44)
    foot = _path(
        -10, 0, (-10, 11, -7, 16, -9, 24), (-12, 33, 12, 35, 10, 25), (8, 17, 11, 10, 10, 0), (9, -14, -9, -14, -10, 0)
    )
    p.fillPath(foot, _gradient(0, 0, 0, 30, "#ff8b21", "#ff6919", "#c83c13") if near else QColor("#cd4615"))
    p.setClipPath(foot)
    p.fillPath(
        _path(-12, 20, (-6, 21, 0, 18, 11, 22), (12, 34), (-12, 34)), _gradient(0, 18, 0, 32, "#934126", "#552124")
    )
    for toe in (-3, 3):
        p.fillPath(_path(toe - 0.8, 32, (toe - 0.6, 26, toe + 0.2, 25), (toe + 0.5, 31)), QColor("#6b451e1f"))
    p.restore()


def _fox(p, yaw, step, sit, tilt, blink, flick, wag, head_lead, free):
    # 张望时固定前爪，肩部只跟随一小部分头部的动作。
    side = cos(yaw) * (1 - 0.85 * sit)
    depth = sin(yaw) * (1 - sit) + sit
    back = _ease(-depth / 0.85)
    run = (1 - sit) * free
    stride = run * cos(step)
    width = 32 + 4 * stride
    hip_x = _mix(-46, -width * side * run, free)
    hip_y = _mix(46, 8 - depth * 7 + sit * 14 + run * 3 * sin(step - 0.6), free)
    neck_x = _mix(-34, side * width * run + cos(yaw) * 9 * sit, free)
    neck_y = _mix(-24, -17 + depth * 4 - 15 * sit - run * 3 * sin(step) + sit * 1.4 * sin(step * 0.21), free)

    def tail():
        p.save()
        p.translate(hip_x, hip_y)
        p.rotate(wag + 34 * free * max(side, 0) * run)
        _tail(
            p,
            _mix(103, 48 + 34 * max(0, -side) * run + 27 * sit, free),
            _mix(56, 55 + 21 * sit - 15 * abs(side) * run, free),
            7 * run * sin(step - 1.2),
            free,
        )
        p.restore()

    def legs(layer):
        # 远近两排腿在转身时互换遮挡，朝镜头奔跑时交替抬爪。
        for sign, end in ((1, -1), (-1, -1), (1, 1), (-1, 1)):
            # 腿从身体后方转到前面时连续调整覆盖率，避免侧身瞬间交换两整层。
            z = end * depth * 0.85 + sign * side * 0.52
            weight = _ease((z + 0.38) / 0.76)
            if (layer > 0 and weight == 0) or (layer < 0 and weight == 1):
                continue
            gait = step + end * 1.35 + sign * 1.3
            reach = (side * end * cos(gait) + 0.19 * depth * sign * sin(gait)) * run
            lift = (0.5 + 0.5 * sin(gait)) * run
            x = end * width * side * run + sign * (depth * 15 * run + sit * (17 - 5 * end))
            y = _mix(20, 15 + depth * end * 6 + sign * side * 4 - 2 * sit - 6 * lift, free)
            p.save()
            p.setOpacity(_ease(2 * weight) if layer > 0 else 1 - _ease(2 * weight - 1))
            p.translate(x, y)
            p.scale(free, free * (1 - 0.04 * sit))
            _paw(p, 0, 0, reach + sign * 0.075 * sit, lift, layer > 0)
            p.restore()

    # 狐狸转身后，尾根从后腿外侧移到画面前方。
    cover = max(_ease((-depth + 0.18) / 0.96), 1 - _ease((free - 0.16) / 0.6))
    if yaw > 1.5 * pi:
        cover = 1.0
    if cover < 1:
        p.save()
        p.setOpacity(p.opacity() * (1 - _ease(2 * cover - 1)))
        tail()
        p.restore()
    legs(-1)
    p.save()
    p.translate(-37 * (1 - free), 6 + sit * 8)
    width_body = _mix(34, 33 + 23 * abs(side) * run + 3 * stride, free)
    height_body = _mix(43, 29 - 3 * stride - 4 * sit, free)
    spine = _path(
        -width_body,
        0,
        (-width_body, -height_body, -0.5 * width_body, -height_body, 0, -height_body),
        (width_body * 0.5, -height_body, width_body, -height_body, width_body, 0),
        (width_body, height_body * 0.62, width_body * 0.6, height_body, 0, height_body),
        (-0.6 * width_body, height_body, -width_body, height_body * 0.62, -width_body, 0),
    )
    if free < 1:
        rest = _path(
            -34,
            4,
            (-35, -12, -29, -28, -18, -37),
            (-4, -43, 12, -32, 16, -11),
            (13, 0, 26, 13, 49, 10),
            (9, 40, -20, 67, -34, 4),
        )
        _open(spine, rest, free)
    p.fillPath(spine, _FLAME)
    p.setOpacity(p.opacity() * (1 - back))
    p.translate(18 * side * run, 0)
    bib = _path(-22, -7, (-24, 10, -16, 24, -6, 26), (-8, 21), (0, 29), (19, 24, 25, 9, 22, -7))
    if free < 1:
        rest = _path(-25, 0, (-26, 18, -17, 32, -7, 38), (-5, 38), (3, 33), (-7, 1, 10, -4, 19, -12))
        _open(bib, rest, free)
    p.fillPath(bib, _CREAM)
    p.restore()
    legs(1)
    p.save()
    p.translate(neck_x, neck_y)
    p.rotate(tilt + side * run * (-4 + 4 * sin(step + 0.4)))
    head_size = 1 + 0.22 * sit
    p.scale(head_size, head_size)
    _wash(p, 0, 28, 40, 17, QColor(170, 48, 11, round(112 * free)))
    _head(p, yaw + head_lead, blink, sit, flick, free)
    p.restore()
    if back > 0:
        _oval(p, _FLAME, hip_x, hip_y, 33 * back, 26 * back)
    if cover > 0:
        p.save()
        p.setOpacity(p.opacity() * _ease(cover * 2))
        tail()
        p.restore()


def _between(t, start, end):
    return _ease((t - start) / (end - start))


def _pulse(t, start, peak, end):
    return _between(t, start, peak) - _between(t, peak, end)


def _turn(t):
    # 中段匀速，两端用正弦曲线加减速，避免侧身时短时间内拉开整个身形。
    u = min(1.0, max(0.0, (t - 3.24) / 0.99))
    edge = min(u, 1 - u)
    ramp = 0.21
    if edge < ramp:
        arc = edge / 2 - ramp * sin(pi * edge / ramp) / (2 * pi)
    else:
        arc = edge - ramp / 2
    distance = arc / (1 - ramp)
    return distance if u < 0.5 else 1 - distance


def _depth(t):
    return _between(t, 0.49, 1.81) - _between(t, 3.45, 4.80)


def _pose(t):
    free = _between(t, 0.34, 0.75) - _between(t, 4.77, 5.08)
    sit = _between(t, 1.49, 1.87) - _between(t, 3.18, 3.79)
    glance = _pulse(t, 1.87, 2.25, 2.65) - _pulse(t, 2.58, 2.94, 3.34)
    tilt = -13 * _pulse(t, 1.95, 2.35, 2.76) + 10 * _pulse(t, 2.65, 3.06, 3.49)
    turn = _turn(t)
    # 头部略早于肩膀转向，尾尖在重心移开后再追上。
    yaw = pi / 2 * (_between(t, 0.41, 0.84) + 2 * turn + _between(t, 4.56, 4.96))
    yaw += 0.41 * glance + 0.09 * _pulse(t, 0.70, 1.23, 1.64)
    lead = 0.14 * _pulse(t, 3.24, 3.64, 4.05) + 0.085 * _pulse(t, 4.55, 4.73, 4.94)
    blink = _pulse(t, 1.54, 1.62, 1.71) + _pulse(t, 2.48, 2.57, 2.67) + _pulse(t, 3.23, 3.32, 3.41)
    step = tau * (t - 0.82) / 0.35
    flick = 3 * sin(step - 0.5) * (1 - sit) + 10 * _pulse(t, 2.19, 2.31, 2.47) - 8 * _pulse(t, 2.95, 3.07, 3.19)
    wag = (6 * sin(step / 2) * (1 - sit) + (5 * sin(7 * t) + 1) * sit) * free
    return yaw, step, sit, tilt, blink, flick, wag, lead, free


def _position(t):
    depth = _depth(t)
    x = 56 * _pulse(t, 0.34, 0.84, 1.78) - 14 * depth - 62 * _pulse(t, 3.38, 4.19, 5.08)
    # 弹跳与前进分开取样，落地后短暂屈身，向远处奔跑时持续缩小。
    bounds = _pulse(t, 0.76, 0.94, 1.13) + _pulse(t, 1.13, 1.34, 1.55)
    retreat = _pulse(t, 3.54, 3.84, 4.04) + _pulse(t, 4.04, 4.24, 4.46)
    leap = 64 * _pulse(t, 0.35, 0.54, 0.76) + 59 * _pulse(t, 4.46, 4.75, 5.07)
    height = leap + 22 * bounds + 25 * retreat
    squash = 0.085 * _pulse(t, 0.16, 0.32, 0.48) + 0.085 * _pulse(t, 0.65, 0.75, 0.86)
    squash += 0.09 * _pulse(t, 1.46, 1.62, 1.88) + 0.09 * _pulse(t, 3.23, 3.39, 3.62)
    squash += 0.07 * _pulse(t, 4.31, 4.46, 4.65) + 0.048 * _pulse(t, 4.93, 5.07, 5.24)
    scale = 0.9 + 1.49 * depth + 0.10 * _pulse(t, 1.91, 2.59, 3.45)
    floor = 9 + 166 * depth
    return x, floor, scale, height, squash


def _light(p, t, depth):
    # 远处的星光在靠近镜头时散焦，前景始终保持锐利。
    for i, (x, y) in enumerate(((-94, -72), (91, -15), (-85, 26))):
        p.save()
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
    free = pose[-1]
    blend = _between(t, 0.16, 0.34) - _between(t, 5.08, 5.27)
    _wash(p, x, floor + 16 * (1 - depth), scale * (86 - 0.5 * height), scale * 10, "#462b1710")
    _wash(p, x, floor + 17 * (1 - depth), scale * (46 - 0.3 * height), scale * 5, "#482e160c")
    if free > 0:
        p.save()
        p.setOpacity(free)
        _light(p, t, depth)
        p.restore()
    p.translate(x, floor - height)
    p.scale(scale * (1 + 0.65 * squash), scale * (1 - squash))
    p.translate(0, -47)
    if blend < 1:
        _handoff(p, blend)
        return

    # 从狐狸的局部坐标平滑过渡到远处固定的气泡，回跳时沿原路归位。
    p.save()
    p.translate(-x * free / scale, (height + 47 * (scale - 0.9) - 166 * depth) * free / scale)
    p.scale(0.9 / scale, 0.9 / scale)
    _bubble(p, free, depth)
    p.restore()
    _fox(p, *pose)
