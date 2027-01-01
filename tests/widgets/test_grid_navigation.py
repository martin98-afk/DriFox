"""页面与插件网格的键盘导航、连续关闭、右键与滚动复用。"""

from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QEvent, QPoint, Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QPushButton, QScrollArea, QToolButton, QWidget

from plugins.qt_frontend.utils.motion import Animations
from plugins.qt_frontend.utils.appearance import get_icon
from plugins.qt_frontend.widgets.custom_title_bar import SidebarPageButton, _PageGridMenu
from plugins.qt_frontend.widgets.tab_panel import _PluginGridMenu


@pytest.fixture
def anchor(qtbot):
    button = QWidget()
    qtbot.addWidget(button)
    button.show()
    return button


def _pages(count):
    return [
        SimpleNamespace(
            tab_id=i,
            page_icon=get_icon("工具"),
            accessibleName=lambda n=i: f"工作台 {n} · 很长的页面名称",
            _closable=i != 0,
        )
        for i in range(count)
    ]


def test_page_menu_uses_page_name_without_temporary_action_hint(anchor, qtbot):
    page = SidebarPageButton("chat", "编码", anchor)
    page.setToolTip("编码（展开会话列表）")
    menu = _PageGridMenu(anchor, [page], "chat", lambda _: None, lambda _: None, host_width=350)
    qtbot.addWidget(menu)
    menu.popup(anchor.mapToGlobal(QPoint(5, 5)))
    qtbot.waitExposed(menu)
    current = menu.findChild(QToolButton, "pageGridCell")
    assert current is not None
    assert current.text() == current.toolTip() == page.accessibleName() == "编码"
    assert page.toolTip() == "编码（展开会话列表）"
    menu.close()


def _plugins(count):
    return [(None, f"工具 {i}", ("window", str(i), f"工具 {i}", "test")) for i in range(count)]


