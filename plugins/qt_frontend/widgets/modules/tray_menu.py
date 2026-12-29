"""托盘菜单。QAction 由 Qt 直接桥接至系统菜单。"""

import sys
from typing import Callable

from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import QMenu

from ...qt.menus import Action
from ...qt.config import Theme, isDarkTheme
from ...qt.icon import ThemeIcon

SOURCE_ICON_PROPERTY = "sourceIcon"
HINT_PROPERTY = "hintText"
_MENU_BASE_FONT_SIZE = 14


def _native_menu_icon_theme():
    """菜单项图标的取色主题；``None`` = 沿用 App 主题（原行为）

    macOS 上 ``QSystemTrayIcon`` 的菜单被 Qt 桥接成原生 NSMenu
    （``QCocoaSystemTrayIcon::statusItemClicked`` → ``popUpStatusItemMenu:``），
    背景与文字由系统按 NSApp 外观绘制，与 App 主题无关；图标却是我们传进去的
    位图，按 App 主题取色就会出现「App 深色 + 系统菜单浅色 → 白图标贴浅底」的
    不可见问题。故 macOS 单独探测原生菜单明暗，其余平台返回 None 走原逻辑。
    """
    if sys.platform != "darwin":
        return None
    try:
        from AppKit import NSAppearanceNameDarkAqua, NSApplication

        appearance = NSApplication.sharedApplication().effectiveAppearance()
        if appearance is None:
            return None
        return Theme.DARK if appearance.name() == NSAppearanceNameDarkAqua else Theme.LIGHT
    except Exception:
        return None


def _menu_font_sig() -> tuple:
    """当前配置的菜单字体签名（字族 + 实际像素字号）"""
    from ...utils.design_tokens import _get_global_font, scale_font_size

    return (_get_global_font(), scale_font_size(_MENU_BASE_FONT_SIZE))


class TrayContextMenu(QMenu):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._applied_font_sig = None
        self._applied_icon_theme = None
        self._dark = None
        self.aboutToShow.connect(self._refresh_font_if_changed)
        self.aboutToShow.connect(self._refresh_icons_if_needed)

    def showEvent(self, event):
        self._refresh_font_if_changed()
        super().showEvent(event)

    def _refresh_font_if_changed(self):
        sig = _menu_font_sig()
        if sig != self._applied_font_sig or self._dark != isDarkTheme():
            self._apply_menu_font(sig)

    def _apply_menu_font(self, sig):
        family, px = sig
        font = QFont(family)
        font.setPixelSize(px)
        self.setFont(font)
        self._dark = isDarkTheme()
        bg, fg = ("rgb(43, 43, 43)", "#f5f5f5") if self._dark else ("#fdfdfd", "#202020")
        self.setStyleSheet(
            f"QMenu {{background:{bg};color:{fg};font: {px}px '{family}';padding:5px;border-radius:8px;}}"
            "QMenu::item {padding:6px 20px;border-radius:5px;}"
            "QMenu::item:selected {background:rgba(127,127,127,38);}"
            "QMenu::separator {height:1px;background:rgba(127,127,127,60);margin:4px;}"
        )
        self.ensurePolished()
        self.resize(self.sizeHint())
        self._applied_font_sig = sig

    def add_hint_action(
        self,
        icon: ThemeIcon,
        text: str,
        hint: str,
        callback: Callable[[], None],
    ) -> Action:
        """添加带提示文本的菜单项（如「检查更新（v0.6.1）」）"""
        # macOS 原生托盘菜单会把制表符后的文本解析为快捷键。
        action = Action(icon, f"{text}（{hint}）" if hint else text, self)
        action.setProperty(SOURCE_ICON_PROPERTY, icon)
        action.setProperty(HINT_PROPERTY, hint)
        action.triggered.connect(callback)
        self.addAction(action)
        return action

    def add_icon_action(
        self,
        icon: ThemeIcon,
        text: str,
        callback: Callable[[], None],
    ) -> Action:
        """添加带图标的菜单项（macOS 上图标颜色由弹出前按原生菜单外观重设）"""
        action = Action(icon, text, self)
        action.setProperty(SOURCE_ICON_PROPERTY, icon)
        action.triggered.connect(callback)
        self.addAction(action)
        return action

    def _refresh_icons_if_needed(self) -> None:
        """按原生菜单的实际明暗重设菜单项图标（幂等）

        非 macOS 或外观未变 -> 直接返回，零开销。macOS 必须在每次弹出前重设：
        用户可能在会话中途切了系统外观，而菜单是构建一次、长期复用的对象。
        """
        theme = _native_menu_icon_theme()
        if theme is None or theme == self._applied_icon_theme:
            return

        for action in self.actions():
            source = action.property(SOURCE_ICON_PROPERTY)
            if source is not None:
                action.setIcon(source.icon(theme))

        self._applied_icon_theme = theme
