"""Qt 旧代等待 DeferredDelete 时，只有已提交的订阅能继续接收事件。"""

from contextlib import ExitStack

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QCoreApplication, QEvent, pyqtSignal, pyqtSlot
from PyQt5.QtWidgets import QWidget

from drifox_zero.capabilities.pool import CapabilityDenied
from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.qt_frontend.capabilities import ui_core


class _Tabs(QWidget):
    activeTabChanged = pyqtSignal(int)


class _Panel(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.received = []

    @pyqtSlot(int)
    def record(self, value):
        self.received.append(value)


@pytest.mark.stress
def test_window_events_retire_before_deferred_delete(qtbot, monkeypatch):
    tabs = _Tabs()
    qtbot.addWidget(tabs)
    monkeypatch.setattr(ui_core, "_resolve_tab_window", lambda: tabs)
    registry = CapabilityRegistry()
    cid = "window.events"
    registry.register(cid, ui_core._window_events, surface="ui")

    def bind():
        panel = _Panel(tabs)
        pool = registry.build_pool(surface="ui", plugin="panel", host=panel, declared={cid})
        subscribe = pool[cid]
        assert subscribe(panel.record)
        return panel, subscribe

    try:
        active, subscribe = bind()
        for index in range(32):
            with ExitStack() as cleanup, registry.stage_reload("panel", cleanup, surface="ui") as publish:
                candidate, pending = bind()
                if index % 2:
                    with publish():
                        retired, stale = active, subscribe
                        active, subscribe = candidate, pending
                else:
                    retired, stale = candidate, pending

            retired.deleteLater()
            assert not sip.isdeleted(retired)
            assert tabs.receivers(tabs.activeTabChanged) == 1
            previous = retired.received.copy()
            expected = [*active.received, index]
            tabs.activeTabChanged.emit(index)
            assert retired.received == previous
            assert active.received == expected
            with pytest.raises(CapabilityDenied):
                stale(retired.record)
            QCoreApplication.sendPostedEvents(retired, QEvent.DeferredDelete)
            assert sip.isdeleted(retired)

        registry.release_plugin("panel", surface="ui")
        assert not tabs.receivers(tabs.activeTabChanged)
        with pytest.raises(CapabilityDenied):
            subscribe(active.record)
        active, subscribe = bind()
        registry.unregister(cid, surface="ui")
        assert not tabs.receivers(tabs.activeTabChanged)
        with pytest.raises(CapabilityDenied):
            subscribe(active.record)
        assert not registry._effects
    finally:
        registry.clear()


def test_desktop_lifecycle_binds_each_service_generation():
    from drifox_zero.capabilities.bootstrap import _entry, _prepare

    def actions():
        batch = _prepare(_entry("backend_host"), "backend_host", "runtime")

        def action(name):
            return batch.entries[f"service.backend_host:{name}", "runtime"].turn_action

        lifecycle = action("desktop_lifecycle")
        assert lifecycle("start") is action("activate_desktop")
        assert lifecycle("stop") is action("stop_desktop")
        with pytest.raises(KeyError):
            lifecycle("_desktop_scope")
        return lifecycle

    first, second = actions(), actions()
    for name in ("start", "stop"):
        assert first(name) is not second(name)