def test_plugin_window_is_bounded_and_dispatches_current_payload(anchor, qtbot, monkeypatch):
    picked, contexts = [], []
    items = _plugins(240)
    menu = _PluginGridMenu(anchor, items, picked.append, lambda: None, max_height=250)
    monkeypatch.setattr(menu, "_show_cell_context", lambda cell, value, pos: contexts.append(value))
    menu.popup(QPoint(10, 10))
    qtbot.waitExposed(menu)
    area = menu.findChild(QScrollArea)
    cells = set(menu.findChildren(QToolButton, "pluginGridCell"))
    assert 0 < len(cells) < 30 and menu.height() <= 250
    bar = area.verticalScrollBar()
    for pos in (bar.maximum(), 43, bar.maximum() // 3, 0, bar.maximum()):
        bar.setValue(pos)
        QApplication.processEvents()
        assert set(menu.findChildren(QToolButton, "pluginGridCell")) == cells
        assert area.viewport().childAt(30, 22) in cells
    last = next(cell for cell in cells if cell.text() == items[-1][1])
    assert area.viewport().rect().contains(last.mapTo(area.viewport(), last.rect().center()))
    QTest.mouseClick(last, Qt.RightButton)
    assert contexts == [items[-1][2]] and menu.isVisible()
    QTest.mouseClick(last, Qt.LeftButton)
    assert picked == [items[-1][2]] and not menu.isVisible()


def test_keyboard_navigates_across_rows_and_escapes(anchor, qtbot):
    entries = _plugins(121)
    picked = []
    menu = _PluginGridMenu(anchor, entries, picked.append, lambda: None, max_height=300)
    menu.popup(QPoint(5, 5))
    qtbot.waitExposed(menu)
    for key in (Qt.Key_End, Qt.Key_Up, Qt.Key_Left, Qt.Key_Return):
        QTest.keyClick(menu, key)
    assert picked == [entries[-5][2]] and not menu.isVisible()
    menu.popup(QPoint(5, 5))
    QTest.keyClick(menu, Qt.Key_Escape)
    assert not menu.isVisible() and len(picked) == 1


def test_page_closing_and_keeping_current_visible(anchor, qtbot):
    picked, closed = [], []
    menu = _PageGridMenu(anchor, _pages(107), 91, picked.append, closed.append, lambda: 91, 350, max_height=230)
    menu.popup(QPoint(5, 5))
    qtbot.waitExposed(menu)
    area = menu.findChild(QScrollArea)
    assert menu.height() <= 230 and area.verticalScrollBar().value() > 0

    def cell(index):
        return next(c for c in menu.findChildren(QToolButton, "pageGridCell") if c.property("tabId") == index)

    current = cell(91)
    assert current.property("current") and current.toolTip() == current.text()
    assert area.viewport().rect().contains(current.mapTo(area.viewport(), current.rect().center()))
    assert len(menu.findChildren(QToolButton, "pageGridCell")) < 40
    QTest.mouseClick(cell(90).findChild(QPushButton, "pageGridClose"), Qt.LeftButton)
    assert closed == [90] and menu.isVisible() and not picked
    assert cell(91).property("current")
    QTest.keyClick(menu, Qt.Key_End)
    QTest.keyClick(menu, Qt.Key_Return)
    assert picked == [106]


def test_short_page_grid_keeps_position_and_shrinks(anchor, qtbot):
    closed = []
    menu = _PageGridMenu(anchor, _pages(7), 0, lambda _: None, closed.append, lambda: 0, 350)
    menu.popup(QPoint(5, 5))
    qtbot.waitExposed(menu)
    original = menu.geometry()
    for i in range(6, 0, -1):
        cell = next(c for c in menu.findChildren(QToolButton, "pageGridCell") if c.property("tabId") == i)
        QTest.mouseClick(cell.findChild(QPushButton, "pageGridClose"), Qt.LeftButton)
        QApplication.processEvents()
    assert closed == [6, 5, 4, 3, 2, 1]
    assert menu.pos() == original.topLeft() and menu.width() == original.width() and menu.height() < original.height()
    assert menu.isVisible()
    menu.close()


def test_feedback_has_intermediate_frames_and_no_geometry_changes(anchor, qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    menu = _PluginGridMenu(anchor, _plugins(5), lambda _: None, lambda: None)
    menu.popup(QPoint(10, 10))
    qtbot.waitExposed(menu)
    cell = menu.findChildren(QToolButton, "pluginGridCell")[2]
    before = cell.grab().toImage()
    rect = cell.geometry()
    QApplication.sendEvent(cell, QEvent(QEvent.Enter))
    motion = cell._motion
    motion.setCurrentTime(40)
    mid = cell.grab().toImage()
    assert mid != before and cell.geometry() == rect
    QApplication.sendEvent(cell, QEvent(QEvent.Leave))
    assert mid == cell.grab().toImage()
    motion.setCurrentTime(motion.duration())
    assert before == cell.grab().toImage()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    QApplication.sendEvent(cell, QEvent(QEvent.Enter))
    assert not motion.state() and cell.grab().toImage() != mid
    menu.close()
    assert not motion.state()


def test_scroll_rebind_loads_only_new_icons_and_cancels_pending_press(anchor, qtbot, monkeypatch):
    picked, contexts, loads = [], [], []

    def load_icon(index):
        loads.append(index)
        return get_icon("工具")

    items = [(lambda n=i: load_icon(n), str(i), i) for i in range(121)]
    menu = _PluginGridMenu(anchor, items, picked.append, lambda: None, max_height=240)
    monkeypatch.setattr(menu, "_show_cell_context", lambda _, key, pos: contexts.append(key))
    menu.popup(QPoint(10, 10))
    qtbot.waitExposed(menu)
    assert 0 < len(loads) < 30
    bar = menu._area.verticalScrollBar()
    for button in (Qt.LeftButton, Qt.RightButton):
        cell = menu._cells[0]
        QTest.mousePress(cell, button)
        bar.setValue(bar.maximum())
        QApplication.processEvents()
        assert 120 in loads and menu._cells[-1].isHidden()
        assert menu._cells[-1].property("pluginPayload") is None
        QTest.mouseRelease(cell, button)
        assert not contexts and not picked and menu.isVisible()
        bar.setValue(0)
    assert len(set(loads)) == len(loads) < 60
    menu.close()


@pytest.mark.parametrize("kind", ["page", "plugin"])
def test_scrolling_background_keeps_the_panel_theme(anchor, qtbot, monkeypatch, kind):
    from plugins.qt_frontend.utils.design_tokens import Colors

    monkeypatch.setattr(Colors, "CARD_BG", "rgba(20, 20, 20, {alpha})")
    if kind == "page":
        menu = _PageGridMenu(anchor, _pages(60), 0, lambda _: None, lambda _: None, host_width=352)
    else:
        menu = _PluginGridMenu(anchor, _plugins(60), lambda _: None, lambda: None)
    menu.popup(QPoint(10, 10))
    qtbot.waitExposed(menu)
    # 取两列之间的空隙，避免图标、文字、悬停态和当前页底色。
    point = menu._cells[0].mapTo(menu, QPoint(menu._cells[0].width() + 1, 12))
    assert menu.grab().toImage().pixelColor(point).name() == "#141414"
    menu.close()


def test_repeated_close_at_bottom_of_narrow_menu(anchor, qtbot):
    closed = []
    menu = _PageGridMenu(
        anchor, _pages(47), 46, lambda _: None, closed.append, lambda: 46 - len(closed), 200, max_height=165
    )
    menu.popup(QPoint(5, 5))
    qtbot.waitExposed(menu)
    assert menu._cols == 1
    viewport = menu._area.viewport()
    for i in range(46, 0, -1):
        cell = next(c for c in menu._cells if c.property("tabId") == i)
        assert cell.property("current")
        assert viewport.rect().contains(cell.mapTo(viewport, cell.rect().center()))
        QTest.mouseClick(cell.findChild(QPushButton, "pageGridClose"), Qt.LeftButton)
        QApplication.processEvents()
    assert closed == list(range(46, 0, -1))
    assert len(menu._cells) == 1
    assert menu._cells[0].property("current")
    close = menu._cells[0].findChild(QPushButton, "pageGridClose")
    assert close is None or not close.isVisible()
    menu.close()


def test_first_arrow_after_closing_current_page_follows_host_selection(anchor, qtbot):
    picked, closed = [], []
    menu = _PageGridMenu(anchor, _pages(7), 3, picked.append, closed.append, lambda: 0, 350)
    menu.popup(QPoint(10, 10))
    qtbot.waitExposed(menu)
    assert menu.findChild(QScrollArea) is None
    QTest.mouseClick(menu._cells[3].findChild(QPushButton, "pageGridClose"), Qt.LeftButton)
    assert closed == [3] and menu._cells[0].property("current")
    QTest.keyClick(menu, Qt.Key_Right)
    QTest.keyClick(menu, Qt.Key_Return)
    assert picked == [1]


@pytest.mark.parametrize("kind", ["page", "plugin"])
def test_scroll_one_row_preserves_overlapping_buttons_and_hit_targets(anchor, qtbot, kind):
    if kind == "page":
        menu = _PageGridMenu(anchor, _pages(107), 0, lambda _: None, lambda _: None, host_width=350)
    else:
        menu = _PluginGridMenu(anchor, _plugins(107), lambda _: None, lambda: None, max_height=370)
    menu.popup(QPoint(10, 10))
    qtbot.waitExposed(menu)
    bar = menu._area.verticalScrollBar()
    viewport = menu._area.viewport()
    for pos in (2 * menu._step, 3 * menu._step, 2 * menu._step, bar.maximum(), bar.maximum() - menu._step, 0):
        before = {cell.entry.key: cell for cell in menu._cells if cell.entry}
        bar.setValue(pos)
        QApplication.processEvents()
        for i, cell in enumerate(menu._cells, menu._start):
            if i >= len(menu._entries):
                assert cell.isHidden() and cell.entry is None
                continue
            assert cell.entry is menu._entries[i] and cell.toolTip() == cell.entry.title
            if cell.entry.key in before:
                assert cell is before[cell.entry.key]
            row, col = divmod(i, menu._cols)
            point = QPoint(col * (menu._cell_width + menu.GAP) + 10, row * menu._step - pos + 15)
            if viewport.rect().contains(point):
                assert viewport.childAt(point) is cell
    menu.close()


@pytest.mark.parametrize(
    "background,accent", [("rgba(24, 24, 24, {alpha})", "#95cfff"), ("rgba(252, 252, 252, {alpha})", "#254684")]
)
def test_keyboard_focus_immediate_ink_reversible_and_cleared_on_rebind(anchor, qtbot, monkeypatch, background, accent):
    from plugins.qt_frontend.utils.design_tokens import Colors

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    monkeypatch.setattr(Colors, "CARD_BG", background)
    monkeypatch.setattr(Colors, "TEXT_ACCENT", accent)
    picked = []
    menu = _PluginGridMenu(anchor, _plugins(126), picked.append, lambda: None, max_height=310)
    menu.popup(QPoint(10, 10))
    qtbot.waitExposed(menu)
    first, second = menu._cells[:2]
    original = first.grab().toImage()
    rect = first.geometry()
    QTest.keyClick(menu, Qt.Key_Home)
    start = first.grab().toImage()
    assert first.keyboard and start != original
    first._motion.setCurrentTime(40)
    mid = first.grab().toImage()
    level = first._level
    assert start != mid and 0 < level < 1 and rect == first.geometry()
    QTest.keyClick(menu, Qt.Key_Right)
    assert second.keyboard and not first.keyboard and first._level == level
    QTest.keyClick(menu, Qt.Key_Left)
    assert first.keyboard and first.grab().toImage() == mid
    menu._area.verticalScrollBar().setValue(menu._area.verticalScrollBar().maximum())
    assert (
        first.entry is not menu._entries[0] and not first.keyboard and not first._motion.state() and first._level == 0
    )
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    QTest.keyClick(menu, Qt.Key_End)
    last = menu._cells[-1]
    assert last.keyboard and last._level == 1 and not (last._motion and last._motion.state())
    QTest.keyClick(menu, Qt.Key_Return)
    assert picked == [_plugins(126)[-1][2]] and not menu.isVisible()
    assert all(not cell.keyboard and not cell._level for cell in menu._cells)


def test_hover_survives_close_in_same_slot(anchor, qtbot, monkeypatch):
    from PyQt5.QtGui import QCursor

    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    menu = _PageGridMenu(anchor, _pages(15), 0, lambda _: None, lambda _: None, lambda: 0, 350)
    menu.popup(QPoint(10, 10))
    qtbot.waitExposed(menu)
    cell = menu._cells[4]
    close = cell._close_button
    point = close.mapToGlobal(close.rect().center())
    monkeypatch.setattr(QCursor, "pos", lambda: point)
    QApplication.sendEvent(cell, QEvent(QEvent.Enter))
    assert cell._level == 1
    QTest.mouseClick(close, Qt.LeftButton)
    QApplication.processEvents()
    assert cell.entry.key == 5 and menu.childAt(menu.mapFromGlobal(point)) is close
    assert cell._level == 1
    menu.close()


def test_hover_follows_stationary_pointer_over_scrolled_grid(anchor, qtbot, monkeypatch):
    from PyQt5.QtGui import QCursor

    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    menu = _PluginGridMenu(anchor, _plugins(121), lambda _: None, lambda: None, max_height=370)
    menu.popup(QPoint(10, 10))
    qtbot.waitExposed(menu)
    cell = menu._cells[3]
    point = cell.mapToGlobal(cell.rect().center())
    monkeypatch.setattr(QCursor, "pos", lambda: point)
    QApplication.sendEvent(cell, QEvent(QEvent.Enter))
    assert cell._level == 1
    bar = menu._area.verticalScrollBar()
    for pos in (menu._step, 3 * menu._step, bar.maximum(), 0):
        bar.setValue(pos)
        QApplication.processEvents()
        hit = menu.childAt(menu.mapFromGlobal(point))
        assert hit in menu._cells
        assert [c for c in menu._cells if c._level] == [hit]
    menu.close()


def test_right_release_outside_original_or_clipped_button_cancels_context(anchor, qtbot, monkeypatch):
    contexts = []
    menu = _PluginGridMenu(anchor, _plugins(121), lambda _: None, lambda: None, max_height=370)
    monkeypatch.setattr(menu, "_show_cell_context", lambda _, key, pos: contexts.append(key))
    menu.popup(QPoint(10, 10))
    qtbot.waitExposed(menu)
    first = menu._cells[0]
    QTest.mousePress(first, Qt.RightButton)
    QTest.mouseRelease(first, Qt.RightButton, pos=QPoint(first.width() + 4, 10))
    assert not contexts
    QTest.mousePress(first, Qt.RightButton)
    menu._area.verticalScrollBar().setValue(menu._step)
    assert first.entry is menu._entries[0] and first.visibleRegion().isEmpty()
    QTest.mouseRelease(first, Qt.RightButton)
    assert not contexts and menu.isVisible()
    QTest.mouseClick(menu._cells[3], Qt.RightButton)
    assert contexts == [menu._entries[3].key]
    menu.close()


@pytest.mark.parametrize("kind", ["page", "plugin"])
@pytest.mark.parametrize("confirm", [Qt.Key_Return, Qt.Key_Space])
def test_scroll_away_from_keyboard_target_requires_new_visible_choice(anchor, qtbot, kind, confirm):
    picked = []
    if kind == "page":
        menu = _PageGridMenu(anchor, _pages(107), 0, picked.append, lambda _: None, host_width=350)
    else:
        menu = _PluginGridMenu(anchor, _plugins(107), picked.append, lambda: None, max_height=370)
    menu.popup(QPoint(10, 10))
    qtbot.waitExposed(menu)
    bar = menu._area.verticalScrollBar()
    for pos in (bar.maximum(), menu._step):
        QTest.keyClick(menu, Qt.Key_Home)
        bar.setValue(pos)
        QTest.keyClick(menu, confirm)
        assert not picked and menu.isVisible()
        QTest.keyClick(menu, Qt.Key_Right)
        assert bar.value() == pos
        expected = pos // menu._step * menu._cols
        focused = [cell for cell in menu._cells if cell.keyboard]
        assert len(focused) == 1 and focused[0].entry is menu._entries[expected]
        assert focused[0].visibleRegion().contains(focused[0].rect().center())
    QTest.keyClick(menu, Qt.Key_End)
    bar.setValue(0)
    QTest.keyClick(menu, Qt.Key_Up)
    assert bar.value() == 0
    QTest.keyClick(menu, confirm)
    assert picked == [menu._entries[menu._visible_rows * menu._cols - 1].key]
