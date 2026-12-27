"""助手长回复的跨屏拖选。只向离屏控件投递 Qt 事件。"""

from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt5.QtGui import QMouseEvent, QWheelEvent
from PyQt5.QtWidgets import QApplication, QScrollArea, QVBoxLayout, QWidget

from plugins.qt_frontend.utils.scroll_tuning import install_fast_wheel
from plugins.qt_frontend.widgets.message_card import MessageCard
from plugins.qt_frontend.widgets.servo_view import servo_host_path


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
    # 按在第 3 行（从 0 开始）中间，第 4 行应完整入选。卡片边距会随主题变化。
    row_y = view._run_js_sync("document.querySelector('#content-placeholder').children[3].getBoundingClientRect().top")
    point = view.mapTo(area.viewport(), QPoint(104, round(row_y) + 12))
    mouse(view, area, QEvent.MouseButtonPress, point)
    # 首次滚动直接起选，随后一次滚过多个绘制带，全程不移动鼠标。
    initial = ""
    for delta in (-100, -900):
        local = QPointF(view.mapFrom(area.viewport(), point))
        screen = QPointF(area.viewport().mapToGlobal(point))
        event = QWheelEvent(
            local, screen, QPoint(0, delta), QPoint(), Qt.LeftButton, Qt.NoModifier, Qt.ScrollUpdate, False
        )
        QApplication.sendEvent(view, event)
        if delta == -100:
            qtbot.waitUntil(lambda: "Row 4 " in view.page().selectedText())
            initial = view.page().selectedText()
    mouse(view, area, QEvent.MouseButtonRelease, point)
    qtbot.waitUntil(lambda: "Row 36 " in view.page().selectedText())
    assert initial and view.page().selectedText().startswith(initial)
    assert "Row 4 " in view.page().selectedText()


def test_window_wheel_during_drag_precedes_child_dispatch(reply, qtbot):
    view, area = reply
    point = QPoint(125, 150)
    mouse(view, area, QEvent.MouseButtonPress, QPoint(90, 95))
    mouse(view, area, QEvent.MouseMove, point)
    qtbot.waitUntil(lambda: bool(view.page().selectedText()))
    initial = view.page().selectedText()

    # 左键仍被正文抓取，但滚轮按窗口命中测试会投给指针下方的浮层。
    class Overlay(QWidget):
        received = 0

        def wheelEvent(self, event):
            self.received += 1
            event.accept()

    overlay = Overlay(area.viewport())
    overlay.setGeometry(110, 140, 50, 30)
    overlay.show()
    window = area.windowHandle()
    screen = area.viewport().mapToGlobal(point)

    def send_wheel():
        event = QWheelEvent(
            QPointF(window.mapFromGlobal(screen)),
            QPointF(screen),
            QPoint(),
            QPoint(0, -120),
            Qt.NoButton,
            Qt.NoModifier,
            Qt.NoScrollPhase,
            False,
        )
        QApplication.sendEvent(window, event)

    send_wheel()
    assert area.verticalScrollBar().value() > 0
    assert overlay.received == 0
    qtbot.waitUntil(lambda: len(view.page().selectedText()) > len(initial))
    mouse(view, area, QEvent.MouseButtonRelease, point)
    stopped = area.verticalScrollBar().value()
    send_wheel()
    assert area.verticalScrollBar().value() == stopped
    assert overlay.received == 1


def test_cocoa_selection_wheel_is_local_and_consumed_once(reply, qtbot):
    from plugins.qt_frontend.widgets.mac_selection_wheel import _forward_wheel

    view, area = reply
    bar = area.verticalScrollBar()
    pos = QPoint(125, 150)
    mouse(view, area, QEvent.MouseButtonPress, QPoint(90, 95))
    mouse(view, area, QEvent.MouseMove, pos)
    qtbot.waitUntil(lambda: bool(view.page().selectedText()))
    initial = view.page().selectedText()
    event = SimpleNamespace(
        windowNumber=lambda: 42,
        modifierFlags=lambda: 0,
        scrollingDeltaY=lambda: -0.1,
        hasPreciseScrollingDeltas=lambda: False,
    )
    assert _forward_wheel(view, event, 43, 1) is event
    assert bar.value() == 0
    assert _forward_wheel(view, event, 42, 1) is None
    assert bar.value() > 20
    qtbot.waitUntil(lambda: len(view.page().selectedText()) > len(initial))
    stopped = bar.value()
    event.hasPreciseScrollingDeltas = lambda: True
    event.scrollingDeltaY = lambda: 15
    assert _forward_wheel(view, event, 42, 1) is None
    assert bar.value() == stopped - 15
    mouse(view, area, QEvent.MouseButtonRelease, pos)
    assert _forward_wheel(view, event, 42, 1) is event
    assert bar.value() == stopped - 15


def test_reverse_wheel_pauses_edge_scroll(reply, qtbot):
    view, area = reply
    bar = area.verticalScrollBar()
    point = QPoint(120, area.viewport().height() - 2)
    mouse(view, area, QEvent.MouseButtonPress, QPoint(90, 95))
    mouse(view, area, QEvent.MouseMove, point)
    qtbot.waitUntil(lambda: bar.value() > 200)
    before = bar.value()
    wheel(view, area, point, 120)
    stopped = bar.value()
    assert stopped < before
    qtbot.wait(100)
    assert bar.value() == stopped
    mouse(view, area, QEvent.MouseButtonRelease, point)


def test_cocoa_monitor_receives_native_wheel_and_detaches(reply, monkeypatch):
    # 用内存中的原生事件验证 AppKit 回调，不向系统投递事件或创建原生窗口。
    appkit = pytest.importorskip("AppKit")
    quartz = pytest.importorskip("Quartz")
    from qframelesswindow.utils import mac_utils

    from plugins.qt_frontend.widgets.mac_selection_wheel import monitor_selection_wheel

    raw = quartz.CGEventCreateScrollWheelEvent(None, quartz.kCGScrollEventUnitLine, 1, -1)
    event = appkit.NSEvent.eventWithCGEvent_(raw)
    owner = SimpleNamespace(windowNumber=event.windowNumber)
    monkeypatch.setattr(mac_utils, "getNSWindow", lambda _handle: owner)
    handlers = []

    def install(mask, handler):
        assert mask == appkit.NSEventMaskScrollWheel
        handlers.append(handler)
        return handler

    api = SimpleNamespace(addLocalMonitorForEventsMatchingMask_handler_=install, removeMonitor_=handlers.remove)
    monkeypatch.setattr(appkit, "NSEvent", api)
    view, area = reply
    point = QPoint(125, 150)
    mouse(view, area, QEvent.MouseButtonPress, point)
    view._remove_wheel_monitor = monitor_selection_wheel(view, area.windowHandle())
    assert len(handlers) == 1
    assert handlers[0](event) is None
    assert area.verticalScrollBar().value() > 0
    mouse(view, area, QEvent.MouseButtonRelease, point)
    assert not handlers
