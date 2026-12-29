"""测试进程的离屏 Qt 引导，也用于启动被测应用子进程。"""

from __future__ import annotations

import os
import runpy
import sys
import webbrowser
from pathlib import Path


def _ignore_native_call(*args, **kwargs):
    return False


def _show_message_box_offscreen(box, event):
    """Qt 5 的 Windows 消息框会查询原生系统菜单，离屏后端没有可用的窗口句柄。"""
    from PyQt5.QtWidgets import QDialog, QMessageBox

    if not box.buttons():
        box.addButton(QMessageBox.Ok)
    QDialog.showEvent(box, event)


def isolate_desktop(*, gui: bool = False) -> None:
    """测试进程的离屏 Qt 引导。

    Args:
        gui: True 时保留真实窗口平台（benchmarks --live 用），只做其余隔离
             （链接/文件预览替身、qframelesswindow 原生特效禁用）；默认 False
             行为不变（强制 offscreen）。
    """
    if not gui:
        # 覆盖外部设置。Linux Qt offscreen 的 GLX 路径也不能连接桌面 X server。
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        os.environ["QT_QPA_OFFSCREEN_NO_GLX"] = "1"

    from PyQt5.QtGui import QDesktopServices
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance()
    if app is not None and not gui and QApplication.platformName() != "offscreen":
        raise RuntimeError("测试进程必须在创建 QApplication 之前启用离屏隔离")
    os.environ["QT_QPA_OFFSCREEN_NO_GLX"] = "1"

    from PyQt5.QtGui import QDesktopServices
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance()
    if app is not None and QApplication.platformName() != "offscreen":
        raise RuntimeError("测试进程必须在创建 QApplication 之前启用离屏隔离")

    if not gui and sys.platform == "win32":
        # 只隔离显示事件，不替换消息框、选择按钮或伪造完成信号。
        from PyQt5.QtWidgets import QMessageBox

        setattr(QMessageBox, "showEvent", _show_message_box_offscreen)

    # OAuth、链接和文件预览用例可以用自己的替身断言打开请求。
    QDesktopServices.openUrl = staticmethod(_ignore_native_call)
    webbrowser.open = webbrowser.open_new = webbrowser.open_new_tab = _ignore_native_call

    from PyQt5.QtCore import Qt
    from qframelesswindow import FramelessWindow, WindowEffect
    from qframelesswindow import utils as window_utils

    # qframelesswindow 按 sys.platform 分派，会把虚拟 winId 传给 AppKit / Win32。
    # 保留 Qt 标题栏、尺寸和窗口状态行为，停用系统特效及原生拖拽。
    window_utils.MoveResize.startSystemMove = staticmethod(_ignore_native_call)
    window_utils.MoveResize.starSystemResize = staticmethod(_ignore_native_call)
    if sys.platform in {"darwin", "win32"}:
        for method in (
            "setAcrylicEffect", "setMicaEffect", "setAeroEffect",
            "setBorderAccentColor", "removeBorderAccentColor", "removeBackgroundEffect",
            "addShadowEffect", "addMenuShadowEffect", "removeShadowEffect", "removeMenuShadowEffect",
            "addWindowAnimation", "removeWindowAnimation", "disableMaximizeButton",
            "enableBlurBehindWindow", "disableBlurBehindWindow",
        ):
            setattr(WindowEffect, method, _ignore_native_call)
    if sys.platform == "darwin":
        def update_frameless(window):
            window.setWindowFlag(Qt.FramelessWindowHint)

        def set_system_button_visibility(window, visible):
            window._isSystemButtonVisible = visible

        FramelessWindow.updateFrameless = update_frameless
        FramelessWindow._hideSystemTitleBar = _ignore_native_call
        FramelessWindow._updateSystemButtonRect = _ignore_native_call
        FramelessWindow.setSystemTitleBarButtonVisible = set_system_button_visibility


if __name__ == "__main__":
    entry = Path(sys.argv[1]).resolve()
    sys.argv = [str(entry), *sys.argv[2:]]
    isolate_desktop()
    runpy.run_path(str(entry), run_name="__main__")
