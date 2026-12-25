"""欢迎页仅在前台播放，遵守减少动态效果设置。"""

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QImage, QPainter

from app.utils.design_tokens import Animations
from app.widgets.welcome_fox import WelcomeFox


def test_fox_animation_lifecycle(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    fox = WelcomeFox(None)
    qtbot.addWidget(fox)
    fox.show()
    assert fox._svg.isValid()
    assert fox._timer.isActive()
    qtbot.mouseClick(fox, Qt.LeftButton)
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
        image.fill(Qt.transparent)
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
