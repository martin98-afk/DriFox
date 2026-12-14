"""项目树的跨面板弹出菜单。Qt 负责鼠标捕获、键盘导航和多屏定位。"""

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import QAction, QMenu, QWidget

from app.plugins.sdk import font_size_css, get_font_family_css

_ICONS = {
    "folder": "folder",
    "pin": "置顶",
    "edit": "编辑",
    "sort": "arrow-up",
    "collapse": "折叠",
    "refresh": "refresh-cw",
    "download": "导入",
    "external": "upload-file",
    "archive": "归档",
    "team": "团队",
    "close": "关闭",
    "trash": "删除",
}


def build_menu(parent: QWidget, items: list) -> QMenu:
    # 项目树使用和参考稿一致的固定深色面板。
    colors = {
        "text_primary": "#ededed",
        "text_secondary": "#a8a8ad",
        "border": "#424246",
        "divider_color": "#3c3c3f",
        "hover_bg": "#38383a",
    }
    style = f"""
        QMenu {{
            background: #202020;
            color: {colors["text_primary"]};
            border: 1px solid {colors["border"]};
            border-radius: 12px;
            padding: 6px;
            min-width: 198px;
            {get_font_family_css()} {font_size_css(13)}
        }}
        QMenu::icon {{ left: 12px; width: 16px; height: 16px; }}
        QMenu::item {{ padding: 8px 24px 8px 38px; border-radius: 8px; }}
        QMenu::item:selected {{ background: {colors["hover_bg"]}; }}
        QMenu::separator {{ height: 1px; background: {colors["divider_color"]}; margin: 5px 8px; }}
    """

    from app.utils import icons_rc as _icons_rc  # noqa: F401
    from app.utils import icons_light_rc as _icons_light_rc  # noqa: F401

    def populate(owner: QWidget, entries: list) -> QMenu:
        menu = QMenu(owner)
        menu.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        menu.setStyleSheet(style)
        for item in entries:
            if item is None:
                menu.addSeparator()
                continue
            label = item["label"].replace("&", "&&")
            action = QAction(label, menu)
            if "children" in item:
                child = populate(menu, item["children"])
                child.setTitle(label)
                action.setMenu(child)
            else:
                action.setData(item["index"])
            menu.addAction(action)
            if item.get("icon") in _ICONS:
                action.setIcon(QIcon(f":/icons/{_ICONS[item["icon"]]}.svg"))
            if "checked" in item:
                action.setCheckable(True)
                action.setChecked(item["checked"])
        return menu

    return populate(parent, items)
