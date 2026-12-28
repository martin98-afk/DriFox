"""Servo 单选下拉框的 Qt 事件守卫，仅创建弹窗时加载。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from PyQt5 import sip
from PyQt5.QtCore import QCoreApplication, QEvent, QObject, Qt

if TYPE_CHECKING:
    from .servo_view import ServoView


class _SelectPopupFilter(QObject):
    """非模态单选下拉的关闭守卫（外部点击、Esc、切换另一下拉时关闭并回执取消）。

    macOS 上 ``QDialog.open()`` 会把 ``Qt.Popup`` 转成窗口 Sheet 导致锁死在父窗口居中；
    改用非模态 ``dialog.show()`` 保持 ``Qt.Popup | Qt.FramelessWindowHint`` 后，需要补齐关闭回执，
    以清除 Servo 网页端 ``select:open`` 状态并归还键盘焦点。除 Esc 外不吞正常鼠标事件，
    让点击自然地落到下层控件（例如直接点击另一个下拉即可打开新下拉）。
    """

    def __init__(self, dialog, owner: "ServoView"):
        super().__init__(dialog)
        self._dialog = dialog
        self._owner = owner

    def detach(self) -> None:
        QCoreApplication.instance().removeEventFilter(self)

    def eventFilter(self, obj, ev) -> bool:
        t = ev.type()
        d = self._dialog
        if t == QEvent.MouseButtonPress:
            if not d.frameGeometry().contains(ev.globalPos()):
                if d.isVisible() and not sip.isdeleted(d):
                    d.reject()
            return False
        if t == QEvent.KeyPress and ev.key() == Qt.Key_Escape and not ev.isAutoRepeat():
            if d.isVisible() and not sip.isdeleted(d):
                d.reject()
            return True
        return False
