"""全局滚轮入口和边界回弹，使用有可见布局的 Qt 控件。"""

import pytest
from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtGui import QWheelEvent
from PyQt5.QtWidgets import QApplication, QListWidget, QPlainTextEdit, QScrollArea, QTextEdit, QWidget

from plugins.qt_frontend.utils import wheel_guard
from plugins.qt_frontend.utils.motion import Animations
from plugins.qt_frontend.utils.scroll_tuning import install_fast_wheel


def wheel(target, dy, phase=Qt.ScrollUpdate, *, mouse=False, modifiers=Qt.NoModifier):
    pos = target.rect().center()
    pixels, angle = (QPoint(), QPoint(0, dy)) if mouse else (QPoint(0, dy), QPoint())
    event = QWheelEvent(pos, target.mapToGlobal(pos), pixels, angle, Qt.NoButton, modifiers, phase, False)
    QApplication.sendEvent(target, event)


@pytest.fixture(autouse=True)
def enable(qapp, monkeypatch):
    wheel_guard.install_guard(qapp)
    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: True))


@pytest.fixture
def area(qtbot):
    scroll = QScrollArea()
    qtbot.addWidget(scroll)
    body = QWidget()
    body.setFixedSize(200, 1500)
    scroll.setWidget(body)
    scroll.resize(300, 240)
    scroll.show()
    qtbot.waitUntil(lambda: scroll.verticalScrollBar().maximum() > 0)
    return scroll


def test_lazy_first_wheel_then_nested_handoff(area, qtbot):
    view, body, bar = area.viewport(), area.widget(), area.verticalScrollBar()
    wheel(view, -24)
    assert bar.value() == 24
    inner = QTextEdit(body)
    inner.setGeometry(10, 40, 170, 120)
    inner.setPlainText("每一行\n" * 60)
    inner.show()
    inner_bar = inner.verticalScrollBar()
    qtbot.waitUntil(lambda: inner_bar.maximum() > 0)
    wheel(inner.viewport(), -32)
    assert inner_bar.value() == 32 and bar.value() == 24
    inner_bar.setValue(inner_bar.maximum())
    wheel(inner.viewport(), -34)
    assert bar.value() == 58
    inner_bar.setValue(0)
    bar.setValue(0)
    y = inner.viewport().y()
    wheel(inner.viewport(), 40)
    assert inner.viewport().y() == y and body.y() > 0
    wheel(inner.viewport(), 0, Qt.ScrollEnd)
    qtbot.waitUntil(lambda: body.y() == 0, timeout=500)


def test_pull_resistance_reverse_and_inertia(area, qtbot):
    install_fast_wheel(area)
    body, bar = area.widget(), area.verticalScrollBar()
    bar.setValue(bar.maximum())
    base = body.y()
    offsets = []
    for _ in range(4):
        wheel(area.viewport(), -40)
        offsets.append(base - body.y())
    assert 0 < offsets[0] < offsets[1] < offsets[2] < offsets[3] < 40
    assert offsets[3] - offsets[2] < offsets[1] - offsets[0]
    assert bar.value() == bar.maximum() == -base
    wheel(area.viewport(), 4)
    assert body.y() == base - offsets[-1] + 4
    wheel(area.viewport(), offsets[-1] + 6)
    assert body.y() == base + 10 and bar.value() == bar.maximum() - 10
    wheel(area.viewport(), -10)
    wheel(area.viewport(), -80)
    for _ in range(20):
        wheel(area.viewport(), -12, Qt.ScrollMomentum)
        qtbot.wait(20)
    assert body.y() == base
    wheel(area.viewport(), 0, Qt.ScrollEnd)
    wheel(area.viewport(), -40)
    assert body.y() < base


def test_bottom_bounce_distance_is_reduced(area, qtbot):
    install_fast_wheel(area)
    body, bar = area.widget(), area.verticalScrollBar()
    height = area.viewport().height()
    bar.setValue(bar.maximum())
    base = body.y()
    limit = min(48, height * 0.1)
    offsets = []
    for _ in range(6):
        wheel(area.viewport(), -40)
        offsets.append(base - body.y())
    assert 0 < offsets[0] < offsets[2] < offsets[-1]
    assert offsets[-1] - offsets[-2] < offsets[1] - offsets[0]
    assert offsets[-1] < limit
    assert bar.value() == bar.maximum()
    wheel(area.viewport(), 0, Qt.ScrollEnd)
    qtbot.waitUntil(lambda: body.y() == base, timeout=600)


