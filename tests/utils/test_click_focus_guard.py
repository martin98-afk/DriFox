# -*- coding: utf-8 -*-
"""按钮点击夺焦守卫单测：点出来的焦点环不再出现

## 用户可见现象
浅色主题下点过的按钮留一圈浅蓝描边（用户截图里项目托盘「DriFox」的方角矩形）。

## 根因
``QPushButton`` 默认 ``StrongFocus``（含 ``ClickFocus``），鼠标按下即夺键盘焦点；
带 QSS 的按钮由 ``QStyleSheetStyle`` 画 ``PE_FrameFocusRect``（不受 border-radius
约束）+ ``:focus`` 描边。二次复发点：2026-11-15 标题栏、2026-11-29 项目托盘。

## 修法（本测试的断言基准）
**不剥 focusPolicy**：macOS 实测只有 ``StrongFocus(11)`` / ``WheelFocus(15)``
能被 Tab 命中，剥掉 ClickFocus 后 policy=1/3/9/13 的按钮全部退出 Tab 链。
改为 ``FocusIn`` 时按 reason 释放焦点（见 ``plugins/qt_frontend/utils/click_focus_guard.py``）。

## 为什么用 window fixture
Qt 里 ``setFocus()`` 只在所属窗口是活动窗口时生效；裸 ``QWidget()`` 永远
拿不到焦点，断言全假失败。故统一 show + activateWindow。

覆盖：
- 鼠标夺焦 → 焦点被释放
- 弹层关闭回填（PopupFocusReason）→ 焦点被释放
- Tab / 程序显式 setFocus → 焦点保留
- 复选框/单选框不是守卫目标（它们靠焦点改值）
- 重复安装幂等
"""
import pytest
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QFocusEvent
from PyQt5.QtWidgets import (
    QApplication,
    QCheckBox,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from plugins.qt_frontend.utils import click_focus_guard
from plugins.qt_frontend.utils.click_focus_guard import _COMMAND_BUTTONS, _DROP_REASONS


@pytest.fixture()
def window(qapp):
    """活动窗口 + 已装守卫（用例结束后卸载过滤器，避免污染后续用例）。"""
    click_focus_guard.install_guard(qapp)
    host = QWidget()
    host.setLayout(QVBoxLayout())
    host.resize(320, 240)
    host.show()
    host.raise_()
    host.activateWindow()
    QApplication.processEvents()
    yield host
    host.close()
    host.deleteLater()
    QApplication.processEvents()


def _add(host, widget):
    host.layout().addWidget(widget)
    widget.show()
    QApplication.processEvents()
    return widget


def _send_focus_in(widget, reason):
    """投递 FocusIn，绕开平台差异（QTest 鼠标点击在 cocoa/offscreen 表现不一）。"""
    QApplication.sendEvent(widget, QFocusEvent(QEvent.FocusIn, reason))


def test_mouse_focus_is_dropped(window):
    btn = _add(window, QPushButton("DriFox"))
    btn.setFocus(Qt.OtherFocusReason)
    QApplication.processEvents()
    assert btn.hasFocus()

    _send_focus_in(btn, Qt.MouseFocusReason)
    assert not btn.hasFocus(), "鼠标夺焦后不应留下焦点（否则画出焦点环）"


def test_popup_focus_is_dropped(window):
    """项目托盘的复发路径：点开菜单 → 关闭 → Qt 把焦点还给 handle。"""
    btn = _add(window, QPushButton("DriFox"))
    btn.setFocus(Qt.OtherFocusReason)
    QApplication.processEvents()
    assert btn.hasFocus()

    _send_focus_in(btn, Qt.PopupFocusReason)
    assert not btn.hasFocus()


def test_keyboard_focus_is_kept(window):
    btn = _add(window, QPushButton("DriFox"))
    for reason in (Qt.TabFocusReason, Qt.BacktabFocusReason, Qt.OtherFocusReason,
                   Qt.ActiveWindowFocusReason):
        btn.clearFocus()
        btn.setFocus(reason)
        QApplication.processEvents()
        _send_focus_in(btn, reason)
        assert btn.hasFocus(), f"{reason} 应保留焦点（键盘可达性）"


def test_tool_button_is_guarded(window):
    btn = _add(window, QToolButton())
    btn.setFocus(Qt.OtherFocusReason)
    QApplication.processEvents()
    assert btn.hasFocus()
    _send_focus_in(btn, Qt.MouseFocusReason)
    assert not btn.hasFocus()


def test_state_controls_are_not_targets():
    """复选框/单选框靠焦点改值，必须在守卫目标之外。"""
    for cls in (QCheckBox, QRadioButton):
        assert not issubclass(cls, _COMMAND_BUTTONS)
    assert QPushButton in _COMMAND_BUTTONS
    assert QToolButton in _COMMAND_BUTTONS


def test_line_edit_keeps_strong_focus(window):
    """输入控件的焦点策略不受影响（含 ClickFocus，否则点输入框不入焦）。"""
    edit = _add(window, QLineEdit())
    assert edit.focusPolicy() == Qt.StrongFocus
    assert edit.focusPolicy() & Qt.ClickFocus


def test_drop_reasons_whitelist():
    """reason 白名单只含 Mouse / Popup，其余一律放行。"""
    assert Qt.MouseFocusReason in _DROP_REASONS
    assert Qt.PopupFocusReason in _DROP_REASONS
    for kept in (Qt.TabFocusReason, Qt.BacktabFocusReason, Qt.OtherFocusReason,
                 Qt.ActiveWindowFocusReason):
        assert kept not in _DROP_REASONS


def test_install_is_idempotent(qapp):
    first = click_focus_guard.install_guard(qapp)
    guard = qapp._drifox_click_focus_guard
    click_focus_guard.install_guard(qapp)
    assert first is None
    assert qapp._drifox_click_focus_guard is guard, "重复 install 不得叠加过滤器"
