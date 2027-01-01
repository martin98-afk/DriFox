"""本地网页卡片的标题栏手势。嵌套页面由各自的 WebView 显式启用。"""

import sys

from PyQt5 import sip
from PyQt5.QtCore import QEvent, QObject, QPoint, Qt, QTimer
from PyQt5.QtWidgets import QApplication

# WebUI 标准标题行自动接入，自定义布局显式标记。命中子元素时也要避开按钮、搜索框等。
_HIT_TEST = """
((x, y) => {
    let node = document.elementFromPoint(x, y);
    for (let depth = 0; depth < 8 && node?.shadowRoot?.elementFromPoint; depth++) {
        const child = node.shadowRoot.elementFromPoint(x, y);
        if (!child || child === node) break;
        node = child;
    }
    if (!node?.closest('.app-head, [data-drifox-titlebar]') || node.closest('[data-drifox-no-drag]')) return false;
    const control = node.closest('button, input, textarea, select, a, label, [contenteditable], [tabindex], ' +
                                 '[role="button"], [role="tab"], .btn, .search');
    return !control || control.hasAttribute('data-drifox-drag-title');
})
"""


def install_web_title_bar(view, *, local_header=False):
    if sys.platform == "win32" or local_header:
        view.installEventFilter(_WebTitleBarFilter(view, local_header=local_header))


class _WebTitleBarFilter(QObject):
    """Servo 会接收全部鼠标事件，在转发前按按下点查询 DOM，沿用 Qt 的双击与拖动阈值。"""

    def __init__(self, view, *, local_header=False):
        super().__init__(view)
        self._local_header = local_header
        self._reset()
        view.loadStarted.connect(self._reset)

    def _reset(self):
        self._press = None
        self._hit = False
        self._move = None
        self._origin = None

    def eventFilter(self, a0, a1):
        if a0 is None or a1 is None:
            return False
        return self._handle_event(a0, a1)

    def _handle_event(self, view, event):
        kind = event.type()
        if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            self._reset()
            if self._local_header and event.localPos().y() > 112 * view._page_zoom:
                return False
            if (
                event.button() == Qt.MouseButton.LeftButton
                and hasattr(view.window(), "titleBar")
                and not view.window().isFullScreen()
            ):
                self._check_title(view, event, kind == QEvent.Type.MouseButtonDblClick)
        elif kind == QEvent.Type.MouseMove and self._press is not None:
            if not event.buttons() & Qt.MouseButton.LeftButton:
                self._reset()
            elif self._origin is not None:
                view.window().move(self._origin + (event.globalPos() - self._press))
                return True
            elif (event.globalPos() - self._press).manhattanLength() >= QApplication.startDragDistance():
                self._move = event.globalPos()
                if self._hit:
                    self._start_move(view)
                    return True
        elif kind in (
            QEvent.Type.MouseButtonRelease,
            QEvent.Type.Hide,
            QEvent.Type.UngrabMouse,
            QEvent.Type.WindowDeactivate,
        ):
            dragging = self._origin is not None
            self._reset()
            return dragging and kind == QEvent.Type.MouseButtonRelease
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
        view.runJavaScript(
            f"{_HIT_TEST}({point.x()}, {point.y()})", lambda hit: QTimer.singleShot(0, lambda: resolved(hit))
        )

    def _start_move(self, view):
        pos = self._move
        if pos is None or self._press is None:
            return
        # 原生标题手势接管时取消网页按下。拖标题名字后松手不应再触发它的单击。
        point = QPoint(-1, -1) if self._local_header else view.mapFromGlobal(pos)
        view._send_pointer("button", point, button=0, down=False, clamp_drag=not self._local_header)
        window = view.window()
        if sys.platform == "darwin" and not window.isMaximized() and not window.isFullScreen():
            # DOM 回调时发起按下的 Cocoa 事件已经返回。用全局位移跟随，避免窗口移动后局部坐标反跳。
            self._origin = window.pos()
            window.move(self._origin + (pos - self._press))
            return
        self._reset()
        window.titleBar._start_system_move(pos)
