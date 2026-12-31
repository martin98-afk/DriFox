"""设置导航的动效只影响绘制，不改变选中状态或按钮尺寸。"""

from PyQt5.QtCore import QEvent, Qt, QVariantAnimation
from PyQt5.QtWidgets import QFrame

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard, _SettingsNavButton


def test_nav_hover_and_selection_reverse_without_relayout(qtbot, qapp, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    frame = QFrame()
    qtbot.addWidget(frame)
    frame.setStyleSheet(LLMSettingsCard._nav_btn_style())
    button = _SettingsNavButton(frame)
    button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    button.setObjectName("settingsNavBtn")
    button.setText("外观")
    button.setGeometry(10, 10, 146, 36)
    button.setProperty("active", "false")
    button.set_active(False)
    assert not button.findChildren(QVariantAnimation)
    frame.show()
    before = button.geometry()
    idle = button.grab().toImage()
    qapp.sendEvent(button, QEvent(QEvent.Type.Enter))
    hover = button._hover
    assert hover is not None
    hover.setCurrentTime(40)
    assert button.grab().toImage() != idle
    qapp.sendEvent(button, QEvent(QEvent.Type.Leave))
    button.setProperty("active", "true")
    button.set_active(True)
    motion = button._motion
    assert motion is not None
    motion.setCurrentTime(44)
    mid = button._progress
    assert 0 < mid < 1 and button.font().bold()
    button.setProperty("active", "false")
    button.set_active(False)
    assert motion.startValue() == mid and not button.font().bold()
    assert button.geometry() == before
    frame.hide()
    assert not motion.state() and button._progress == 0 and not hover.state()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    frame.show()
    button.setProperty("active", "true")
    button.set_active(True)
    assert button._progress == 1 and not motion.state()
    assert button.geometry() == before and button.grab().toImage() != idle


def test_search_target_keeps_text_still_and_stops_on_hide(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    frame = QFrame()
    qtbot.addWidget(frame)
    frame.setStyleSheet(LLMSettingsCard._nav_btn_style())
    button = _SettingsNavButton(frame)
    button.setFocusPolicy(Qt.NoFocus)
    button.setObjectName("settingsNavBtn")
    button.setText("上下文")
    button.setGeometry(10, 10, 156, 36)
    frame.show()
    geometry = button.geometry()
    idle = button.grab().toImage()
    button.set_search_target(True)
    motion = button._hint_motion
    motion.setCurrentTime(40)
    middle = button.grab().toImage()
    assert middle != idle and button.search_target
    button.set_search_target(False)
    assert not motion.state() and button.grab().toImage() == idle
    button.set_search_target(True)
    frame.hide()
    assert not motion.state()
    frame.show()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    button.set_search_target(False)
    button.set_search_target(True)
    assert not motion.state() and button.geometry() == geometry
    final = button.grab().toImage()
    assert final != middle and final != idle
    assert final.copy(0, 0, 95, 36) == middle.copy(0, 0, 95, 36)
