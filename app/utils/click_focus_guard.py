# -*- coding: utf-8 -*-
"""按钮点击夺焦守卫：鼠标点命令按钮不再留下焦点环

## 症状与根因
浅色主题下点过的按钮会留一圈浅蓝描边（方角或圆角），二次复发点：
- 2026-11-15 标题栏侧栏/工作台按钮（``custom_title_bar.py`` 逐控件
  ``setFocusPolicy(Qt.NoFocus)`` + QSS ``outline: none`` 临时压住）
- 2026-11-29 项目托盘 handle / 工作台项目 chip 等「很多按钮」

两处都是逐控件补丁，漏一个就复发。真正的机制是 Qt 默认行为：

1. ``QPushButton`` 默认 ``focusPolicy = StrongFocus``（含 ``ClickFocus``），
   鼠标按下即把键盘焦点抢到按钮上。
2. 按钮带 QSS 时由 ``QStyleSheetStyle`` 绘制 ``PE_FrameFocusRect``，该边框
   不受 ``border-radius`` 约束（直角矩形），颜色取调色板高亮，浅色主题下
   就是那圈浅蓝。带 ``:focus { border-color }`` 规则的按钮还会叠一层圆角描边。

即「点击 = 用户根本不想要键盘焦点，但 Qt 给了，样式层又把它画出来」。

## 修法
应用级事件过滤器，只对命令按钮（``QPushButton`` / ``QToolButton``）剥掉
``ClickFocus`` 位，保留 ``TabFocus``：
- 鼠标点击不再夺焦 → 绝大多数焦点环从根上不出现
- Tab / Shift+Tab 仍可聚焦，键盘用户仍有焦点指示（``:focus`` 样式照常生效），
  空格 / 回车激活不受影响
- 程序显式 ``setFocus()`` 不受影响（``setFocusPolicy`` 只拦鼠标按下路径）

同时兜住一个真实语义变化：剥焦后点按钮不再让输入框失焦，
``QLineEdit.editingFinished``（多处配置卡「失焦即写盘」依赖它）就不触发了。
故按下按钮时主动 ``clearFocus()`` 当前焦点控件，恢复「点别处 = 离开输入框」语义。

## 不误伤
``QCheckBox`` / ``QRadioButton`` / ``QSlider`` 同样默认带 ``ClickFocus``，但
它们是**状态控件**，点击后必须拿到焦点才能改值（实测剥掉后点击无反应），
故用白名单只处理命令按钮，不碰这些。
"""
from PyQt5.QtCore import QEvent, QObject, Qt
from PyQt5.QtWidgets import QApplication, QPushButton, QToolButton

# 命令按钮：点击只触发动作，不需要键盘焦点（QCheckBox/QRadioButton 等状态控件
# 不在其中，它们靠 ClickFocus 才能响应点击）
_COMMAND_BUTTONS = (QPushButton, QToolButton)


def _strip_click_focus(widget) -> bool:
    """剥掉命令按钮的 ClickFocus 位，返回是否真的改动过。"""
    if not isinstance(widget, _COMMAND_BUTTONS):
        return False
    policy = widget.focusPolicy()
    if not policy & Qt.ClickFocus:
        return False
    widget.setFocusPolicy(policy & ~Qt.ClickFocus)
    return True


class _ClickFocusGuard(QObject):
    def eventFilter(self, obj, event):
        etype = event.type()
        if etype == QEvent.Polish:
            # 新建控件与运行时 setStyleSheet/setStyle 都会走 Polish，
            # 覆盖 Qt Designer、插件、动态创建的所有按钮
            _strip_click_focus(obj)
        elif etype == QEvent.MouseButtonPress and isinstance(obj, _COMMAND_BUTTONS):
            # 剥焦后按钮不再接管焦点，输入框会保持焦点、editingFinished 不触发。
            # 这里主动释放，恢复「点击别处 = 离开输入框」语义。
            focus = QApplication.focusWidget()
            if focus is not None and focus is not obj and not obj.isAncestorOf(focus):
                focus.clearFocus()
        return False


def install_guard(app=None) -> None:
    """安装守卫（幂等）。需 QApplication 已创建，故在 main.py 里 QApp 就绪后调用。"""
    app = app if app is not None else QApplication.instance()
    if app is None or getattr(app, "_drifox_click_focus_guard", None) is not None:
        return
    guard = _ClickFocusGuard(app)
    app.installEventFilter(guard)
    app._drifox_click_focus_guard = guard  # 挂引用，防 GC 后过滤器失效
    # 已存在但本轮不会再 Polish 的控件补一遍（启动前就建好的托盘、标题栏等）
    for widget in app.allWidgets():
        _strip_click_focus(widget)
