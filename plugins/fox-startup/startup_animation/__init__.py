"""小狐狸 · 探望。从图标中跃出，侧脸探星，卷尾跃回。"""

from math import sin
from pathlib import Path
from typing import NamedTuple

from PyQt5.QtCore import QPointF, QRectF, Qt
from PyQt5.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QRadialGradient, QTransform

DURATION_MS = 5760
_TOUCH = 3.06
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


def _profile(p, head, pose):
    flick, blink, gaze = pose.flick, pose.blink, pose.gaze
    release, wave = pose.release, pose.wave

    # 直接使用 286 × 275 原标的坐标。肩颈与吻部共用关节点，抬头时白色颈毛也被牵动。
    def face(x, y):
        # 转向镜头时只缩短吻部的投影，保留原图标的额头和颈毛轮廓。
        return head.map(QPointF(x - 0.32 * max(0, x - 100) * pose.turn, y))

    p.save()
    p.setTransform(head, True)
    p.translate(80, 48)
    p.rotate(0.55 * flick + pose.far_ear)
    p.translate(-80, -48)
    p.fillPath(
        _path(49, 44, (59, 22, 78, 6, 97, 0), (102, -2, 101, 4, 100, 10), (98, 20, 98, 36, 99, 51), (75, 65)),
        _gradient(84, 4, 76, 45, "#ff7b1f", "#ff6919", "#ed4f13"),
    )
    p.restore()

    mid = QPointF(170 + 16 * release, 167 + 4 * release + wave * 0.38)
    coat = QPainterPath(QPointF(33, 233))
    coat.cubicTo(QPointF(-5, 193), QPointF(-13, 123), face(25, 76))
    coat.cubicTo(face(33, 45), face(66, 26), face(98, 44))
    coat.cubicTo(face(132, 61), face(122, 88), face(156, 106))
    coat.quadTo(face(164, 110), face(157, 115))
    coat.cubicTo(face(140, 132), face(119, 123), face(100, 139))
    coat.cubicTo(face(90, 163), mid + QPointF(-48, 13), mid)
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
    fold = _path(tip_x + 4, 9, (tip_x + 10, 28, 67, 45, 77, 55), (64, 46, tip_x + 6, 30, tip_x + 4, 9))
    p.fillPath(fold, QColor("#7bbb4212"))
    # 眼角固定在原标的位置，眨眼只合拢上下眼睑。
    p.translate(105 - 7 * pose.turn, 87)
    p.rotate(17 - 8 * pose.turn)
    p.scale(1, 1 + 0.24 * pose.bright)
    smile = blink * pose.turn
    eye = _path(
        -12,
        -1 + 2 * smile,
        (-6, -7 + 3 * blink - 2 * smile, 5, -8 + 4 * blink - 2 * smile, 12, 2 * smile),
        (5, 7 - 8 * blink - 2 * smile, -5, 7 - 8 * blink - 2 * smile, -12, -1 + 2 * smile),
    )
    p.fillPath(eye, QColor("#393535"))
    p.setClipPath(eye)
    p.setOpacity(1 - blink)
    _oval(
        p, QColor("#fffdf8"), 3 - 5 * pose.turn, -1 - 1.55 * gaze, 1.58 + 0.48 * pose.bright, 1.55 + 0.48 * pose.bright
    )
    p.restore()

    _tail(p, mid, release, wave, pose.curl)


def _tail(p, mid, release, wave, curl):
    # 卷尾在腰后展开。白色尾尖和橙色尾腹共用轮廓，分色线沿原标上缘运动。
    tip = QPointF(255 + 37 * release - 0.4 * wave - 77 * curl, 108 - 24 * release + wave - 39 * curl)
    rim = QPointF(241 + 11 * release - 0.14 * wave, 218 + wave * 0.22)
    root = QPointF(33, 233)
    cap = QPainterPath(mid)
    cap.cubicTo(mid + QPointF(39, -10), tip + QPointF(-15 + 20 * curl, 25 + 12 * curl), tip)
    cap.cubicTo(tip + QPointF(13 + 42 * curl, 57), rim + QPointF(18, -27), rim)
    tail = QPainterPath(root)
    tail.cubicTo(QPointF(68, 236), mid - QPointF(71, -18), mid)
    tail.connectPath(cap)
    # 两段曲线在同一水平切线上相交。卷尾摆动时下缘仍贴住落点。
    tail.cubicTo(rim + QPointF(-24, 36), QPointF(179, 275), QPointF(136, 275))
    tail.cubicTo(98, 275, 60, 262, root.x(), root.y())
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


class _Jump(NamedTuple):
    start: float
    end: float
    height: float
    depth: float
    x: float


# 只在腾空时改变落点和景深。两次腾跃间留出压身和再次发力的时间。
_JUMPS = (
    _Jump(0.39, 0.79, 63, 0.25, 30),
    _Jump(0.89, 1.21, 41, 0.61, 4),
    _Jump(1.30, 1.65, 50, 1.0, -36),
    _Jump(3.89, 4.34, 54, 0.53, -86),
    _Jump(4.425, 4.79, 38, 0.16, -103),
    _Jump(4.89, 5.405, 67, 0.0, 0),
)


