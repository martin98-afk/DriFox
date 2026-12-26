"""页面与插件网格的键盘导航、连续关闭、右键与滚动复用。"""

from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QEvent, QPoint, Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QPushButton, QScrollArea, QToolButton, QWidget

from app.utils.motion import Animations
from app.utils.utils import get_icon
from app.widgets.custom_title_bar import _PageGridMenu
from app.widgets.tab_panel import _PluginGridMenu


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
            toolTip=lambda n=i: f"工作台 {n} · 很长的页面名称",
            _closable=i != 0,
        )
        for i in range(count)
    ]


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
