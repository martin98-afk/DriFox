"""发送、停止和监控表格的快速操作与中间帧。"""

from PyQt5.QtCore import Qt

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.cards.settings.plugin_runtime_monitor import PluginRuntimeMonitor
from plugins.qt_frontend.widgets.stop_button import SendStopButton


def test_send_stop_reverses_without_resetting_progress(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    button = SendStopButton()
    qtbot.addWidget(button)
    button.show()
    first = button.grab().toImage()
    surface = button._surface
    assert button.grab().toImage() == first and button._surface is surface
    button.set_stop_mode()
    assert button.is_stop_mode() and button._timer.running
    motion = button._mode_motion
    motion.setCurrentTime(motion.duration() // 3)
    level = button._stop_level
    mid = button.grab().toImage()
    assert 0 < level < 1 and mid != first
    button.set_send_mode()
    assert not button.is_stop_mode() and not button._timer.running
    assert button._stop_level == level and button.grab().toImage() == mid
    button.set_stop_mode()
    button.set_send_enabled(False)
    assert button._activation == 1
    button.hide()
    assert not button._timer.running and button._surface is None
    assert motion.state() == motion.Stopped and button._stop_level == 1
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    button.show()
    assert button.grab().toImage() != mid
    button.set_send_mode()
    assert button._activation == button._stop_level == 0
    assert motion.state() == motion.Stopped


def test_monitor_changes_only_affected_rows(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    view = PluginRuntimeMonitor()
    qtbot.addWidget(view)
    monkeypatch.setattr(view, "refresh", lambda: None)
    details = []
    monkeypatch.setattr(view, "_refresh_detail", lambda: details.append(view._selected()))
    view.resize(960, 540)
    view.show()
    rows = [
        dict(
            name=f"demo-{i}",
            title=f"示例插件 {i}",
            state="active",
            services=3,
            resources=2,
            waiting=0,
            binding_errors=0,
            max_ms=None,
            errors=0,
            attention=False,
        )
        for i in range(30)
    ]
    view._set_rows(rows)
    table = view._table
    delegate = table.itemDelegate()
    table.setCurrentCell(12, 1)
    delegate._motion.setCurrentTime(40)
    assert 0 < delegate._level < 1
    mid = table.grab().toImage()
    delegate._motion.setCurrentTime(delegate._motion.duration())
    assert table.grab().toImage() != mid
    view._detail_page = 2
    table.setCurrentCell(12, 0)
    assert view._detail_page == 2 and details == ["demo-0", "demo-12"]
    item = table.item(12, 0)
    scroll = table.verticalScrollBar().value()
    rows[2]["resources"] = 10
    view._set_rows(rows)
    assert table.item(2, 3).text() == "10"
    assert table.item(12, 0) is item and table.verticalScrollBar().value() == scroll
    assert view._selected() == "demo-12" and view._detail_page == 2
    table.setCurrentCell(13, 0)
    table.setCurrentCell(12, 0)
    assert view._detail_page == 1 and delegate._motion.state() == delegate._motion.Running
    view.hide()
    assert delegate._level == 1 and delegate._motion.state() == delegate._motion.Stopped
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    view.show()
    table.setCurrentCell(14, 0)
    assert delegate._level == 1 and delegate._motion.state() == delegate._motion.Stopped
    assert table.item(14, 0).data(Qt.UserRole) == view._selected()


def test_query_refinement_keeps_visible_command_rows(qtbot, monkeypatch, qapp):
    from PyQt5.QtWidgets import QVBoxLayout, QWidget

    from plugins.qt_frontend.widgets.cards.floating import command_card

    monkeypatch.setattr(command_card, "get_pinned_keys", set)
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(740, 520)
    card = command_card.CommandCard()
    QVBoxLayout(host).addWidget(card)
    card._all_items = [dict(type="command", name=f"cmd-{i:03d}", description="") for i in range(250)]
    host.show()
    card.show()
    card.load_items("cmd-")
    qapp.processEvents()
    row = card._slot_widgets[0]
    hidden = []
    monkeypatch.setattr(row, "hide", lambda: hidden.append(True))
    card.load_items("cmd-0", incremental=True)
    assert len(card._filtered_items) == 100
    assert card._slot_widgets[0] is row and not hidden and row._query == "cmd-0"
    assert row._selected and card._item_y(99) == 99 * command_card.ITEM_HEIGHT
    card.dismiss()


def test_wheel_opens_only_nearby_history_slots_without_frame_cache(qtbot, qapp):
    """预取需要单行槽；未启用帧缓存的会话也要在滚进合并占位前准备好。"""
    from PyQt5.QtWidgets import QScrollArea, QWidget

    from plugins.qt_frontend.widgets.modules.chat_area_module import ChatMessageLayout
    from tests.widgets.test_history_jump_chunked_load import _make_win

    win = _make_win()
    area = win.chat_scroll_area = QScrollArea()
    qtbot.addWidget(area)
    area.setWidgetResizable(True)
    area.resize(600, 400)
    body = win.chat_container = QWidget()
    layout = win.chat_layout = ChatMessageLayout(body, area)
    area.setWidget(body)
    win._history_drag_full = True
    win._insert_history_span(0, 40, 100, 0)
    tail = QWidget(body)
    tail.setFixedHeight(1200)
    layout.addWidget(tail)
    area.show()
    qapp.processEvents()
    bar = area.verticalScrollBar()
    bar.setValue(tail.y() + 200)
    before = bar.maximum(), bar.value(), tail.y()
    win._history_prefetch_top = bar.value() + 25
    win._mark_user_scroll_input()
    win._thumb_dragging = True
    win._expand_history_at_viewport()
    assert set(win._batch_placeholders) == {0}
    win._thumb_dragging = False
    win._expand_history_at_viewport()
    assert 39 in win._batch_placeholders
    assert not hasattr(win._batch_placeholders[39], "_history_span")
    assert 30 not in win._batch_placeholders
    assert (bar.maximum(), bar.value(), tail.y()) == before


def test_history_reuses_first_slot_across_boundaries(qtbot, qapp):
    from PyQt5.QtWidgets import QScrollArea, QWidget

    from plugins.qt_frontend.widgets.modules.chat_area_module import ChatMessageLayout
    from tests.widgets.test_history_jump_chunked_load import _make_win

    area = QScrollArea()
    qtbot.addWidget(area)
    area.setWidgetResizable(True)
    area.resize(800, 600)
    win = _make_win()
    win.chat_container = QWidget()
    win.chat_scroll_area = area
    layout = win.chat_layout = ChatMessageLayout(win.chat_container, area)
    area.setWidget(win.chat_container)
    win._history_drag_full = True
    for i in (0, 3, 6):
        win._insert_history_span(i, i + 3, 100, layout.count())
    original = win._batch_placeholders.copy()
    area.show()
    qapp.processEvents()
    initial = layout.sizeHint().height()
    win._expand_history_at_viewport()
    assert layout.sizeHint().height() == initial
    for i in (0, 3):
        assert win._batch_placeholders[i] is original[i]
        assert "_history_span" not in original[i].__dict__
    win._expand_history_at(8)
    assert win._batch_placeholders[6] is original[6]
    assert win._batch_placeholders[6]._history_span == (2, 100)
    assert layout.sizeHint().height() == initial
    assert layout.itemAt(layout.count() - 1).widget() is win._batch_placeholders[8]