class _Motion(NamedTuple):
    x: float
    depth: float
    height: float
    compression: float
    stretch: float
    pitch: float


def _motion(t):
    x = depth = height = compression = stretch = pitch = 0.0
    for i, jump in enumerate(_JUMPS):
        duration = jump.end - jump.start
        phase = (t - jump.start) / duration
        if phase >= 1:
            x, depth = jump.x, jump.depth
        elif phase > 0:
            # 中途保持水平速度，起落时平滑加减速，身体下缘在着地期间固定。
            edge = min(phase, 1 - phase)
            ramp = 0.15
            distance = (edge**2 / (2 * ramp) if edge < ramp else edge - ramp / 2) / (1 - ramp)
            progress = distance if phase <= 0.5 else 1 - distance
            x, depth = _mix(x, jump.x, progress), _mix(depth, jump.depth, progress)
            # 抛物线两端接一段三次曲线，接触地面时竖直速度归零。
            u = min(edge / 0.19, 1)
            height = 4 * edge * (u * (2 - u) - edge) * jump.height
        if i == 0:
            compression += _pulse(t, 0.245, 0.343, jump.start + 0.05)
        elif i == 3:
            compression += _pulse(t, jump.start - 0.21, jump.start - 0.075, jump.start + 0.04)
        recovery = 0.20 if i in (2, 5) else 0.15
        compression += _pulse(t, jump.end - 0.048, jump.end + 0.047, jump.end + recovery)
        # 头先探出，经过最高点后收下巴，腹部随后接住重量。
        stretch += _pulse(phase, -0.08, 0.34, 1.02)
        pitch += -9 * _pulse(phase, -0.19, 0.29, 0.82) + 5 * _pulse(phase, 0.47, 0.85, 1.32)
    return _Motion(x, depth, height, compression, stretch, pitch)


class _Pose(NamedTuple):
    pitch: float
    gaze: float
    blink: float
    flick: float
    wave: float
    release: float
    lean: float
    lift: float
    free: float
    curl: float
    turn: float = 0
    far_ear: float = 0
    bright: float = 0


def _pose(t, move=None):
    free = _between(t, _JUMPS[0].start, 0.72) - _between(t, 5.07, _JUMPS[-1].end)
    move = move or _motion(t)
    # 耳尖比肩膀晚约三帧，尾尖再晚三到四帧（以 60 Hz 为例）。
    ears = _motion(t - 0.047)
    tail = _motion(t - 0.105)
    # 回跃时先收颈，再让尾尖从胸前卷过。最后一跃重新探出头去够气泡。
    tuck = _pulse(t, 3.71, 4.12, 4.48) + 0.62 * _pulse(t, 4.425, 4.63, 4.92)
    curl = _pulse(t, 3.82, 4.17, 4.54) + 0.65 * _pulse(t, 4.48, 4.72, 4.96)
    pose = _Pose(
        pitch=(move.pitch + 2 * move.compression) * free + 14 * tuck,
        gaze=0,
        blink=_pulse(t, 1.59, 1.68, 1.77),
        flick=free * (11 * ears.compression - 22 * ears.stretch),
        wave=free * (25 * tail.stretch - 23 * tail.compression) - 28 * curl,
        release=free * (0.62 * tail.stretch + 0.34 * move.stretch - 0.19 * tail.compression) - 0.88 * curl,
        lean=free * (27 * move.stretch - 8 * move.compression) - 36 * tuck,
        lift=free * (8 * move.stretch - 10 * move.compression) - 8 * tuck,
        free=free,
        curl=curl,
    )
    return _visit(t, pose) if 1.8 < t < 3.96 else pose


def _visit(t, pose):
    # 一只耳朵先转向动静，视线先于头部到达。靠近镜头时先短嗅，再伸颈触星。
    listen = _between(t, 1.94, 2.26) - _between(t, 2.36, 2.83)
    turn = _between(t, 2.34, 2.81) - _between(t, 3.12, 3.57)
    sniff = _pulse(t, 2.42, 2.755, 2.965)
    reach = _pulse(t, 2.865, _TOUCH, 3.36)
    # 碰到后先闭眼缩头，尾巴晚半拍扫起，睁眼望向飞走的星星。
    recoil = _pulse(t, _TOUCH, 3.31, 3.58)
    follow = _pulse(t, 3.27, 3.61, 3.88)
    return pose._replace(
        pitch=pose.pitch - 21 * listen + 6 * sniff + 10 * reach - 5 * recoil - 14 * follow,
        gaze=_pulse(t, 1.88, 2.225, 2.59) - _pulse(t, 2.4, 2.98, 3.35) + 0.8 * follow,
        blink=_between(t, 3.065, 3.15) - _between(t, 3.265, 3.405),
        bright=0.85 * listen + turn,
        turn=turn,
        far_ear=-22 * _pulse(t, 1.82, 1.975, 2.15) + 11 * listen + 12 * turn - 17 * recoil,
        flick=pose.flick + 13 * _pulse(t, 2.06, 2.265, 2.53) - 12 * turn - 12 * recoil + 11 * follow,
        lean=pose.lean - 9 * listen + 16 * turn + 12 * sniff + 22 * reach - 15 * recoil,
        lift=pose.lift + 6 * listen - 5 * sniff - 6 * reach + 7 * recoil + 3 * follow,
        wave=pose.wave + 14 * _pulse(t, 2.08, 2.52, 2.9) + 9 * reach - 24 * _pulse(t, 3.12, 3.46, 3.86),
        release=pose.release + 0.22 * turn - 0.19 * follow,
        curl=pose.curl + 0.29 * _pulse(t, 3.16, 3.49, 3.94),
    )


