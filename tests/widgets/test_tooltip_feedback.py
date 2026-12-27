"""提示框生命周期和页脚交互，使用真实 Qt 事件与绘制结果。"""

from PyQt5.QtCore import QEvent, Qt, QVariantAnimation
from PyQt5.QtGui import QIcon, QPixmap
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets import simple_hover_tooltip as tips
from plugins.qt_frontend.widgets.message_footer import FooterActions


def test_footer_hover_uses_declared_delay_and_no_redundant_filter(qapp, qtbot):
    actions = FooterActions(None)
    qtbot.addWidget(actions)
    btn = actions.add_button(QIcon(), "分支")
    assert btn.toolTip() == btn.accessibleName() == "分支"
    assert tips.get_hover_filter(btn) is None
    actions.show()
    qapp.sendEvent(btn, QEvent(QEvent.Enter))
    controller = tips.get_hover_filter(btn)
    assert controller._timer.interval() == 200 and controller._timer.isActive()
    btn.setToolTip("已复制")
    assert tips.get_hover_filter(btn) is controller
    assert controller._text == "已复制"
    btn.hide()
    assert not controller._timer.isActive()


def test_theme_refresh_only_measures_visible_tips(qtbot, monkeypatch):
    anchor = QWidget()
    qtbot.addWidget(anchor)
    anchor.show()
    shown, hidden = tips.SimpleHoverTooltip(), tips.SimpleHoverTooltip()
    for tip in (shown, hidden):
        qtbot.addWidget(tip)
        tip.set_text("模型说明")
    shown.show_above(anchor)
    old = hidden.size()
    font = hidden._font
    larger = type(font)(font)
    larger.setPixelSize(32)
    monkeypatch.setattr(tips, "_get_tooltip_font", lambda: larger)
    tips.refresh_all_tooltips()
    assert shown.width() > old.width()
    assert hidden.size() == old
    hidden.set_text("模型说明")
    assert hidden.size() == shown.size()
    hidden.show_above(anchor)
    assert hidden.size() == shown.size()


def test_tooltip_motion_stops_and_does_not_restart_on_text_update(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    tip = tips.SimpleHoverTooltip()
    qtbot.addWidget(tip)
    tip.set_text("下一项")
    tip.show()
    fade = tip.findChild(QVariantAnimation)
    assert fade and fade.state() == fade.Running
    fade.pause()
    fade.setCurrentTime(fade.duration() // 2)
    mid = tip.grab().toImage()
    tip.set_text("上一项")
    assert fade.state() == fade.Paused
    tip.set_text("下一项")
    fade.setCurrentTime(fade.duration())
    assert tip.grab().toImage() != mid
    tip.hide()
    assert fade.state() == fade.Stopped and not tip._selfguard.isActive()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    tip.show()
    assert fade.state() == fade.Stopped and tip._opacity == 1


def test_high_dpi_previews_use_logical_pixels(qtbot):
    tip = tips.SimpleHoverTooltip()
    qtbot.addWidget(tip)
    pm = QPixmap(160, 80)
    pm.fill(Qt.red)
    pm.setDevicePixelRatio(2.0)
    tip.set_pixmap(pm, "图")
    assert tip.width() == 80 + tip._padding_h * 2
    frame = tip.grab().toImage()
    dpr = frame.devicePixelRatioF()
    assert frame.pixelColor(round(tip.width() * dpr / 2), round(20 * dpr)).red() == 255
