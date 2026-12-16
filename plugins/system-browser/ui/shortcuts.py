"""卡片内的快捷键，焦点在网页和 Web 外框上时均可使用。"""

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QKeySequence
from PyQt5.QtWidgets import QShortcut


def install_shortcuts(card):
    def bind(keys, callback):
        for key in keys.split():
            shortcut = QShortcut(QKeySequence(key), card)
            shortcut.setContext(Qt.WidgetWithChildrenShortcut)
            shortcut.activated.connect(callback)

    bind("Ctrl+L", card.focus_address)
    bind("Ctrl+T", card._new_tab)
    bind("Ctrl+W", lambda: card._close_tab(card.current_index()))
    bind("Ctrl+Shift+T", card.restore_tab)
    bind("F5 Ctrl+R", card._reload)
    bind("Esc", card.escape)
    bind("F12 Ctrl+Shift+I", card.open_devtools)
    bind("Ctrl+Shift+N", card.open_incognito)
    bind("Ctrl+H", lambda: card.open_panel("history"))
    bind("Ctrl+D", card._toggle_current_bookmark)
    bind("Ctrl+F", lambda: card.open_panel("find"))
    bind("Ctrl+Shift+C", card._toggle_design_mode)
    bind("Ctrl+Tab", lambda: card.switch_tab((card.current_index() + 1) % len(card._views)))
    bind("Ctrl+Shift+Tab", lambda: card.switch_tab((card.current_index() - 1) % len(card._views)))
    bind("Alt+Left", lambda: card._current_view().back())
    bind("Alt+Right", lambda: card._current_view().forward())
    bind("Ctrl+= Ctrl++", lambda: card.zoom(1))
    bind("Ctrl+-", lambda: card.zoom(-1))
    bind("Ctrl+0", lambda: card.zoom(0))
    for index in range(8):
        bind(f"Ctrl+{index + 1}", lambda i=index: card.switch_tab(i))
