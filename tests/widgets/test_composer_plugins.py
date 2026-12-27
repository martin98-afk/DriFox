"""插件入口与多内容托盘交互。使用真实 QWidget 和注册表，无外部插件依赖。"""

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QPoint, QPointF, Qt
from PyQt5.QtGui import QWheelEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QCheckBox, QPushButton, QVBoxLayout, QWidget

from plugins.foundation.infra.ui_event_bus import UIEventBus
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.widgets.cards.floating.queue_message_card import QueueMessageCard
from plugins.qt_frontend.widgets.cards.floating.undo_delete_card import UndoDeleteCard
from plugins.qt_frontend.widgets.project_tray import ComposerTray, ProjectTray
from plugins.qt_frontend.widgets.team_member_tray import Member, TeamMemberTray


@pytest.fixture
def composer(qtbot, monkeypatch):
    registry = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", registry)
    bus = UIEventBus()
    monkeypatch.setattr(UIEventBus, "_instance", bus)
    win = QWidget()
    qtbot.addWidget(win)
    win.resize(720, 400)
    layout = QVBoxLayout(win)
    wrapper = QWidget(win)
    layout.addWidget(wrapper)
    project = ProjectTray("默认项目", lambda: ["默认项目"], win, host=win)
    tray = ComposerTray(layout, wrapper, (QueueMessageCard(win), UndoDeleteCard(win), project))
    win.show()
    qtbot.waitExposed(win)
    return win, tray, registry


def test_more_uses_real_widget_across_resize_replacement_and_unload(qtbot, composer):
    win, tray, registry = composer
    calls = []

    def make(label):
        def factory(host):
            assert host is win
            calls.append(label)
            btn = QCheckBox(label)
            btn.setFixedWidth(108)
            return btn

        return factory

    def register(key, priority, label):
        registry.register_slot_entry(
            "toolbar:composer_tray", key, "trial", priority=priority, payload=make(label), metadata={"scope": "all"}
        )

    register("normal", 5, "普通")
    register("most", 12, "高优先级")
    register("another", 5, "同优先级")
    strip = tray._plugins
    qtbot.waitUntil(lambda: strip is not None and strip.more.isHidden())
    assert [strip.line.itemAt(i).widget().text() for i in range(3)] == ["高优先级", "普通", "同优先级"]
    normal = strip.line.itemAt(1).widget()
    win.resize(360, 400)
    qtbot.waitUntil(lambda: strip.more.isVisible())
    assert strip.line.itemAt(0).widget().text() == "高优先级"
    assert strip._popup is None
    strip.more.click()
    qtbot.waitUntil(normal.isVisible)
    assert normal.window() is strip._popup
    normal.click()
    QTest.keyClick(strip._popup, Qt.Key.Key_Escape)
    assert not strip._popup.isVisible()
    win.resize(720, 400)
    qtbot.waitUntil(lambda: strip.more.isHidden() and normal.isVisible())
    assert normal.isChecked() and normal.window() is win
    register("another", 14, "热替换")
    assert calls == ["普通", "高优先级", "同优先级", "热替换"]
    assert normal.isChecked() and strip.line.itemAt(0).widget().text() == "热替换"
    win.resize(280, 400)
    qtbot.waitUntil(strip.more.isVisible)
    strip.more.click()
    registry.unload_plugin("trial")
    qtbot.waitUntil(lambda: strip.isHidden() and sip.isdeleted(normal))
    assert not strip._popup.isVisible() and tray._project.isVisible()


