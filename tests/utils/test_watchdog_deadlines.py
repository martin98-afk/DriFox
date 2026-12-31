"""不轮询心跳，仍按最后一次心跳和独立的指标截止时间触发。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QObject

from plugins.qt_frontend.utils import main_thread_watchdog as wd


@pytest.fixture
def watchdog(qapp, monkeypatch):
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(wd, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(wd, "_EL_METRICS_ENABLED", False)
    watch = wd.MainThreadWatchdog()
    return watch, clock


def test_monitor_rearms_after_block_or_suspension(watchdog, monkeypatch):
    watch, clock = watchdog
    reports, waits = [], []

    def advance(timeout):
        waits.append(timeout)
        match len(waits):
            case 1:
                clock.now = 10
                watch._tick()
            case 2:
                clock.now = 10.25
                watch._tick()
                clock.now = 10.5
            case 3:
                clock.now = 10.75
            case 4:
                clock.now = 17
                watch._tick()
                watch.set_suspended(True)
            case 5:
                clock.now = 20
                watch.set_suspended(False)
            case 6:
                clock.now = 20.5
            case _:
                watch.stop()

    monkeypatch.setattr(watch._changed, "wait", advance)
    monkeypatch.setattr(watch, "_report", reports.append)
    watch._monitor_loop()
    assert waits == [None, 0.5, 0.25, None, None, 0.5, None]
    assert reports == [0.5, 0.5]


def test_metrics_deadline_still_runs_when_suspended(watchdog, monkeypatch):
    watch, clock = watchdog
    monkeypatch.setattr(wd, "_EL_METRICS_ENABLED", True)
    watch._tick()
    watch.set_suspended(True)
    metrics = Mock(side_effect=watch.stop)
    monkeypatch.setattr(watch, "_emit_metrics", metrics)
    monkeypatch.setattr(watch._changed, "wait", lambda timeout: setattr(clock, "now", timeout))
    watch._monitor_loop()
    assert clock.now == wd._EL_REPORT_INTERVAL_S
    metrics.assert_called_once_with()


@pytest.mark.parametrize("destroy", [False, True])
def test_monitor_stops_while_waiting_for_first_tick(qapp, destroy):
    parent = QObject()
    watch = wd.MainThreadWatchdog(parent=parent)
    watch.start()
    if destroy:
        sip.delete(parent)
    else:
        watch.stop()
        assert not watch._timer.isActive()
    watch._monitor.join(2)
    assert not watch._monitor.is_alive()
    watch.stop()  # 父对象先销毁后，aboutToQuit 仍可能再次进入。


def test_windows_wait_is_filtered_from_busy_thread_dump():
    assert wd._IDLE_TOP_LINE_RE.search("WaitForMultipleObjects(handles)")
    assert not wd._IDLE_TOP_LINE_RE.search("d.get('number')")
