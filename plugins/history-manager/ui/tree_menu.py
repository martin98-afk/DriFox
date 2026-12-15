# -*- coding: utf-8 -*-
"""项目树的跨面板弹出菜单。Qt 负责鼠标捕获、键盘导航和多屏定位。"""

from PyQt5.QtCore import QEvent, QSize, Qt, QTimer
from PyQt5.QtGui import QFont, QFontMetrics, QIcon, QPixmap
from PyQt5.QtWidgets import (
    QAction,
    QApplication,
    QFrame,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from app.plugins.sdk import (
    Colors,
    font_size_css,
    get_font_family_css,
    get_icon,
    get_unified_scrollbar_style,
    scale_font_size,
    scale_icon_size,
)

_ICONS = {
    "folder": "folder",
    "pin": "置顶",
    "edit": "编辑",
    "sort": "arrow-up",
    "layout": "layout-grid",
    "collapse": "折叠",
    "refresh": "refresh-cw",
    "download": "导入",
    "external": "upload-file",
    "archive": "归档",
    "team": "团队",
    "close": "关闭",
    "trash": "删除",
}

# 条目超过该数量的菜单改用「搜索 + 限高滚动」面板：项目多时普通 QMenu 会把
# 整屏铺满，既难扫读又要滚很久才能指到目标
_PICKER_THRESHOLD = 8
_PICKER_MAX_ROWS = 9
_PICKER_MIN_WIDTH = 220
_PICKER_MAX_WIDTH = 340
_ROW_GAP = 2


def _menu_style() -> str:
    return f"""
        QMenu {{
            background: {Colors.CARD_BG.format(alpha=255)};
            color: {Colors.TEXT_PRIMARY};
            border: 1px solid {Colors.BORDER};
            border-radius: 12px;
            padding: 6px;
            min-width: 198px;
            {get_font_family_css()} {font_size_css(13)}
        }}
        QMenu::icon {{ left: 12px; width: 16px; height: 16px; }}
        QMenu::item {{ padding: 8px 24px 8px 38px; border-radius: 8px; color: {Colors.TEXT_PRIMARY}; }}
        QMenu::item:selected {{ background: {Colors.TAB_HOVER_BG}; }}
        QMenu::item:disabled {{ color: {Colors.TEXT_MUTED}; }}
        QMenu::separator {{ height: 1px; background: {Colors.DIVIDER_COLOR}; margin: 5px 8px; }}
    """


def _row_qss() -> str:
    return f"""
        QPushButton {{
            background: transparent;
            border: none;
            border-radius: 7px;
            color: {Colors.TEXT_PRIMARY};
            text-align: left;
            padding: 0px 10px;
            {get_font_family_css()} {font_size_css(13)}
        }}
        QPushButton:hover {{ background: {Colors.TAB_HOVER_BG}; }}
        QPushButton[checked="true"] {{ color: {Colors.TEXT_ACCENT}; font-weight: 600; }}
    """


class _PickerPanel(QWidget):
    """可搜索、限高滚动的条目选择面板（嵌在 QMenu 内）。

    点击条目后把目标 index 写进根菜单的 ``picked_index`` 并关闭整条菜单链，
    ``rpc_menu`` 在 ``exec_`` 返回后据此分发选择。
    """

    def __init__(self, entries: list, card: bool, parent: QWidget | None = None):
        super().__init__(parent)
        Colors.refresh()
        self.setAttribute(Qt.WA_StyledBackground, True)
        self._card = card
        self._menu: QMenu | None = None
        self._root: QMenu | None = None
        # 面板插在根菜单（还混有普通 QAction）时记录其余条目的固定高度：
        # QMenu 不会因 QWidgetAction 内容变矮而重算自身尺寸，靠它补全总高
        self._chrome_height: int | None = None
        self._row_height = max(28, scale_font_size(13) + 16)
        self._rows: list[tuple[str, QPushButton]] = []
        self._visible_btns: list[QPushButton] = []

        if card:
            self.setObjectName("treePickerCard")
            self.setStyleSheet(
                f"#treePickerCard {{ background: {Colors.CARD_BG.format(alpha=255)};"
                f" border: 1px solid {Colors.BORDER}; border-radius: 12px; }}"
            )

        pad = 6 if card else 0
        outer = QVBoxLayout(self)
        outer.setContentsMargins(pad, pad, pad, pad)
        outer.setSpacing(4)

        self._edit = QLineEdit(self)
        self._edit.setPlaceholderText("搜索项目…")
        self._edit.setClearButtonEnabled(True)
        self._edit.setFixedHeight(self._row_height)
        self._edit.setStyleSheet(
            f"""
            QLineEdit {{
                background: {Colors.HOVER_BG};
                border: 1px solid {Colors.BORDER};
                border-radius: 7px;
                color: {Colors.TEXT_PRIMARY};
                padding: 2px 8px;
                {get_font_family_css()} {font_size_css(13)}
            }}
            QLineEdit:focus {{ border-color: {Colors.BORDER_ACCENT}; }}
            """
        )
        outer.addWidget(self._edit)

        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._scroll.setStyleSheet(
            f"""
            QScrollArea {{ background: transparent; border: none; }}
            QScrollArea > QWidget > QWidget {{ background: transparent; }}
            {get_unified_scrollbar_style(6)}
            """
        )
        content = QWidget(self._scroll)
        content.setStyleSheet("background: transparent;")
        box = QVBoxLayout(content)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(_ROW_GAP)

        measure = QFont(self.font())
        measure.setPixelSize(scale_font_size(13))
        fm = QFontMetrics(measure)
        icon_px = scale_icon_size(14)
        blank = QPixmap(icon_px, icon_px)
        blank.fill(Qt.transparent)
        blank_icon = QIcon(blank)
        check_icon = get_icon("check")

        prepared = [(item, str(item.get("label") or "")) for item in entries if item]
        text_widths = [fm.horizontalAdvance(label.replace("&", "&&")) for _, label in prepared]
        width = max(text_widths, default=0) + icon_px + int(16 + 20 + 18)
        width = max(_PICKER_MIN_WIDTH, min(_PICKER_MAX_WIDTH, width))
        self.setFixedWidth(width)
        text_limit = width - pad * 2 - 12 - icon_px - int(16 + 20)

        for item, label in prepared:
            checked = bool(item.get("checked"))
            display = label.replace("&", "&&")
            if fm.horizontalAdvance(display) > text_limit:
                display = fm.elidedText(display, Qt.ElideRight, text_limit)
            btn = QPushButton(display, content)
            btn.setFixedHeight(self._row_height)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setFlat(True)
            btn.setAttribute(Qt.WA_Hover, True)
            btn.setIcon(check_icon if checked else blank_icon)
            btn.setIconSize(QSize(icon_px, icon_px))
            btn.setProperty("checked", checked)
            btn.setStyleSheet(_row_qss())
            btn.clicked.connect(lambda _=False, idx=item.get("index"): self._pick(idx))
            btn.installEventFilter(self)
            box.addWidget(btn)
            self._rows.append((label.lower(), btn))

        self._empty = QLabel("没有匹配项", content)
        self._empty.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; padding: 8px; {get_font_family_css()} {font_size_css(12)}"
        )
        self._empty.hide()
        box.addWidget(self._empty)
        box.addStretch(1)

        self._scroll.setWidget(content)
        outer.addWidget(self._scroll)

        screen = QApplication.primaryScreen()
        avail = screen.availableGeometry().height() if screen is not None else 900
        self._max_rows = max(4, min(_PICKER_MAX_ROWS, int(avail * 0.5) // self._row_height))
        self._edit.textChanged.connect(self._apply_filter)
        self._edit.installEventFilter(self)
        self._apply_filter("")

    # ── 行为 ──

    def _pick(self, index) -> None:
        if index is None:
            return
        root = self._root
        if root is not None:
            root.picked_index = int(index)
        menu = self._menu
        if menu is not None and menu is not root:
            menu.close()
        if root is not None:
            root.close()

    def _dismiss(self) -> None:
        root = self._root
        if root is not None:
            root.close()

    def _pick_first(self) -> None:
        if self._visible_btns:
            self._visible_btns[0].click()

    def _apply_filter(self, text: str) -> None:
        q = (text or "").strip().lower()
        visible = []
        for name, btn in self._rows:
            ok = not q or q in name
            btn.setVisible(ok)
            if ok:
                visible.append(btn)
        self._visible_btns = visible
        self._empty.setVisible(not visible)
        rows = max(1, min(len(visible), self._max_rows))
        self._scroll.setFixedHeight(rows * self._row_height + max(0, rows - 1) * _ROW_GAP)
        self._sync_menu()

    def sizeHint(self):
        size = super().sizeHint()
        width = self.maximumWidth()
        if 0 < width < 16777215:
            size.setWidth(width)
        return size

    def _sync_menu(self) -> None:
        """面板高度变化后同步宿主菜单尺寸（QMenu 不会跟随 QWidgetAction 自适应）"""
        self.adjustSize()
        menu = self._menu
        if menu is None:
            return
        if menu is self._root and self._chrome_height is not None:
            # 根菜单还混有普通 QAction：固定部分高度 + 面板当前高度
            menu.resize(menu.width(), self._chrome_height + self.size().height())
        else:
            menu.resize(self.size())

    # ── 键盘 ──

    def eventFilter(self, obj, event):
        if event.type() == QEvent.KeyPress:
            key = event.key()
            if key == Qt.Key_Escape:
                self._dismiss()
                return True
            if obj is self._edit:
                if key in (Qt.Key_Return, Qt.Key_Enter):
                    self._pick_first()
                    return True
                if key in (Qt.Key_Down, Qt.Key_Up) and self._visible_btns:
                    target = self._visible_btns[0] if key == Qt.Key_Down else self._visible_btns[-1]
                    target.setFocus()
                    return True
            elif obj in self._visible_btns:
                if key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
                    obj.click()
                    return True
                if key in (Qt.Key_Down, Qt.Key_Up):
                    idx = self._visible_btns.index(obj)
                    nxt = idx + (1 if key == Qt.Key_Down else -1)
                    if 0 <= nxt < len(self._visible_btns):
                        self._visible_btns[nxt].setFocus()
                    return True
        return super().eventFilter(obj, event)

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self._edit.setFocus)


class _TreeMenu(QMenu):
    """带 picked_index 的根菜单：自绘面板选中后回传 index。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.picked_index: int | None = None


def _apply_icon(action: QAction, item: dict) -> None:
    if item.get("icon") in _ICONS:
        action.setIcon(get_icon(_ICONS[item["icon"]]))


def _add_submenu(menu: QMenu, item: dict, root: QMenu, style: str) -> None:
    label = item["label"].replace("&", "&&")
    action = QAction(label, menu)
    children = item.get("children") or []
    if len([c for c in children if c]) > _PICKER_THRESHOLD:
        child = _build_picker_menu(menu, children, root)
    else:
        child = _build_menu(menu, children, root, style)
    child.setTitle(label)
    action.setMenu(child)
    menu.addAction(action)
    _apply_icon(action, item)
    if "checked" in item:
        action.setCheckable(True)
        action.setChecked(bool(item["checked"]))


def _fill_menu(menu: QMenu, entries: list, root: QMenu, style: str) -> None:
    for item in entries:
        if item is None:
            menu.addSeparator()
            continue
        if "children" in item:
            _add_submenu(menu, item, root, style)
            continue
        action = QAction(item["label"].replace("&", "&&"), menu)
        action.setData(item.get("index"))
        menu.addAction(action)
        _apply_icon(action, item)
        if "checked" in item:
            action.setCheckable(True)
            action.setChecked(bool(item["checked"]))


def _build_menu(owner: QWidget, entries: list, root: QMenu, style: str) -> QMenu:
    menu = QMenu(owner)
    menu.setWindowFlag(Qt.WindowType.FramelessWindowHint)
    menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    menu.setStyleSheet(style)
    _fill_menu(menu, entries, root, style)
    return menu


def _build_picker_menu(owner: QWidget, entries: list, root: QMenu) -> QMenu:
    """独立的可搜索选择子菜单：QMenu 只做壳，外观由面板自绘。"""
    menu = QMenu(owner)
    menu.setWindowFlag(Qt.WindowType.FramelessWindowHint)
    menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    menu.setStyleSheet("QMenu { background: transparent; border: none; padding: 0; }")
    panel = _PickerPanel(entries, card=True, parent=menu)
    panel._root = root
    panel._menu = menu
    action = QWidgetAction(menu)
    action.setDefaultWidget(panel)
    menu.addAction(action)
    panel._sync_menu()
    return menu


def build_menu(parent: QWidget, items: list) -> QMenu:
    Colors.refresh()
    style = _menu_style()

    from app.utils import icons_rc as _icons_rc  # noqa: F401
    from app.utils import icons_light_rc as _icons_light_rc  # noqa: F401

    root = _TreeMenu(parent)
    root.setWindowFlag(Qt.WindowType.FramelessWindowHint)
    root.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    root.setStyleSheet(style)
    leaves = [item for item in items if item and "children" not in item]
    if len(leaves) <= _PICKER_THRESHOLD:
        _fill_menu(root, items, root, style)
        return root
    # 根菜单条目也过多（如「项目纵览」直接铺全部项目）：子菜单照常，项目列表收进
    # 一个带搜索的滚动面板
    submenus = [item for item in items if item and "children" in item]
    for item in submenus:
        _add_submenu(root, item, root, style)
    if submenus:
        root.addSeparator()
    panel = _PickerPanel(leaves, card=False, parent=root)
    panel._root = root
    panel._menu = root
    action = QWidgetAction(root)
    action.setDefaultWidget(panel)
    root.addAction(action)
    panel._chrome_height = max(0, root.sizeHint().height() - panel.size().height())
    panel._sync_menu()
    return root
