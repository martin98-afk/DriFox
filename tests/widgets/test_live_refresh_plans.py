"""同一轮热更新复用源码分析，资源和回滚仍按控件隔离。"""

import ast
import sys

import pytest
from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QHBoxLayout, QWidget

from drifox_zero.loaders.live_source import Change, ReloadTransaction
from plugins.qt_frontend import live_ui
from plugins.qt_frontend.widgets import live_layout, live_timers


def test_one_analysis_per_refresh_but_independent_resources(qtbot, monkeypatch):
    class Panel(QWidget):
        def tick(self):
            self.ticks += 1

    class Derived(Panel):
        pass

    panels = [Panel(), Derived(), Panel()]
    for panel in panels:
        qtbot.addWidget(panel)
        QHBoxLayout(panel)
        panel.ticks = 0

    before = ast.parse("def __init__(self): pass").body[0]
    after = ast.parse(
        "def __init__(self):\n"
        "    self.timer = QTimer(self)\n"
        "    self.timer.setInterval(123)\n"
        "    self.timer.timeout.connect(self.tick)\n"
        "    self.label = QLabel('状态', self)\n"
        "    self.layout().addWidget(self.label)\n"
    ).body[0]
    change = Change(sys.modules[__name__], Panel, "__init__", before, after)
    layouts, timers = [], []
    placements = live_layout._placements
    timer_plan = live_timers._timer_plan

    def track_layout(method, receiver):
        layouts.append(method)
        return placements(method, receiver)

    def track_timer(old, new):
        timers.append(new)
        return timer_plan(old, new)

    monkeypatch.setattr(live_layout, "_placements", track_layout)
    monkeypatch.setattr(live_timers, "_timer_plan", track_timer)
    for commit in (False, True):
        layouts.clear()
        timers.clear()
        with ReloadTransaction() as undo:
            live_ui.refresh([change], undo)
            assert layouts == [before, after] and timers == [after]
            for panel in panels:
                assert panel.timer.parent() is panel and panel.timer.interval() == 123
                assert not panel.timer.isActive()
                assert panel.layout().itemAt(0).widget() is panel.label
                assert panel.label.text() == "状态"
            panels[0].timer.timeout.emit()
            assert [p.ticks for p in panels] == [1 + int(commit), 0, 0]
            if commit:
                undo.commit()
        for panel in panels:
            assert hasattr(panel, "label") is commit
            assert hasattr(panel, "timer") is commit
            assert panel.layout().count() == int(commit)
            assert len(panel.findChildren(QTimer)) == int(commit)


def test_late_timer_conflict_rolls_back_every_instance(qtbot, monkeypatch):
    class Panel(QWidget):
        pass

    first, second = Panel(), Panel()
    for panel in (first, second):
        qtbot.addWidget(panel)
    second.timer = original = object()
    before = ast.parse("def __init__(self): pass").body[0]
    after = ast.parse("def __init__(self): self.timer = QTimer(self)").body[0]
    change = Change(sys.modules[__name__], Panel, "__init__", before, after)
    monkeypatch.setattr(live_ui.QApplication, "allWidgets", staticmethod(lambda: [first, second]))
    with pytest.raises(ValueError, match="resource_conflict"), ReloadTransaction() as undo:
        live_ui.refresh([change], undo)
    assert not hasattr(first, "timer") and not first.findChildren(QTimer)
    assert second.timer is original
