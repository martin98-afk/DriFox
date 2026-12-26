# -*- coding: utf-8 -*-
"""按钮点击夺焦守卫：鼠标点出来的焦点环不再出现

## 症状与根因
浅色主题下点过的按钮留一圈浅蓝描边（用户截图里项目托盘「DriFox」的方角矩形）。
二次复发点：
- 2026-11-15 标题栏侧栏/工作台按钮（``custom_title_bar.py`` 逐控件
  ``setFocusPolicy(Qt.NoFocus)`` + QSS ``outline: none`` 临时压住）
- 2026-11-29 项目托盘 handle、工作台项目 chip 等「很多按钮」

逐控件补丁漏一个就复发。真正机制是 Qt 默认行为：

1. ``QPushButton`` 默认 ``StrongFocus``（含 ``ClickFocus``），鼠标按下即把
   键盘焦点抢到按钮。
2. 按钮带 QSS 时由 ``QStyleSheetStyle`` 绘制 ``PE_FrameFocusRect``，该边框
   不受 ``border-radius`` 约束（直角矩形），颜色取调色板高亮 → 那圈浅蓝。
   带 ``:focus { border-color }`` 规则的按钮还会再叠一层圆角描边。

## 修法：不剥 focusPolicy，改成「拿到不该拿的焦点就立即还回去」
最初实现是剥掉 ``ClickFocus`` 位（一次性覆盖所有按钮），但 macOS 实测
**只有 ``StrongFocus(11)`` / ``WheelFocus(15)`` 能被 Tab 命中**：policy
为 1/3/9/13 的按钮全部退出 Tab 链（tmp 探针矩阵，cocoa 平台），键盘可达性
直接废掉。故保留默认 focusPolicy，改为在 ``FocusIn`` 时按 ``reason`` 判定：

- ``MouseFocusReason``（鼠标点击夺焦）→ ``clearFocus()``
- ``PopupFocusReason``（菜单/弹层关闭后 Qt 把焦点还给触发控件）→ ``clearFocus()``
- ``TabFocusReason`` / ``BacktabFocusReason`` / ``OtherFocusReason`` /
  ``ActiveWindowFocusReason`` → 保留（键盘导航与程序显式 setFocus 都要指示）

这两个 reason 覆盖了实测的全部复发路径：直接点击是 Mouse；项目托盘
「点开菜单 → 关闭 → 焦点回填 handle」是 Popup。

清焦后 ``:focus`` 伪态消失，QSS 描边与原生焦点框一起不画，无需逐控件改样式。

## 边界
- 只处理 ``QPushButton`` / ``QToolButton``。``QCheckBox`` / ``QRadioButton``
  是状态控件，点击后必须留焦（剥掉 ClickFocus 后点击直接无反应，实测）。
- ``clearFocus()`` 后焦点为 None（Qt 不自动转给下一个控件）。这是刻意的：
  鼠标点按钮本就没有「键盘焦点该在哪」的意图；输入框在按下时已先失焦，
  ``editingFinished`` 等「失焦即写盘」语义不受影响（实测照常触发）。
- 程序显式 ``setFocus()``（reason=Other）照常生效，插件设初始焦点不会被吞。
"""
from PyQt5.QtCore import QEvent, QObject, Qt
from PyQt5.QtWidgets import QApplication, QPushButton, QToolButton

from app.utils.ui_event_guard import install_event_guard

# 命令按钮：点击只触发动作，不需要键盘焦点。
# QCheckBox/QRadioButton 等状态控件刻意不在内（见模块 docstring「边界」）。
_COMMAND_BUTTONS = (QPushButton, QToolButton)

# 命中即释放焦点的 reason：鼠标点击夺焦、弹层关闭回填
_DROP_REASONS = frozenset({Qt.MouseFocusReason, Qt.PopupFocusReason})


class _ClickFocusGuard(QObject):
    def __init__(self, parent=None):
        super().__init__(parent)
        # 重入保护：clearFocus() 期间焦点链可能被 Qt 搅动，避免级联清焦
        self._clearing = False

    def eventFilter(self, obj, event):
        if event.type() != QEvent.FocusIn:
            return False
        if self._clearing or not isinstance(obj, _COMMAND_BUTTONS):
            return False
        if event.reason() not in _DROP_REASONS:
            return False
        self._clearing = True
        try:
            obj.clearFocus()
        finally:
            self._clearing = False
        return False


def install_guard(app=None) -> None:
    """安装守卫（幂等）。需 QApplication 已创建，故在 main.py 里 QApp 就绪后调用。"""
    app = app if app is not None else QApplication.instance()
    if app is None or getattr(app, "_drifox_click_focus_guard", None) is not None:
        return
    guard = _ClickFocusGuard(app)
    install_event_guard(app, QEvent.FocusIn, guard)
    app._drifox_click_focus_guard = guard  # 挂引用，防 GC 后过滤器失效