def test_tall_view_bottom_bounce_cap_and_notch(qtbot, monkeypatch):
    from plugins.qt_frontend.utils.scroll_elasticity import ScrollElasticity

    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: True))
    area = QScrollArea()
    qtbot.addWidget(area)
    body = QWidget()
    body.setFixedSize(200, 1500)
    area.setWidget(body)
    area.resize(320, 600)
    area.show()
    bar = area.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 0)
    install_fast_wheel(area)
    bar.setValue(bar.maximum())
    base = body.y()
    wheel(area.viewport(), -40)
    motion = area._drifox_fast_wheel_filter._elastic
    assert 5 < base - body.y() < 12
    motion.release()
    qtbot.waitUntil(lambda: motion._offset == 0.0, timeout=600)
    base = body.y()
    motion.pull(Qt.NoScrollPhase, -120, False, area.viewport().height())
    qtbot.wait(75)
    notch_offset = base - body.y()
    assert 6 < notch_offset < 13
    motion.release()
    qtbot.waitUntil(lambda: motion._offset == 0.0, timeout=600)
    assert body.y() == base

    # 即使连续猛推，拉伸也不会越过新上限。
    for _ in range(15):
        wheel(area.viewport(), -120)
        qtbot.wait(15)
    assert 36 < base - body.y() <= 48
    wheel(area.viewport(), 0, Qt.ScrollEnd, mouse=False)
    qtbot.waitUntil(lambda: body.y() == base, timeout=600)


def test_notch_over_bar_and_programmatic_change(area, qtbot):
    bar, body = area.verticalScrollBar(), area.widget()
    bar.setValue(bar.maximum())
    end = body.y()
    wheel(bar, -120, Qt.NoScrollPhase, mouse=True)
    qtbot.waitUntil(lambda: body.y() < end)
    qtbot.waitUntil(lambda: body.y() == end)
    wheel(area.viewport(), -80)
    assert body.y() < end
    bar.setValue(100)
    qtbot.wait(400)
    assert body.y() == -100
    bar.setValue(0)
    wheel(area.viewport(), 80)
    assert body.y() > 0
    area.hide()
    assert body.y() == 0


@pytest.mark.parametrize("kind", [QListWidget, QTextEdit, QPlainTextEdit])
def test_scrollable_views_restore_viewport(kind, qtbot):
    area = kind()
    qtbot.addWidget(area)
    if kind is QListWidget:
        area.addItems([str(i) for i in range(120)])
    else:
        area.setPlainText("abc\n" * 120)
    area.resize(300, 180)
    area.show()
    bar, view = area.verticalScrollBar(), area.viewport()
    qtbot.waitUntil(lambda: bar.maximum() > 50)
    origin = view.geometry()
    if kind is QPlainTextEdit:
        height = area.fontMetrics().lineSpacing()
        wheel(view, -height + 1)
        assert bar.value() == 0
        wheel(view, -1)
        assert bar.value() == 1
    else:
        wheel(view, -16)
        assert bar.value() == 16
    bar.setValue(bar.maximum())
    wheel(view, -70)
    assert view.y() < origin.y() and bar.value() == bar.maximum()
    wheel(view, 0, Qt.ScrollEnd)
    qtbot.waitUntil(lambda: view.geometry() == origin)
    assert bar.value() == bar.maximum()


def test_no_stretch_when_disabled_or_using_custom_controls(area, qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: False))
    wheel(area.viewport(), 50)
    assert area.widget().y() == 0
    wheel(area.viewport(), -33)
    assert area.verticalScrollBar().value() == 33

    class ZoomArea(QScrollArea):
        received = 0

        def wheelEvent(self, event):
            self.received += 1
            event.accept()

    zoom = ZoomArea()
    qtbot.addWidget(zoom)
    zoom.setWidget(QWidget())
    zoom.widget().setFixedSize(80, 1200)
    zoom.show()
    wheel(zoom.viewport(), -32)
    assert zoom.received == 1 and zoom.verticalScrollBar().value() == 0


def test_close_table_while_pulled(qapp, qtbot):
    """表头位置稳定，行号与内容对齐，关闭时不能访问已销毁的滚动区。"""
    from PyQt5 import sip
    from PyQt5.QtWidgets import QTableWidget

    table = QTableWidget(200, 1)
    table.resize(360, 240)
    table.show()
    qtbot.wait(30)
    header = table.verticalHeader().viewport()
    view = table.viewport()
    initial = view.y(), header.y(), table.horizontalHeader().y()
    bar = table.verticalScrollBar()
    bar.setValue(bar.maximum())
    wheel(view, -75)
    qtbot.wait(35)
    assert view.y() - initial[0] == header.y() - initial[1] < 0
    assert table.horizontalHeader().y() == initial[2]
    sip.delete(table)
    qapp.processEvents()
