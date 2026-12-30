"""启动期间按时间片交还事件循环，窗口关闭后不再构造控件。"""

from types import SimpleNamespace

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QObject, QTimer

from plugins.qt_frontend.utils import preheat


class _Shell(QObject):
    _opening_database = True


@pytest.mark.parametrize("stop", ["none", "close", "delete", "late"])
def test_startup_dispatch_boundary(qapp, monkeypatch, stop):
    callbacks, events = [], []
    parent = _Shell()
    now = [0.0]
    monkeypatch.setattr(preheat, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(QTimer, "singleShot", lambda delay, f: callbacks.append((delay, f)))

    def advance(delay):
        assert len(callbacks) == 1
        actual, fn = callbacks.pop()
        assert actual == delay
        fn()

    def prepare():
        try:
            events.append("fast")
            yield None
            now[0] += 0.008
            events.append("slow")
            yield None
            events.append("worker")
            yield 4
            events.append("loaded")
        finally:
            events.append("released")

    preheat.run_startup_steps(parent, prepare(), lambda: events.append("ready"))
    assert not events
    advance(1)
    assert events == ["fast", "slow"]
    advance(1)
    assert events[-1] == "worker"
    if stop == "close":
        parent._opening_database = False
    if stop == "delete":
        sip.delete(parent)
    advance(4)
    if stop in ("close", "delete"):
        assert events[-2:] == ["worker", "released"]
    else:
        assert events[-2:] == ["loaded", "released"]
        if stop == "late":
            parent._opening_database = False
        advance(1)
        assert ("ready" in events) == (stop == "none")
    assert not callbacks