def test_visibility_scope_and_one_open_panel(qtbot, composer):
    win, tray, registry = composer

    def add(label, metadata=None):
        registry.register_slot_entry(
            "toolbar:composer_tray", label, "trial", payload=lambda host: QPushButton(label), metadata=metadata
        )

    add("仅欢迎")
    add("所有", {"scope": "all"})
    add("聊天", {"scope": "chat"})
    strip = tray._plugins
    assert list(strip._items) == ["仅欢迎", "所有"]
    always = strip._items["所有"][1]
    tray._project.hide()
    qtbot.waitUntil(lambda: list(strip._items) == ["所有", "聊天"])
    assert tray.isVisible() and strip._items["所有"][1] is always
    members = TeamMemberTray(win)
    members.bind("run", (Member("1", "leader", "leader", "idle"), Member("2", "plan", "plan", "question")), "1", False)
    tray.mount_members(members)
    qtbot.waitUntil(members.strip.isVisible)
    tray._queue.set_entries([{"id": str(i), "text": str(i)} for i in range(8)])
    tray._queue.show_card()
    tray._undo.set_entry("已删除一轮", 2)
    tray._undo.show_card()
    qtbot.waitUntil(lambda: members.strip.isHidden() and tray._queue._scroll.isVisible())
    assert members.alert.isVisible() and tray._undo._restore_btn.isVisible()
    win.resize(400, 400)
    qtbot.waitUntil(strip.more.isVisible)
    actions = (members.handle, members.fold, tray.queue_button, strip.more, members.alert, tray._undo._restore_btn)

    def all_actions_fit():
        for button in actions:
            assert button.isVisible()
            assert button.visibleRegion().boundingRect().width() == button.width(), (
                button.objectName(),
                button.geometry(),
                button.parentWidget().geometry(),
                tray.geometry(),
            )

    qtbot.waitUntil(all_actions_fit, timeout=1200)
    tray.queue_button.click()
    qtbot.waitUntil(lambda: members.strip.isVisible() and tray._queue._scroll.isHidden())
    assert tray._undo._ttl_timer.isActive() and tray._queue.entry_count == 8
    tray.queue_button.click()
    tray._queue.hide_card()
    qtbot.waitUntil(members.strip.isVisible)
    tray.set_suspended(True)
    assert not tray.isVisible()
    tray.set_suspended(False)
    assert members.strip.isVisible()
    tray.unmount_members(members)
    tray._undo.hide_card()
    assert tray.isVisible()
    registry.unload_plugin("trial")
    qtbot.waitUntil(tray.isHidden)


def test_detach_drawer_restores_standalone_queue_and_undo(qtbot, composer):
    win, tray, _ = composer
    queue, undo = tray._queue, tray._undo
    queue.set_entries([{"id": "1", "text": "保留排队消息"}])
    queue.show_card()
    undo.set_entry("消息已删除", 2)
    undo.show_card()
    qtbot.waitUntil(queue._header.isVisible)
    assert tray.queue_button is None
    row = queue._rows()[0]
    members = TeamMemberTray(win)
    members.bind("run", (Member("head", "leader", "leader", "idle"),), "head", False)
    tray.mount_members(members)
    assert tray.queue_button.isChecked() and queue._header.isHidden()
    tray.queue_button.click()
    assert queue._scroll.isHidden()
    tray.unmount_members(members)
    qtbot.waitUntil(lambda: queue._header.isVisible() and row.isVisible())
    assert tray.queue_button.isHidden() and undo._depth_label.isVisible()
    assert undo._ttl_timer.isActive() and tray._project.handle.text()
    assert queue.geometry().bottom() < undo.y() < tray._project.y()


