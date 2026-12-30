"""同一轮热更新复用源码分析，资源和回滚仍按控件隔离。"""

import ast
import sys

import pytest
from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QHBoxLayout, QWidget

from drifox_zero.loaders.live_source import Change, ReloadTransaction
from plugins.qt_frontend import live_ui
from plugins.qt_frontend.widgets import live_layout, live_timers


def test_only_mounted_windows_receive_module_changes(qtbot, monkeypatch):
    from plugins.qt_frontend.contracts.ui_module import UIModule
    from plugins.qt_frontend.widgets import ui_composition

    class Toolbar(UIModule):
        __module__ = "plugins.qt_frontend.widgets.modules.test_toolbar"
        module_id = "probe"

        def build(self, host):
            host.calls = 0

        def refresh_live(self, host, *, undo):
            host.calls += 1

    class Override(Toolbar):
        pass

    windows = [QWidget(), QWidget()]
    for host in windows:
        qtbot.addWidget(host)
        ui_composition.mount(host, Toolbar())
    ui_composition.mount(windows[1], Override())
    assert windows[1] not in ui_composition.mounted_hosts()
    monkeypatch.setattr(live_ui, "_matching_widgets", lambda *args: pytest.fail("不应遍历全部会话"))
    with ReloadTransaction() as undo:
        live_ui.refresh([Change(sys.modules[__name__], Toolbar, "refresh_live", None, None)], undo)
        undo.commit()
    assert [w.calls for w in windows] == [1, 0]


def test_page_refresh_owns_layout_but_keeps_presentation_updates(qtbot, monkeypatch):
    class Page(QWidget):
        live_ui_managed_layouts = ("_build_ui",)

        def refresh_live(self, *, undo):
            assert not hasattr(self, "action")
            self.action = QWidget(self)
            layout.addWidget(self.action)
            undo.callback(delattr, self, "action")
            undo.callback(self.action.setParent, None)

    page = Page()
    qtbot.addWidget(page)
    layout = QHBoxLayout(page)
    before = ast.parse("def _build_ui(self): pass").body[0]
    after = ast.parse(
        "def _build_ui(self):\n"
        "    self.action = QWidget(self)\n"
        "    self.layout().addWidget(self.action)\n"
        "    self.action.setToolTip('运行')\n"
    ).body[0]
    change = Change(sys.modules[__name__], Page, "_build_ui", before, after)
    with monkeypatch.context() as patch:
        patch.setattr(page, "refresh_live", lambda required: None)
        with pytest.raises(ValueError, match="refresh_live"), ReloadTransaction() as undo:
            live_ui.refresh([change], undo)
    assert layout.count() == 0
    for commit in (False, True):
        with ReloadTransaction() as undo:
            live_ui.refresh([change], undo)
            assert layout.count() == 1 and page.action.toolTip() == "运行"
            if commit:
                undo.commit()
        assert hasattr(page, "action") is commit
        assert layout.count() == int(commit)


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

    def track_layout(method, receiver, previous=None):
        layouts.append(method)
        return placements(method, receiver, previous)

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


def test_signature_reuse_respects_instance_overrides(qtbot, monkeypatch):
    class Card(QWidget):
        def refresh_live(self, *, undo):
            assert undo is tx
            self.setToolTip("普通方法")

    cards = [Card() for _ in range(4)]
    for card in cards:
        qtbot.addWidget(card)
    monkeypatch.setattr(cards[2], "refresh_live", lambda: cards[2].setToolTip("实例覆盖"))
    monkeypatch.setattr(cards[3], "refresh_live", lambda required: pytest.fail("不应调用需要额外参数的方法"))
    change = Change(sys.modules[__name__], Card, "refresh_live", None, None)
    signatures = []
    signature = live_ui.inspect.signature

    def track(fn):
        if getattr(fn, "__func__", None) is Card.refresh_live:
            signatures.append(fn)
        return signature(fn)

    monkeypatch.setattr(live_ui.inspect, "signature", track)
    with ReloadTransaction() as tx:
        live_ui.refresh([change], tx)
        assert [card.toolTip() for card in cards] == ["普通方法", "普通方法", "实例覆盖", ""]
        assert len(signatures) == 1
    assert all(not card.toolTip() for card in cards)


def test_failed_setter_does_not_block_rest_of_rollback(qtbot):
    class Card(QWidget):
        def setStatusTip(self, a0: str | None) -> None:
            if not a0:
                raise RuntimeError("还原失败")
            super().setStatusTip(a0)

        def refresh_live(self):
            self.setFixedWidth(555)
            self.setToolTip("临时提示")
            self.setStatusTip("临时状态")

    card = Card()
    qtbot.addWidget(card)
    card.setFixedWidth(120)
    change = Change(sys.modules[__name__], Card, "refresh_live", None, None)
    with pytest.raises(RuntimeError, match="还原失败"), ReloadTransaction() as tx:
        live_ui.refresh([change], tx)
        assert card.width() == 555
    assert card.width() == 120 and not card.toolTip()
