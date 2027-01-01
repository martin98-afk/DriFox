"""启动后的一次性回收避开连续输入，不能无限等待或在关窗后执行。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtWidgets import QLineEdit, QWidget

from plugins.qt_frontend.utils.startup_idle import StartupFreezeTimer


@pytest.fixture
def startup(qtbot):
    class Window(QWidget):
        _is_streaming = False

        def get_current_window(self):
            return self

    host = QWidget()
    qtbot.addWidget(host)
    window = Window(host)
    editor = QLineEdit(window)
    host.show()
    callback = Mock()
    timer = StartupFreezeTimer(window, callback)
    assert timer.interval() == 8000 and timer.isSingleShot()
    timer.stop()
    timer._check()
    timer.stop()
    # 手动推进时钟，不依赖 CI 调度精度。
    clock = SimpleNamespace(now=0)
    timer._elapsed = SimpleNamespace(isValid=lambda: True, elapsed=lambda: clock.now)

    def advance(ms):
        clock.now = ms
        timer._check()
        timer.stop()

    yield window, editor, timer, clock, advance, callback


def test_keystroke_and_wheel_delay_collection(startup, qtbot):
    _, editor, timer, clock, advance, callback = startup
    clock.now = 370
    qtbot.keyClick(editor, Qt.Key_B)
    assert editor.text() == "b"
    advance(400)
    assert timer.interval() == 370
    clock.now = 735
    assert not timer.eventFilter(editor, QEvent(QEvent.Wheel))
    advance(770)
    callback.assert_not_called()
    advance(1135)
    callback.assert_called_once_with()
    clock.now = 1200
    qtbot.keyClick(editor, Qt.Key_C)
    assert timer._last_input == 735 and editor.text() == "bc"


def test_reload_waits_only_for_remaining_quiet_time(startup):
    _, _, timer, _, advance, callback = startup
    idle = iter((0, 360, 400))
    timer._reload_idle_ms = lambda: next(idle)
    advance(400)
    assert timer.interval() == 400
    advance(800)
    assert timer.interval() == 40
    callback.assert_not_called()
    advance(840)
    callback.assert_called_once_with()


def test_reload_cannot_starve_collection(startup):
    _, _, timer, _, advance, callback = startup
    timer._reload_idle_ms = lambda: 0
    advance(timer.MAX_WAIT_MS - 1)
    assert timer.interval() == 1
    callback.assert_not_called()
    advance(timer.MAX_WAIT_MS)
    callback.assert_called_once_with()


def test_between_turns_keeps_gc_budget_until_deadline_without_freezing(startup, qtbot):
    window, _, timer, _, advance, callback = startup
    window._message_batch = [["question"]]
    advance(400)
    assert timer.interval() == timer.QUIET_MS
    with qtbot.waitSignal(timer.destroyed):
        advance(timer.MAX_WAIT_MS)
    callback.assert_not_called()


def test_streaming_has_bounded_delay(startup):
    window, _, timer, _, advance, callback = startup
    window._is_streaming = True
    advance(400)
    advance(timer.MAX_WAIT_MS - 25)
    callback.assert_not_called()
    assert timer.interval() == 25
    advance(timer.MAX_WAIT_MS)
    callback.assert_called_once_with()


@pytest.mark.parametrize("event", [QEvent.KeyPress, QEvent.InputMethod, QEvent.Wheel])
def test_direct_input_crossing_background_deadline_waits_for_quiet(startup, event):
    window, editor, timer, clock, advance, callback = startup
    window._is_streaming = True
    timer._reload_idle_ms = lambda: 0
    deadline = timer.MAX_WAIT_MS
    clock.now = deadline - 10
    assert not timer.eventFilter(editor, QEvent(event))
    advance(deadline)
    callback.assert_not_called()
    assert timer.interval() == timer.QUIET_MS - 10
    advance(deadline + timer.QUIET_MS - 10)
    callback.assert_called_once_with()


def test_continuous_input_cannot_starve_startup_maintenance(startup):
    _, editor, timer, clock, advance, callback = startup
    deadline = timer.INPUT_MAX_WAIT_MS
    clock.now = deadline - 20
    timer.eventFilter(editor, QEvent(QEvent.InputMethod))
    advance(deadline - 1)
    assert timer.interval() == 1
    callback.assert_not_called()
    advance(deadline)
    callback.assert_called_once_with()


def test_no_activity_collects_once_and_releases_timer(startup, qtbot):
    _, _, timer, _, advance, callback = startup
    with qtbot.waitSignal(timer.destroyed):
        advance(timer.QUIET_MS)
    callback.assert_called_once_with()


def test_destroyed_window_cancels_pending_collection(startup, qtbot):
    window, _, timer, _, _, callback = startup
    timer.start(50)
    with qtbot.waitSignal(timer.destroyed):
        window.deleteLater()
    callback.assert_not_called()


@pytest.fixture
def startup_gc(qtbot, monkeypatch):
    from plugins.qt_frontend.utils import startup_idle

    state = [(2000, 10, 10)]
    collector = SimpleNamespace(
        get_threshold=lambda: state[-1],
        set_threshold=lambda *args: state.append(args),
    )
    monkeypatch.setattr(startup_idle, "gc", collector)
    host = QWidget()
    qtbot.addWidget(host)
    window = QWidget(host)
    window.get_current_window = lambda: window
    yield window, state


def test_automatic_full_gc_waits_for_startup_idle(qtbot, startup_gc):
    window, state = startup_gc
    during = []
    timer = StartupFreezeTimer(window, lambda: during.append(state[-1]))
    assert state[-1] == (2000, 10, 20)
    timer._check()
    timer._elapsed = SimpleNamespace(isValid=lambda: True, elapsed=lambda: 401)
    with qtbot.waitSignal(timer.destroyed):
        timer._check()
    assert during == [(2000, 10, 10)]
    assert state == [(2000, 10, 10), (2000, 10, 20), (2000, 10, 10)]


@pytest.mark.parametrize(
    "original, external_change, expected",
    [
        ((2000, 10, 10), None, (2000, 10, 10)),
        ((2000, 10, 10), (3000, 15, 20), (3000, 15, 10)),
        ((2000, 10, 10), (3000, 15, 13), (3000, 15, 13)),
        ((2000, 10, 0), None, (2000, 10, 0)),
        ((2000, 10, 5), None, (2000, 10, 5)),
    ],
)
def test_startup_gc_respects_shutdown_and_other_settings(qtbot, startup_gc, original, external_change, expected):
    window, state = startup_gc
    state[0] = original
    timer = StartupFreezeTimer(window, Mock())
    if external_change:
        state.append(external_change)
    with qtbot.waitSignal(timer.destroyed):
        window.deleteLater()
    assert state[-1] == expected
    if original[2] != 10:
        assert len(state) == 1


@pytest.mark.parametrize("name,value", [("_loading_session_id", "history"), ("_message_batch", [[{"role": "user"}]])])
def test_history_avoids_freeze_and_restores_gc(qtbot, monkeypatch, startup_gc, name, value):
    window, state = startup_gc
    callback = Mock()
    timer = StartupFreezeTimer(window, callback)
    timer.stop()
    monkeypatch.setattr(StartupFreezeTimer, "QUIET_MS", 0)
    timer._check()
    timer.stop()
    setattr(window, name, value)
    with qtbot.waitSignal(timer.destroyed):
        timer._check()
    assert state[-1] == (2000, 10, 10)
    callback.assert_not_called()
