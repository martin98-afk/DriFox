"""Windows 本地网页卡片的标题栏手势。"""

import sys

from PyQt5 import sip
from PyQt5.QtCore import QEvent, QObject, Qt, QTimer
from PyQt5.QtWidgets import QApplication

# WebUI 标准标题行自动接入，自定义布局显式标记。命中子元素时也要避开按钮、搜索框等。
_HIT_TEST = """
((x, y) => {
    const node = document.elementFromPoint(x, y);
    return !!node?.closest('.app-head, [data-drifox-titlebar]') &&
        !node.closest('button, input, textarea, select, a, label, [contenteditable], [tabindex], ' +
                      '[role="button"], [role="tab"], .btn, .search, [data-drifox-no-drag]');
})
"""


def install_web_title_bar(view):
    if sys.platform == "win32":
        view.installEventFilter(_WebTitleBarFilter(view))


class _WebTitleBarFilter(QObject):
    """Servo 会接收全部鼠标事件，在转发前按按下点查询 DOM，沿用 Qt 的双击与拖动阈值。"""

    def __init__(self, view):
        super().__init__(view)
        self._reset()
        view.loadStarted.connect(self._reset)

    def _reset(self):
        self._press = None
        self._hit = False
        self._move = None

    def eventFilter(self, view, event):
        kind = event.type()
        if kind in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick):
            self._reset()
            if event.button() == Qt.LeftButton and hasattr(view.window(), "titleBar"):
                self._check_title(view, event, kind == QEvent.MouseButtonDblClick)
        elif kind == QEvent.MouseMove and self._press is not None:
            if not event.buttons() & Qt.LeftButton:
                self._reset()
            elif (event.globalPos() - self._press).manhattanLength() >= QApplication.startDragDistance():
                self._move = event.globalPos()
                if self._hit:
                    self._start_move(view)
                    return True
        elif kind in (QEvent.MouseButtonRelease, QEvent.Hide, QEvent.UngrabMouse, QEvent.WindowDeactivate):
            self._reset()
        return False

    def _check_title(self, view, event, double):
        bar = view.window().titleBar
        press = event.globalPos()
        if not double:
            self._press = press
        point = event.localPos() / view._page_zoom
        url = view.url()

        def resolved(hit):
            if sip.isdeleted(view) or not view.isVisible() or view.url() != url:
                return
            if getattr(view.window(), "titleBar", None) is not bar or view.window().isFullScreen():
                return
            if double:
                if hit is True:
                    bar._toggle_max_state()
            elif self._press is press:
                if hit is not True:
                    self._reset()
                else:
                    self._hit = True
                    if self._move is not None:
                        self._start_move(view)

        # 系统移动会进入 Windows 模态循环，先退出 Servo 进程的消息读取栈。
        view.runJavaScript(f"{_HIT_TEST}({point.x()}, {point.y()})", lambda hit: QTimer.singleShot(0, lambda: resolved(hit)))

    def _start_move(self, view):
        pos = self._move
        self._reset()
        # Windows 接管后松键不一定再派给 Qt，先结束 Servo 的按下状态。
        view._send_pointer("button", view.mapFromGlobal(pos), button=0, down=False, clamp_drag=True)
        view.window().titleBar._start_system_move(pos)
