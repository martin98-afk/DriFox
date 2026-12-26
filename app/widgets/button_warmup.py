"""短暂停留或按下按钮时准备重型面板，略过鼠标扫过的按钮。"""

from collections.abc import Callable

from loguru import logger
from PyQt5.QtCore import QEvent, Qt, QTimer
from PyQt5.QtWidgets import QAbstractButton


class ButtonWarmup(QTimer):
    def __init__(self, button: QAbstractButton, prepare: Callable[[], None]):
        super().__init__(button)
        self.setSingleShot(True)
        self._prepare = prepare
        self.timeout.connect(self._run)
        button.installEventFilter(self)

    def eventFilter(self, button, event):
        kind = event.type()
        if kind == QEvent.Enter:
            self.start(55)
        elif kind == QEvent.MouseButtonPress or (
            kind == QEvent.FocusIn and event.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason)
        ):
            self.start(0)
        elif kind in (QEvent.Leave, QEvent.Hide, QEvent.FocusOut, QEvent.MouseButtonRelease):
            self.stop()
        return False

    def _run(self):
        button = self.parent()
        if not button.isVisible() or not button.isEnabled():
            return
        from app.utils import window_drag_state

        if window_drag_state.any_window_dragging:
            return
        try:
            self._prepare()
        except Exception:
            logger.exception("按钮预热失败，点击时重试")
