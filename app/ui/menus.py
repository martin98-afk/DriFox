"""带主题的原生 Qt 菜单。"""

from PyQt5.QtWidgets import QAction

from app.widgets.rounded_menu import RoundedMenu

from .icon import ThemeIcon


class CheckableMenu(RoundedMenu):
    def __init__(self, parent=None):
        super().__init__(parent)
        from app.utils.design_tokens import get_popup_menu_style

        self.setStyleSheet(get_popup_menu_style())


class Action(QAction):
    def __init__(self, *args, **kwargs):
        if args and isinstance(args[0], ThemeIcon):
            args = (args[0].qicon(), *args[1:])
        super().__init__(*args, **kwargs)
