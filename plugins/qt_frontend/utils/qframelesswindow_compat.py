# -*- coding: utf-8 -*-
"""qframelesswindow macOS 标题栏重复设置缺陷补丁。

上游缺陷（qframelesswindow 未修）：``MacFramelessWindow.paintEvent`` 每帧都
调用 ``_hideSystemTitleBar(isSystemButtonVisible())``，而该函数内部是 7 次
Objective-C 调用：

    setStyleMask_ / setTitlebarAppearsTransparent_ / setMovableByWindowBackground_
    setMovable_ / setTitleVisibility_ / setShowsToolbarButton_
    standardWindowButton_(x3).setHidden_

这些设置全是**幂等**的窗口属性，只在窗口创建与状态变化时需要生效一次。
放在 paintEvent 里意味着每一次重绘都重跑一遍原生调用。

真实日志证据（2026-12-11 15:28:18，537ms）：
    custom_title_bar.py:1104 eventFilter → _toggle_max_state
    → tab_manager_window.py:7491 showMaximized → super().showMaximized()
    → qframelesswindow/mac/__init__.py:81 paintEvent
    → _hideSystemTitleBar → 栈顶停在原生调用
同一天 showNormal 同样 513ms（15:29:54）、showMaximized 527ms（15:34:57）。
用户点最大化/还原按钮时窗口要重绘多帧，每帧都摊一遍 7 次 AppKit 调用。

修复：接管 ``_hideSystemTitleBar``，用 (NSWindow 编号, styleMask, 标题栏透明度, 标题可见状态, showButton)
做缓存键。只要这些外观状态变化，就会重新应用原生标题栏隐藏设置。浏览器卡片创建期间，
Qt 会在 styleMask 不变时把 titlebarAppearsTransparent 改为 False，旧缓存会漏掉这次变化。

调用时机：任何 MacFramelessWindow 实例创建之前即可（仅类属性赋值），
由 main.py 在 import 段调用。幂等，重复调用无害。
非 macOS 平台直接返回（Windows/Linux 不走这条实现）。
"""
from __future__ import annotations

import os
import sys

from loguru import logger


def patch_qframelesswindow_mac() -> None:
    """给 MacFramelessWindow._hideSystemTitleBar 加幂等缓存（详见模块注释）"""
    if not sys.platform == "darwin":
        return
    try:
        from qframelesswindow.mac import MacFramelessWindow
    except Exception:  # noqa: BLE001 - 非 macOS 或库结构变化，不装补丁
        return

    if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        # 离屏后端的 winId 是虚拟序号，交给 AppKit 会在 objc_object 中直接崩溃。
        from PyQt5.QtCore import Qt
        from qframelesswindow.mac.window_effect import MacWindowEffect

        def skip_native(*_args, **_kwargs):
            return None

        def use_qt_frame(window):
            window.setWindowFlag(Qt.WindowType.FramelessWindowHint)

        def set_visibility(window, visible):
            window._isSystemButtonVisible = visible

        MacFramelessWindow.updateFrameless = use_qt_frame
        MacFramelessWindow._hideSystemTitleBar = skip_native
        MacFramelessWindow._updateSystemButtonRect = skip_native
        MacFramelessWindow.setSystemTitleBarButtonVisible = set_visibility
        MacWindowEffect.setAcrylicEffect = skip_native
        return

    original = MacFramelessWindow._hideSystemTitleBar
    if getattr(original, "_drifox_cached", False):
        return  # 幂等

    def _hideSystemTitleBar(self, showButton: bool = False):  # noqa: N802 - 上游命名
        """幂等版：属性未变时跳过 7 次原生调用（逻辑与上游一致）"""
        ns_window = getattr(self, "_MacFramelessWindow__nsWindow", None)
        if ns_window is None:
            return original(self, showButton)
        try:
            mask = int(ns_window.styleMask())
            transparent = bool(ns_window.titlebarAppearsTransparent())
            title_visibility = int(ns_window.titleVisibility())
        except Exception:  # noqa: BLE001 - 原生对象失效时退回原实现
            return original(self, showButton)
        # 身份用 NSWindow 的 windowNumber（AppKit 分配的唯一编号），而不是
        # id(ns_window)：PyQt 每次访问 __nsWindow 可能给出不同的 Python 包装
        # 对象，id 会变；而对象被回收后 id 又可能被复用 → 缓存误命中，
        # 新窗口的标题栏设置被跳过。windowNumber 稳定且不随包装对象变化。
        try:
            ns_id = int(ns_window.windowNumber())
        except Exception:  # noqa: BLE001 - 取不到编号时退回 id
            ns_id = id(ns_window)
        key = (ns_id, mask, transparent, title_visibility, bool(showButton))
        if getattr(self, "_drifox_titlebar_key", None) == key:
            return None
        result = original(self, showButton)
        try:
            self._drifox_titlebar_key = (
                int(ns_window.windowNumber()),
                int(ns_window.styleMask()),
                bool(ns_window.titlebarAppearsTransparent()),
                int(ns_window.titleVisibility()),
                bool(showButton),
            )
        except Exception:  # noqa: BLE001 - 读取恢复后的原生状态失败时使缓存失效
            self._drifox_titlebar_key = None
        return result

    _hideSystemTitleBar._drifox_cached = True  # type: ignore[attr-defined]
    MacFramelessWindow._hideSystemTitleBar = _hideSystemTitleBar
    logger.debug("[qframelesswindow-compat] mac 标题栏幂等缓存补丁已安装")
