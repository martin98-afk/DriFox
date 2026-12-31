"""工作台拖动和重排，覆盖事件循环中的过渡帧。"""

import pytest
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.utils.design_tokens import Animations
from tests.widgets.test_workbench_tab_drag import _make_panel, _stack_order


@pytest.fixture
def tabs(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    host, panel, _ = _make_panel()
    qtbot.addWidget(host)
    host.resize(740, 450)
    panel.setGeometry(0, 0, 640, 400)
    host.show()
    panel.set_current_tab(0)
    qtbot.waitUntil(lambda: panel._indicator_ctl.indicator.geometry() == panel._tab_buttons[0].geometry())
    yield panel


def test_drag_has_one_position_marker(tabs, qapp):
    btn = tabs._tab_buttons[0]
    state = {"btn": btn, "tab_id": btn.tab_id, "start": btn.mapToGlobal(btn.rect().center())}
    tabs._tab_drag = state
    tabs._begin_tab_drag(state)
    tabs._set_tab_drag_target(state, 2)
    for _ in range(3):
        qapp.processEvents()
    assert tabs._tab_drop_indicator.isVisible()
    assert not tabs._indicator_ctl.indicator.isVisible()
    tabs.set_current_tab(0)
    assert not tabs._indicator_ctl.indicator.isVisible()
    tabs._settle_tab_drag()
    tabs._tab_shift.setCurrentTime(tabs._tab_shift.duration())
    assert tabs._indicator_ctl.indicator.geometry() == btn.geometry()
    assert tabs._indicator_ctl.indicator.isVisible()


def test_reorder_only_moves_the_requested_tab(tabs, monkeypatch):
    for i in range(40):
        tabs.open_card_tab(str(i), f"文档 {i}", QWidget(), activate=False)
    btn = tabs._tab_buttons[0]
    calls = []
    original = tabs._tab_icon

    def icon(*args, **kwargs):
        calls.append(args[0])
        return original(*args, **kwargs)

    monkeypatch.setattr(tabs, "_tab_icon", icon)
    for index in (42, 0, 15):
        assert tabs._reorder_tab("a", index)
        assert tabs._tab_ids == tabs._tab_order == _stack_order(tabs)
        assert tabs._tab_labels == [label for _, label in tabs._tab_specs()]
        assert tabs._tab_buttons[index] is btn and btn._active
        assert tabs._tab_bar_layout.itemAt(index).widget() is btn
        assert tabs.current_tab_id() == "a"
    assert not calls


def test_reorder_during_batch_keeps_only_surviving_tabs(tabs):
    with tabs.batch_tab_updates():
        tabs.close_card_tab("b")
        tabs.open_card_tab("d", "文档 D", QWidget(), activate=False)
        assert tabs._reorder_tab("c", 0)
    assert tabs._tab_ids == tabs._tab_order == _stack_order(tabs) == ["c", "a", "d"]
    assert tabs.current_tab_id() == "a"
    assert tabs._indicator_ctl.indicator.geometry() == tabs._tab_buttons[1].geometry()
    assert tabs._tab_labels == ["C", "A", "文档 D"]