def _fox(p, pose: _Pose, squash=0):
    free = pose.free
    p.save()
    p.translate(7 * free, -21.75 * free)
    p.scale(0.5, 0.5)
    p.translate(-143, -137.5)
    head = QTransform()
    head.translate(67 + 7 * free + pose.lean, 91 - 5 * free - pose.lift)
    # 落地的形变由胸腹吸收，保持眼睛和吻部的比例。
    head.scale(1 / (1 + 0.65 * squash), 1 / (1 - squash))
    head.rotate(pose.pitch)
    size = 1 + 0.07 * free + 0.115 * pose.turn
    head.scale(size, size)
    head.translate(-67, -91)
    _profile(p, head, pose)
    p.restore()


def _position(t, move=None):
    m = move or _motion(t)
    scale = 0.9 + 1.49 * m.depth
    squash = 0.077 * m.compression - 0.026 * m.stretch
    floor = 9 + 166 * m.depth
    return m.x, floor, scale, m.height, squash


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
    _fox(q, _pose(0))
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


def _spark(p, t):
    if t <= 1.82 or t >= 3.96:
        return
    # 停在鼻尖前等小狐狸主动触碰。碰到后沿弧线飞回远处的气泡。
    fall = _between(t, 2.20, 2.79)
    flight = _between(t, _TOUCH, 3.84)
    flash = _pulse(t, _TOUCH, 3.135, 3.34)
    x = _mix(103, 50, fall) + 52 * fall * (1 - fall) + 48 * flight
    y = _mix(-124, 3, fall) - 122 * _between(t, _TOUCH, 3.59) + 21 * _between(t, 3.59, 3.87)
    p.save()
    p.setOpacity(_between(t, 1.82, 2.13) - _between(t, 3.74, 3.96))
    _wash(p, x, y, 27 + 19 * flash, 27 + 19 * flash, QColor(255, 176, 69, round(56 + 74 * flash)))
    _star(p, x, y, 10 + 6 * flash - 6 * flight, 12 + 78 * fall + 100 * flight, QColor("#ffb44d"))
    _star(p, x + 16 + 11 * flash - 24 * flight, y - 14 - 17 * flash + 19 * flight, 4 - 2 * flight, 0, QColor("#ffe3a2"))
    if flash > 0:
        _star(p, x + 23 * flash, y + 5, 5 * flash, 12, QColor("#fff2c6"))
        _star(p, x - 7, y - 27 * flash, 4 * flash, -8, QColor("#ffcf76"))
    p.restore()


def paint(p: QPainter, elapsed_ms: float):
    t = elapsed_ms / 1000
    p.translate(SIZE[0] / 2, SIZE[1] / 2)
    p.setPen(Qt.NoPen)
    move = _motion(t)
    x, floor, scale, height, squash = _position(t, move)
    depth = move.depth
    pose = _pose(t, move)
    free = pose.free
    blend = _between(t, 0.16, 0.245) - _between(t, 5.605, 5.72)
    # 阴影跟随落点；腾空时接触阴影消退。
    ground = floor + 21.75 * scale * (1 - free)
    contact = 1 - _ease(height / 30)
    _wash(p, x, ground, scale * (54 + 0.29 * height), scale * 7, QColor(35, 17, 6, round(77 - 0.8 * height)))
    _wash(p, x, ground, scale * (31 + 40 * squash), scale * 3.0, QColor(15, 9, 6, round(150 * contact)))
    if free > 0:
        p.save()
        p.setOpacity(free)
        _light(p, t, depth)
        p.restore()
    _spark(p, t)
    # 气泡留在远处，不跟随身体压缩和腾空。
    if blend == 1:
        p.save()
        p.translate(0, 9 - 47 * 0.9)
        p.scale(0.9, 0.9)
        detach = _between(t, 0.245, 0.60) - _between(t, 5.16, 5.57)
        _bubble(p, detach, depth)
        p.restore()
    p.translate(x, ground - height)
    p.scale(scale * (1 + 0.65 * squash), scale * (1 - squash))
    p.rotate(0.008 * height * move.pitch)
    p.translate(0, -68.75 + 21.75 * free)
    if blend < 1:
        _handoff(p, blend)
    else:
        _fox(p, pose, squash)
