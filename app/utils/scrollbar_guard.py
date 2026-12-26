"""过滤 Qt 输入事件包装与 Resize 类型错位的事件。"""

from PyQt5.QtCore import QEvent, QObject
from PyQt5.QtGui import QInputEvent
from PyQt5.QtWidgets import QApplication

from app.utils.ui_event_guard import install_event_guard


class _ResizeTypeGuard(QObject):
    """应用级守卫：吞掉「type=Resize 但包装是输入事件」的错位事件。

    判据用 ``QInputEvent`` 而非「非 QResizeEvent」：后者会把
    ``QEvent(QEvent.Resize)`` 这种合法替身（宿主自建、单测里常见）一并
    吞掉（实测误伤 tests/widgets/test_welcome_card_tab_bar.py）。输入事件
    的 type 字段不可能是 Resize——出现即错位，判据精确且零误伤。
    """

    def eventFilter(self, obj, e):  # noqa: N802 - Qt 回调
        # 应用级过滤器每个事件都会过一遍，快路径先做整型比较再判包装类型
        if e.type() == QEvent.Resize and isinstance(e, QInputEvent):
            return True
        return False


def install_guard() -> None:
    app = QApplication.instance()
    if app is not None and getattr(app, "_drifox_resize_guard", None) is None:
        guard = _ResizeTypeGuard(app)
        install_event_guard(app, QEvent.Resize, guard)
        app._drifox_resize_guard = guard  # 挂引用，防 GC 后过滤器失效
