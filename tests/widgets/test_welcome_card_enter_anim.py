"""欢迎页仅在前台播放，遵守减少动态效果设置。"""

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QImage, QPainter

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.welcome_fox import WelcomeFox


def test_fox_animation_lifecycle(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    fox = WelcomeFox(None)
    qtbot.addWidget(fox)
    fox.show()
    assert fox._svg.isValid()
    assert fox._timer.isActive()
    qtbot.mouseClick(fox, Qt.MouseButton.LeftButton)
    assert fox._spin.isValid()
    fox.hide()
    assert not fox._timer.isActive()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    fox.show()
    assert not fox._timer.isActive()
    assert not fox._spin.isValid()
    assert not fox.grab().isNull()


def test_fox_turns_clockwise_once_and_returns_to_rest(qtbot):
    fox = WelcomeFox(None)
    qtbot.addWidget(fox)
    angles = [fox._spin_angle(i / 100) for i in range(101)]
    assert angles[0] == 0 and angles[50] == 180 and angles[-1] == 360
    assert all(a < b for a, b in zip(angles, angles[1:]))
    assert angles[1] < 0.2 and 360 - angles[-2] < 0.2


def test_spin_lands_on_original_frame(qtbot):
    fox = WelcomeFox(None)
    qtbot.addWidget(fox)

    def frame(ms):
        image = QImage(200, 200, QImage.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        fox._draw(painter, 750, ms)
        painter.end()
        return image

    resting = frame(0)
    assert resting != frame(fox.SPIN_MS // 2)
    assert resting == frame(fox.SPIN_MS) == frame(fox.SPIN_MS + 100)


def test_bubble_stays_hidden_until_the_turn_finishes():
    start = WelcomeFox.FADE_OUT_MS
    end = start + WelcomeFox.TURN_MS
    pose = WelcomeFox._spin_pose
    assert pose(0) == (0, 1)
    assert pose(WelcomeFox.SPIN_MS) == (1, 1)
    assert all(pose(ms)[0] == 0 and pose(ms)[1] > pose(ms + 1)[1] for ms in range(start))
    assert all(pose(ms)[1] == 0 for ms in range(start, end + 1))
    assert all(pose(ms)[0] == 1 and pose(ms)[1] < pose(ms + 1)[1] for ms in range(end, WelcomeFox.SPIN_MS))


def test_turn_limits_angular_step_at_sixty_hz():
    frames = round(WelcomeFox.TURN_MS * 60 / 1000)
    angles = [WelcomeFox._spin_angle(i / frames) for i in range(frames + 1)]
    steps = [b - a for a, b in zip(angles, angles[1:])]
    assert max(steps) < 7
    assert max(abs(b - a) for a, b in zip(steps, steps[1:])) < 0.6


def test_fox_keeps_its_silhouette_at_both_transitions(qtbot):
    fox = WelcomeFox(None)
    qtbot.addWidget(fox)
    assert fox.width() == fox.height() == 128

    def frame(ms):
        image = QImage(200, 200, QImage.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.Antialiasing)
        # 固定呼吸相位，只测点击动作前后的轮廓。
        fox._draw(painter, 750, ms)
        painter.end()
        return image

    for boundary in (fox.FADE_OUT_MS, fox.FADE_OUT_MS + fox.TURN_MS):
        before, after = frame(boundary - 1), frame(boundary + 1)
        changed = sum(
            abs(before.pixelColor(x, y).alpha() - after.pixelColor(x, y).alpha()) > 32
            for y in range(200)
            for x in range(200)
        )
        assert changed < 50


def test_tail_tip_moves_while_root_stays_in_place(qtbot):
    from math import pi

    from plugins.qt_frontend.widgets.fox_run import draw_tail

    def tail(stride, reach):
        image = QImage(200, 200, QImage.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        draw_tail(painter, stride, reach)
        painter.end()
        return image

    assert tail(0, 0) == tail(pi, 0)
    # 在狐狸自身坐标中，尾根始终连着身体，尾尖在同一步内有明显的起伏。
    low, high = tail(0, 1), tail(pi, 1)
    assert low.pixelColor(60, 150).alpha() == high.pixelColor(60, 150).alpha() == 255
    assert low.pixelColor(150, 72).alpha() == 0 < high.pixelColor(150, 72).alpha()


def test_ears_sweep_back_without_moving_their_roots(qtbot):
    from plugins.qt_frontend.widgets.fox_run import draw_ears

    def ears(sweep):
        image = QImage(100, 100, QImage.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        draw_ears(painter, sweep, sweep, 0)
        painter.end()
        return image

    idle, swept = ears(0), ears(1)
    # 近、远耳尖均进入原先的空白区域，耳根仍压在头部下方。
    for x, y in ((31, 56), (44, 40)):
        assert idle.pixelColor(x, y).alpha() == 0 < swept.pixelColor(x, y).alpha()
    for x, y in ((45, 69), (74, 62)):
        assert idle.pixelColor(x, y).alpha() == swept.pixelColor(x, y).alpha() == 255


def test_peak_turn_sweeps_tail_above_nose_and_keeps_ears_distinct(qtbot):
    fox = WelcomeFox(None)
    qtbot.addWidget(fox)
    image = QImage(200, 200, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.Antialiasing)
    # 抵消半圈旋转，只检查狐狸相对自身的姿势。忽略半透明的光晕。
    painter.translate(200, 200)
    painter.rotate(180)
    fox._draw(painter, 750, fox.FADE_OUT_MS + fox.TURN_MS / 2)
    painter.end()

    def spans(y):
        filled = [image.pixelColor(x, y).alpha() > 200 for x in range(image.width())]
        return sum(b and not a for a, b in zip(filled, filled[1:]))

    # 上方依次为两只耳朵和白尾尖，下方鼻尖与尾巴之间仍留有空隙。
    assert spans(38) == 3
    assert image.pixelColor(128, 38).blue() > 150
    assert spans(89) == 2