def test_member_strip_scroll_and_reopen(qtbot, composer):
    win, tray, _ = composer
    members = TeamMemberTray(win)
    rows = (Member("head", "leader", "leader", "idle"),) + tuple(
        Member(str(i), "review", f"review · {i}", "idle") for i in range(1, 14)
    )
    members.bind("run", rows[:4], "head", False)
    tray.mount_members(members)
    qtbot.waitUntil(members.strip.isVisible)
    view = members.member_view
    viewport = view.viewport()
    bar = view.horizontalScrollBar()
    qtbot.waitUntil(lambda: view.width() > 0 and not bar.isVisible())
    widgets = len(members.strip.findChildren(QWidget))
    members.bind("run", rows, "head", False)
    qtbot.waitUntil(lambda: bar.isVisible() and bar.maximum() > 0)
    assert len(members.strip.findChildren(QWidget)) == widgets
    assert not viewport.autoFillBackground() and bar.height() <= 6
    pinned = members.leader.geometry()

    def wheel(pixel, angle):
        pos = viewport.rect().center()
        event = QWheelEvent(
            QPointF(pos),
            QPointF(viewport.mapToGlobal(pos)),
            pixel,
            angle,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.ScrollUpdate,
            False,
        )
        QApplication.sendEvent(viewport, event)
        assert event.isAccepted()

    wheel(QPoint(), QPoint(0, -120))
    step = view.gridSize().width()
    assert bar.value() == step
    wheel(QPoint(-17, 0), QPoint())
    assert bar.value() == step + 17
    rows = (*rows[:-1], Member("13", "review", "review · 13", "thinking"))
    members.bind("run", rows, "head", False)
    QApplication.processEvents()
    assert bar.value() == step + 17
    bar.setValue(bar.maximum())
    assert members.leader.geometry() == pinned
    last = members.model.index(12, 0)
    requested = []
    members.selected.connect(requested.append)
    qtbot.mouseClick(viewport, Qt.MouseButton.LeftButton, pos=view.visualRect(last).center())
    members.leader.click()
    assert requested == ["13", "head"]

    members.bind("run", rows, "head", True)
    assert members.strip.isHidden()
    bar.setValue(0)
    members.bind("run", rows, "13", True)
    members.bind("run", rows, "13", False)
    qtbot.waitUntil(lambda: viewport.rect().contains(view.visualRect(last)))
    win.resize(355, 400)
    qtbot.waitUntil(lambda: view.width() < 300 and viewport.rect().contains(view.visualRect(last)))
    members.bind("run", rows[1:], "1", False)
    assert members.leader.isHidden() and members.model.rowCount() == 13
    qtbot.waitUntil(lambda: viewport.rect().contains(view.visualRect(members.model.index(0, 0))))


def test_team_indicator_and_repeated_layout(qtbot, composer, monkeypatch):
    from plugins.qt_frontend.utils.motion import Animations

    win, tray, _ = composer
    members = TeamMemberTray(win)
    rows = (Member("a", "leader", "队长", "idle"), Member("b", "plan", "计划", "thinking"))
    members.bind("run", rows, "a", False)
    tray.mount_members(members)
    qtbot.waitUntil(members.strip.isVisible)
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    members.bind("run", rows, "b", False)
    anim = members._indicator
    anim.pause()
    anim.setCurrentTime(anim.duration() // 3)
    assert 0.35 < members._delegate.indicator < 1
    view = members.member_view
    rect = view.visualRect(members.model.index(0, 0))
    mid = view.viewport().grab(rect).toImage()
    anim.setCurrentTime(anim.duration())
    assert members._delegate.indicator == 1
    assert rect == view.visualRect(members.model.index(0, 0))
    assert mid != view.viewport().grab(rect).toImage()
    members.bind("run", rows, "a", False)
    assert members.leader.indicator == 0.35
    members.bind("run", rows, "b", False)
    members.set_context(600, 470, True)
    assert anim.state() == anim.Stopped and members._delegate.indicator == 1
    members.set_context(600, 470, False)
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    members.bind("run", rows, "a", False)
    assert anim.state() == anim.Stopped and members.leader.indicator == 1

    updates = []
    original = members._refresh

    def track(**kw):
        updates.append(kw)
        original(**kw)

    monkeypatch.setattr(members, "_refresh", track)
    for _ in range(100):
        members.set_context(600, 470, False)
    assert not updates
    members.pinned_window_id = "b"
    members.set_context(600, 470, False)
    assert len(updates) == 1 and members.leader.member == rows[1]
    tray.unmount_members(members)
    tray.mount_members(members)
    assert members.strip.isVisible()
