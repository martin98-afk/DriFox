"""应用级事件守卫。"""

from PyQt5.QtCore import QEvent, QPointF, QSize, Qt
from PyQt5.QtGui import QMouseEvent, QResizeEvent

from plugins.qt_frontend.utils import scrollbar_guard


def _confused(mock_cls=None):
    """造「包装是输入事件、type() 却返回 Resize」的错位事件替身。

    真机形态是悬垂 wrapper（Python 持有 QMouseEvent，C++ 对象销毁后内存
    被复用，wrapper 类型不变而 type() 读到 14），Python 侧无法原样构造，
    故用 MagicMock 指定 spec=QInputEvent 冒充包装类型，只验判据。
    """
    from unittest.mock import MagicMock

    from PyQt5.QtGui import QInputEvent

    ev = MagicMock(spec=mock_cls or QInputEvent)
    ev.type.return_value = QEvent.Resize
    return ev


def test_app_guard_swallows_confused_input_event(qapp):
    """错位输入事件（包装 QInputEvent + type=Resize）→ 拦下"""
    from plugins.qt_frontend.utils.scrollbar_guard import _ResizeTypeGuard

    guard = _ResizeTypeGuard(qapp)
    assert guard.eventFilter(None, _confused()) is True


def test_app_guard_passes_input_event_with_real_type(qapp):
    """正常鼠标事件（type 与包装一致）不被拦"""
    from plugins.qt_frontend.utils.scrollbar_guard import _ResizeTypeGuard

    guard = _ResizeTypeGuard(qapp)
    ev = QMouseEvent(QEvent.MouseButtonPress, QPointF(5, 5), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
    assert guard.eventFilter(None, ev) is False


def test_app_guard_passes_real_resize(qapp):
    """真 QResizeEvent 照常下发"""
    from plugins.qt_frontend.utils.scrollbar_guard import _ResizeTypeGuard

    guard = _ResizeTypeGuard(qapp)
    ev = QResizeEvent(QSize(200, 100), QSize(150, 80))
    assert guard.eventFilter(None, ev) is False


def test_app_guard_passes_plain_resize_substitute(qapp):
    """宿主/单测自建的纯 QEvent(Resize) 不被吞（判据只认输入事件包装）

    回归 tests/widgets/test_welcome_card_tab_bar.py::test_layout_change_reschedules_hover_sync
    """
    from plugins.qt_frontend.utils.scrollbar_guard import _ResizeTypeGuard

    guard = _ResizeTypeGuard(qapp)
    assert guard.eventFilter(None, QEvent(QEvent.Resize)) is False


def test_app_guard_installed_and_held(qapp):
    """install_guard 挂上应用级过滤器并持引用（防 GC 后失效），且幂等"""
    scrollbar_guard.install_guard()
    first = getattr(qapp, "_drifox_resize_guard", None)
    assert first is not None
    scrollbar_guard.install_guard()
    assert qapp._drifox_resize_guard is first
