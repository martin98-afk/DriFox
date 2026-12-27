"""仅在助手正文按下左键期间，接收当前 Cocoa 窗口的纵向滚轮。"""

import weakref

from loguru import logger
from PyQt5 import sip
from PyQt5.QtCore import QPoint, QPointF, Qt
from PyQt5.QtGui import QWheelEvent


def _forward_wheel(view, event, window_number, command_mask):
    if view is None or sip.isdeleted(view) or view._selection_area is None:
        return event
    if event.windowNumber() != window_number or event.modifierFlags() & command_mask:
        return event
    dy = event.scrollingDeltaY()
    if not dy:
        return event

    # Cocoa 的离散滚轮同时给出行数和角度。用整格步长，避免把极小的行数当作像素。
    precise = event.hasPreciseScrollingDeltas()
    pixel = QPoint(0, round(dy)) if precise else QPoint()
    if precise and pixel.isNull():
        return event
    angle = QPoint() if precise else QPoint(0, 120 if dy > 0 else -120)
    pos = view._selection_pos
    screen = view._selection_area.viewport().mapToGlobal(pos)
    wheel = QWheelEvent(
        QPointF(pos), QPointF(screen), pixel, angle, Qt.LeftButton, Qt.NoModifier, Qt.NoScrollPhase, False
    )
    view._manual_selection_wheel(wheel)
    return None  # 已转交聊天区，不能让 Qt 再滚一次。


def monitor_selection_wheel(view, window):
    """只订阅当前应用的滚轮。没有 AppKit 时由 QWindow 过滤器接管。"""
    try:
        from AppKit import NSEvent, NSEventMaskScrollWheel, NSEventModifierFlagCommand
        from qframelesswindow.utils.mac_utils import getNSWindow

        number = getNSWindow(window.winId()).windowNumber()
        ref = weakref.ref(view)

        def handle(event):
            try:
                return _forward_wheel(ref(), event, number, NSEventModifierFlagCommand)
            except Exception:
                logger.exception("拖选滚轮转发失败，交还 Qt")
                return event

        token = NSEvent.addLocalMonitorForEventsMatchingMask_handler_(NSEventMaskScrollWheel, handle)
    except Exception as exc:
        logger.debug("无法接收 Cocoa 拖选滚轮，沿用 Qt 窗口事件 {}", exc)
        return None

    def remove():
        NSEvent.removeMonitor_(token)

    return remove
