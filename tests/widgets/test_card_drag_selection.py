"""助手长回复的跨屏拖选。只向离屏控件投递 Qt 事件。"""

from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt5.QtGui import QMouseEvent, QWheelEvent
from PyQt5.QtWidgets import QApplication, QScrollArea, QVBoxLayout, QWidget

from app.utils.scroll_tuning import install_fast_wheel
from app.widgets.message_card import MessageCard
from app.widgets.servo_view import servo_host_path


@pytest.fixture
def reply(qtbot):
    if servo_host_path() is None:
        pytest.skip("需要构建 drifox-servo-host")
    area = QScrollArea()
    qtbot.addWidget(area)
    area.resize(640, 400)
    area.setWidgetResizable(True)
    install_fast_wheel(area, native_scrollbar=True, smooth_ms=0)
    container = QWidget()
    layout = QVBoxLayout(container)
    area.setWidget(container)
    card = MessageCard(role="assistant", model_name="test", animate_entry=False)
    layout.addWidget(card)
    area.show()
    card.ensure_rendered()
    view = card.viewer
    qtbot.waitUntil(lambda: view._is_js_ready, timeout=15000)
    view._run_js_sync("""(() => {
        const content = document.querySelector('#content-placeholder');
        content.style.background = '#eef6fa';
        content.innerHTML = Array.from({length: 200}, (_, i) =>
            '<div style="height:24px;line-height:24px">Row ' + i + ' some text to select and scroll</div>').join('');
        reportHeight();
    })()""")
    qtbot.waitUntil(lambda: card.height() >= 4800 and view.height() >= 4800)

    # 上报布局高度时，Servo 可能还没提交包含文字的画面。
    def rendered():
        frame = view._image
        if frame.isNull():
            return False
        return frame.pixelColor(frame.width() // 2, frame.height() // 2).name() == "#eef6fa"

    qtbot.waitUntil(rendered)
    original = card._parent
    card._parent = SimpleNamespace(chat_scroll_area=area)
    try:
        yield view, area
    finally:
        card._parent = original
        card.cleanup()


def mouse(view, area, kind, point):
    local = QPointF(view.mapFrom(area.viewport(), point))
    screen = QPointF(area.viewport().mapToGlobal(point))
    button = Qt.NoButton if kind == QEvent.MouseMove else Qt.LeftButton
    buttons = Qt.NoButton if kind == QEvent.MouseButtonRelease else Qt.LeftButton
    QApplication.sendEvent(view, QMouseEvent(kind, local, screen, button, buttons, Qt.NoModifier))


def wheel(view, area, point, dy):
    local = QPointF(view.mapFrom(area.viewport(), point))
    screen = QPointF(area.viewport().mapToGlobal(point))
    event = QWheelEvent(local, screen, QPoint(), QPoint(0, dy), Qt.LeftButton, Qt.NoModifier, Qt.NoScrollPhase, False)
    QApplication.sendEvent(view, event)


def test_wheel_extends_selection_under_stationary_pointer(reply, qtbot):
    view, area = reply
    point = QPoint(120, 170)
    mouse(view, area, QEvent.MouseButtonPress, QPoint(90, 95))
    mouse(view, area, QEvent.MouseMove, point)
    qtbot.waitUntil(lambda: bool(view.page().selectedText()))
    initial = view.page().selectedText()
    for _ in range(12):
        wheel(view, area, point, -120)
    assert area.verticalScrollBar().value() > area.height()
    qtbot.waitUntil(lambda: "Row 40 " in view.page().selectedText())
    assert view.page().selectedText().startswith(initial)
    assert view._paint_y > 0
    for _ in range(12):
        wheel(view, area, point, 120)
    qtbot.waitUntil(lambda: view.page().selectedText() == initial)
    mouse(view, area, QEvent.MouseButtonRelease, point)


@pytest.mark.parametrize("direction", [-1, 1])
def test_selection_autoscrolls_at_both_viewport_edges(reply, qtbot, direction):
    view, area = reply
    bar = area.verticalScrollBar()
    bar.setValue(1400)
    qtbot.waitUntil(lambda: view._paint_y > 0 and view._band_pending is None)
    initial = bar.value()
    height = area.viewport().height()
    edge = QPoint(145, 2 if direction < 0 else height - 3)
    mouse(view, area, QEvent.MouseButtonPress, QPoint(90, height // 2))
    mouse(view, area, QEvent.MouseMove, edge)
    qtbot.waitUntil(lambda: direction * (bar.value() - initial) > height, timeout=4000)
    qtbot.waitUntil(lambda: len(view.page().selectedText()) > 700)

    # 移回视口中间后应停下。再次到边缘可接着选，松键立即结束。
    mouse(view, area, QEvent.MouseMove, QPoint(145, height // 2))
    stopped = bar.value()
    qtbot.wait(100)
    assert bar.value() == stopped
    mouse(view, area, QEvent.MouseMove, edge)
    qtbot.waitUntil(lambda: direction * (bar.value() - stopped) > 0)
    mouse(view, area, QEvent.MouseButtonRelease, edge)
    stopped = bar.value()
    qtbot.wait(100)
    assert bar.value() == stopped


def test_drag_outside_viewport_stops_on_deactivation(reply, qtbot):
    view, area = reply
    bar = area.verticalScrollBar()
    mouse(view, area, QEvent.MouseButtonPress, QPoint(85, 120))
    mouse(view, area, QEvent.MouseMove, QPoint(150, area.height() + 80))
    qtbot.waitUntil(lambda: bar.value() > 0 and bool(view.page().selectedText()))
    QApplication.sendEvent(view, QEvent(QEvent.WindowDeactivate))
    stopped = bar.value()
    qtbot.wait(100)
    assert bar.value() == stopped


def test_press_then_trackpad_scroll_keeps_original_anchor(reply, qtbot):
    view, area = reply
    point = QPoint(125, 125)
    mouse(view, area, QEvent.MouseButtonPress, point)
    # 首次滚动直接起选，随后一次滚过多个绘制带，全程不移动鼠标。
    for delta in (-100, -900):
        local = QPointF(view.mapFrom(area.viewport(), point))
        screen = QPointF(area.viewport().mapToGlobal(point))
        event = QWheelEvent(
            local, screen, QPoint(0, delta), QPoint(), Qt.LeftButton, Qt.NoModifier, Qt.ScrollUpdate, False
        )
        QApplication.sendEvent(view, event)
        if delta == -100:
            qtbot.waitUntil(lambda: "Row 4 " in view.page().selectedText())
    mouse(view, area, QEvent.MouseButtonRelease, point)
    qtbot.waitUntil(lambda: "Row 36 " in view.page().selectedText())
    assert "Row 4 " in view.page().selectedText()
