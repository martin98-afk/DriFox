"""检查会话切换的中间帧和等待提示，直接采样 Qt 绘制结果。"""

from PyQt5.QtCore import QAbstractAnimation, Qt
from PyQt5.QtGui import QColor, QPixmap
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.utils.motion import Animations
from plugins.qt_frontend.widgets.history_first_paint import HistoryFirstPaintGate, capture_chat_frame
from plugins.qt_frontend.widgets.message_card import _WaitingIndicator
from plugins.qt_frontend.widgets.message_footer import FooterActions


def test_fade_preserves_composite_before_revealing_new_chat(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    viewport = QWidget()
    qtbot.addWidget(viewport)
    viewport.resize(220, 100)
    viewport.setStyleSheet("background: #183287")
    viewport.show()
    gate = HistoryFirstPaintGate(lambda: viewport, lambda: None, lambda *_: None)
    # 模拟保存旧图后视口被拉宽，快照还含有半透明区域。
    frame = QPixmap(300, 200)
    frame.setDevicePixelRatio(2)
    frame.fill(QColor(241, 130, 51, 160))
    gate.begin("A", frame)
    cover = gate._cover
    cover._frame_anim.pause()
    cover._frame_anim.setCurrentTime(180)

    def pixels():
        image = viewport.grab().toImage()
        return [image.pixelColor(x * image.width() // 10, image.height() // 2).getRgb()[:3] for x in (2, 9)]

    before = pixels()
    assert before[0] != before[1]
    assert gate.reveal(animate=True)
    assert cover.testAttribute(Qt.WA_TransparentForMouseEvents)
    assert cover.graphicsEffect() is None
    cover._fade_anim.pause()
    assert cover._fade_anim.duration() == Animations.PRESS_MS
    assert cover._frame.devicePixelRatioF() == 2
    assert pixels() == before
    cover._fade_anim.setCurrentTime(cover._fade_anim.duration() // 3)
    mid = pixels()
    opacity = cover._opacity
    assert 0 < opacity < 1
    gate.cancel()
    after = pixels()
    assert after[0] == after[1]
    for old, blend, new in zip(before, mid, after):
        for a, b, c in zip(old, blend, new):
            assert abs(a * opacity + c * (1 - opacity) - b) <= 3
    assert gate._fading is None and cover.isHidden()


def test_viewport_resize_covers_new_pixels_and_ends_stale_fade(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    viewport = QWidget()
    qtbot.addWidget(viewport)
    viewport.resize(220, 100)
    viewport.show()
    gate = HistoryFirstPaintGate(lambda: viewport, lambda: None, lambda *_: None)
    frame = QPixmap(viewport.size())
    frame.fill(QColor("#0077aa"))
    gate.begin("resize", frame)
    cover = gate._cover
    assert cover is not None
    viewport.resize(340, 180)
    assert cover.geometry() == viewport.rect()
    image = viewport.grab().toImage()
    assert image.pixelColor(10, 10) == QColor("#0077aa")
    assert image.pixelColor(image.width() - 1, image.height() - 1) == cover._background
    assert gate.reveal(animate=True) and gate._fading is cover
    viewport.resize(240, 90)
    assert gate._fading is None and cover.isHidden()


def test_loading_dots_share_motion_setting_and_cancel_cleanly(qtbot, monkeypatch):
    enabled = True
    monkeypatch.setattr(Animations, "motion_enabled", lambda: enabled)
    viewport = QWidget()
    qtbot.addWidget(viewport)
    viewport.resize(320, 140)
    viewport.show()
    gate = HistoryFirstPaintGate(lambda: viewport, lambda: None, lambda *_: None)
    gate.begin("A")
    cover = gate._cover
    cover.set_hint_visible(True)
    cover.advance_hint(0)
    first = viewport.grab().toImage()
    cover.advance_hint(480)
    assert first != viewport.grab().toImage()
    enabled = False
    cover.advance_hint(600)
    static = viewport.grab().toImage()
    cover.advance_hint(920)
    assert static == viewport.grab().toImage()
    assert capture_chat_frame(viewport) is None
    assert gate.reveal(animate=True)
    assert gate._fading is None and cover.isHidden()


def test_first_token_timer_sleeps_outside_viewport(qtbot, monkeypatch):
    enabled = True
    monkeypatch.setattr(Animations, "motion_enabled", lambda: enabled)
    viewport = QWidget()
    qtbot.addWidget(viewport)
    viewport.resize(320, 100)
    indicator = _WaitingIndicator(viewport)
    indicator.resize(300, 40)
    viewport.show()
    assert indicator._timer.isActive()
    indicator.move(0, -100)
    indicator._advance()
    assert not indicator._timer.isActive()
    indicator.move(0, 0)
    indicator.set_elapsed(2.0)
    assert indicator._timer.isActive()
    enabled = False
    indicator._advance()
    assert not indicator._timer.isActive() and indicator._phase is None
    enabled = True
    indicator.set_elapsed(3.0)
    assert indicator._timer.isActive()
    viewport.hide()
    assert not indicator._timer.isActive()


def test_stream_wave_pauses_while_clipped_and_resumes_on_repaint(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    viewport = QWidget()
    qtbot.addWidget(viewport)
    viewport.resize(320, 100)
    actions = FooterActions(viewport)
    actions.setGeometry(0, 0, 200, 36)
    viewport.show()
    actions.set_streaming(True)
    anim = actions._animation
    qtbot.waitUntil(lambda: actions._phase > 0)
    actions.move(0, -100)
    qtbot.waitUntil(lambda: anim.state() == QAbstractAnimation.Paused)
    assert actions.isVisible()
    phase = actions._phase
    qtbot.wait(80)
    assert actions._phase == phase
    actions.move(0, 0)
    qtbot.waitUntil(lambda: anim.state() == QAbstractAnimation.Running and actions._phase != phase)
    actions.move(0, -100)
    qtbot.waitUntil(lambda: anim.state() == QAbstractAnimation.Paused)
    actions.set_streaming(False)
    actions.move(0, 0)
    qtbot.waitUntil(lambda: anim.state() == QAbstractAnimation.Stopped)
    assert actions.action_opacity == 1 and not actions.streaming


def test_opaque_ready_snapshot_is_reused_and_wait_hint_fades_in(qtbot, monkeypatch):
    from plugins.qt_frontend.widgets import history_first_paint

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    monkeypatch.setattr(history_first_paint, "_cover_background", lambda: "#212126")
    viewport = QWidget()
    qtbot.addWidget(viewport)
    viewport.resize(320, 140)
    viewport.show()
    gate = HistoryFirstPaintGate(lambda: viewport, lambda: None, lambda *_: None)
    frame = capture_chat_frame(viewport)
    assert frame is not None
    gate.transition_to_ready(frame)
    assert gate._fading._frame is frame and gate._fading._frame_anim is None
    gate.begin("next")
    cover = gate._cover
    cover.set_hint_visible(True)
    intensities = []
    for elapsed in (0, Animations.HOVER_MS / 2, Animations.HOVER_MS):
        cover.advance_hint(elapsed)
        image = viewport.grab().toImage()
        intensities.append(
            sum(
                abs(image.pixelColor(x, y).red() - 33)
                for x in range(image.width())
                for y in range(image.height() // 2, image.height())
            )
        )
    assert intensities[0] == 0 < intensities[1] < intensities[2]
    gate.cancel()


def test_translucent_snapshot_still_composites(qtbot, monkeypatch):
    from plugins.qt_frontend.widgets import history_first_paint

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    monkeypatch.setattr(history_first_paint, "_cover_background", lambda: "rgba(12, 35, 44, 100)")
    viewport = QWidget()
    qtbot.addWidget(viewport)
    viewport.show()
    gate = HistoryFirstPaintGate(lambda: viewport, lambda: None, lambda *_: None)
    frame = capture_chat_frame(viewport)
    assert frame.hasAlphaChannel()
    gate.transition_to_ready(frame)
    assert gate._fading._frame is not frame
    gate.cancel()
