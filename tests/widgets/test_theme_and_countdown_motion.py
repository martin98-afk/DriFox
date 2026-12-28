"""外观选择与审批倒计时的中间帧和生命周期。"""

from PyQt5.QtCore import QRectF
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.cards.floating.countdown_chip import CountdownChip
from plugins.qt_frontend.widgets.cards.settings.theme_mode_card import ThemeModeSelector


def test_switch_reverse_hide_and_reduce(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    selector = ThemeModeSelector(compact=True)
    qtbot.addWidget(selector)
    selector.show()
    selector.set_mode("light")
    selector._anim.setCurrentTime(60)
    rect, weights = QRectF(selector._indicator_rect), selector._weights
    assert 0 < weights[2] < 1
    selector.set_mode("auto")
    assert selector._indicator_rect == rect and selector._weights == weights
    selector._anim.setCurrentTime(45)
    assert selector._indicator_rect.x() < rect.x()
    selector.hide()
    assert not selector._anim.state() and selector._weights == (1, 0, 0)
    selector.show()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    selector.set_mode("dark")
    assert not selector._anim.state() and selector._weights == (0, 1, 0)


def test_chip_timer_follows_visibility_and_timeout(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    parent = QWidget()
    qtbot.addWidget(parent)
    chip = CountdownChip(parent)
    chip.start(65)
    width = chip.width()
    parent.show()
    chip.set_left(10)
    qtbot.waitUntil(lambda: chip._glow > 0)
    parent.hide()
    assert not chip._breath.running
    parent.show()
    assert chip._breath.running
    chip.set_left(0)
    assert not chip._breath.running and not chip._glow and chip.width() == width
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    chip.start(5)
    assert chip._level() == "danger" and not chip._breath.running
    chip.stop()
