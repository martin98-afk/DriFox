# -*- coding: utf-8 -*-
"""项目树的跨面板弹出菜单。Qt 负责鼠标捕获、键盘导航和多屏定位。

长列表（项目很多时的「项目纵览 / 筛选项目」等）不塞进 QMenu：QMenu 是
Qt::Popup 顶层窗口，在 Windows / macOS 上都不会成为 key window，内嵌
QLineEdit 拿不到输入法上下文，中文拼音无法组词（只剩原始按键直接上屏）。
改独立 Qt.Tool 浮层（与输入框上沿项目选择器 app/widgets/project_tray.py 的
_ProjectMenu 同一做法）后窗口能成 key window，IME 正常挂载。
"""

from PyQt5.QtCore import QEvent, QEventLoop, QPoint, QRect, QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QPainter
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QAction,
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QSizePolicy,
    QStyledItemDelegate,
    QStyle,
    QStyleOptionViewItem,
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
    qcolor_from_token,
    scale_font_size,
)

_ICONS = {
    "folder": "folder",
    "compose": "新建会话",
    "hourglass": "临时会话",
    "pin": "置顶",
    "unpin": "取消置顶",
    "plus": "新建",
    "setting": "setting",
    "more-horizontal": "更多",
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
    "copy": "复制",
}

# 叶子条目超过该数量时改走「可搜索的独立浮层」：普通 QMenu 会把整屏铺满
_PICKER_THRESHOLD = 8
_PICKER_MAX_ROWS = 9
_PICKER_WIDTH = 264
_CHECK_ROLE = Qt.UserRole + 1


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
        QMenu::indicator {{ width: 16px; height: 16px; }}
        QMenu::item {{ padding: 8px 24px 8px 38px; border-radius: 8px; color: {Colors.TEXT_PRIMARY}; }}
        QMenu::item:selected {{ background: {Colors.TAB_HOVER_BG}; }}
        QMenu::item:disabled {{ color: {Colors.TEXT_MUTED}; }}
        QMenu::separator {{ height: 1px; background: {Colors.DIVIDER_COLOR}; margin: 5px 8px; }}
    """


def _leaf_count(entries: list) -> int:
    return sum(1 for item in entries if item and "children" not in item)

def _cursor_point():
    """当前鼠标全局坐标（用于菜单关闭后定位承接浮层）。"""
    from PyQt5.QtGui import QCursor

    return QCursor.pos()


def _flatten_entries(entries: list) -> list:
    """把菜单 items 转成浮层条目（子菜单摊平成「分组标题 + 子项」）。"""
    out = []
    for item in entries:
        if item is None:
            continue
        label = str(item.get("label") or "")
        children = item.get("children")
        if children is not None:
            out.append({"label": label, "kind": "label"})
            for child in children:
                if child is None:
                    continue
                out.append({
                    "label": str(child.get("label") or ""),
                    "kind": "item",
                    "index": child.get("index"),
                    "checked": bool(child.get("checked", False)),
                    "icon": child.get("icon"),
                    "danger": bool(child.get("danger", False)),
                })
            continue
        out.append({
            "label": label,
            "kind": "item",
            "index": item.get("index"),
            "checked": bool(item.get("checked", False)),
            "icon": item.get("icon"),
            "danger": bool(item.get("danger", False)),
        })
    return out


class _PickerDelegate(QStyledItemDelegate):
    """浮层行绘制：分组标题画灰字，普通条目右侧画已选勾。"""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index):
        opt = QStyleOptionViewItem(option)
        opt.state &= ~QStyle.State_HasFocus
        if not (index.flags() & Qt.ItemIsSelectable):
            painter.save()
            painter.setPen(QColor(Colors.TEXT_MUTED))
            font = painter.font()
            font.setPixelSize(scale_font_size(12))
            painter.setFont(font)
            rect = opt.rect.adjusted(10, 0, -10, 0)
            painter.drawText(rect, Qt.AlignLeft | Qt.AlignVCenter, str(index.data() or ""))
            painter.restore()
            return
        super().paint(painter, opt, index)
        if index.data(_CHECK_ROLE):
            rect = opt.rect
            get_icon("check").paint(painter, QRect(rect.right() - 26, rect.center().y() - 7, 14, 14))


class PickerPopup(QWidget):
    """可搜索、限高滚动的条目选择浮层（独立 Qt.Tool 窗口，支持 IME 输入）。"""

    def __init__(self, entries: list, parent: QWidget | None = None):
        super().__init__(parent, Qt.Tool | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        Colors.refresh()
        self.setObjectName("treePickerPopup")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.picked_index = None
        self.pending_entries = None
        self._anchor: QPoint | None = None
        self._loop: QEventLoop | None = None
        self._row_height = max(30, scale_font_size(13) + 16)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        panel = QFrame(self)
        panel.setObjectName("treePickerSurface")
        self._panel = panel
        outer.addWidget(panel)
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(7, 7, 7, 7)
        lay.setSpacing(3)

        search_row = QHBoxLayout()
        search_row.setContentsMargins(8, 0, 0, 0)
        search_icon = QLabel(panel)
        search_icon.setPixmap(get_icon("Search").pixmap(14, 14))
        search_row.addWidget(search_icon)
        self.search = QLineEdit(panel)
        self.search.setPlaceholderText("搜索项目…")
        self.search.setAccessibleName("搜索项目")
        search_row.addWidget(self.search, 1)
        lay.addLayout(search_row)
        lay.addWidget(self._divider(panel))

        self.list = QListWidget(panel)
        self.list.setAccessibleName("项目")
        self.list.setFrameShape(QFrame.NoFrame)
        self.list.setItemDelegate(_PickerDelegate(self.list))
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.list.setTextElideMode(Qt.ElideMiddle)
        self.list.setMouseTracking(True)
        self.list.setFocusPolicy(Qt.NoFocus)
        lay.addWidget(self.list)

        self.empty = QLabel("没有匹配项", panel)
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.hide()
        lay.addWidget(self.empty)

        for entry in _flatten_entries(entries or []):
            item = QListWidgetItem(str(entry.get("label") or ""))
            item.setSizeHint(QSize(0, self._row_height))
            if entry.get("kind") == "label":
                item.setFlags(Qt.NoItemFlags)
            else:
                icon_name = entry.get("icon")
                if icon_name in _ICONS:
                    item.setIcon(get_icon(_ICONS[icon_name]))
                item.setData(_CHECK_ROLE, bool(entry.get("checked")))
                item.setData(Qt.UserRole, entry.get("index"))
                if entry.get("danger"):
                    item.setForeground(qcolor_from_token(Colors.ERROR))
            self.list.addItem(item)

        self.setStyleSheet(f"""
            QWidget#treePickerPopup {{ background: transparent; border: none; }}
            QFrame#treePickerSurface {{ background: {Colors.CARD_BG.format(alpha=255)};
                border: 1px solid {Colors.BORDER}; border-radius: 12px; }}
            QLabel, QLineEdit, QListWidget {{ {get_font_family_css()} {font_size_css(13)}
                color: {Colors.TEXT_PRIMARY}; background: transparent; border: none; }}
            QLineEdit {{ padding: 5px 4px; }}
            QLabel {{ color: {Colors.TEXT_SECONDARY}; }}
            QListWidget {{ outline: none; }}
            QListWidget::item {{ padding: 5px 30px 5px 8px; border-radius: 7px; }}
            QListWidget::item:selected, QListWidget::item:hover {{
                background: {Colors.HOVER_BG}; color: {Colors.TEXT_PRIMARY}; }}
        """)
        self.list.verticalScrollBar().setStyleSheet(get_unified_scrollbar_style(4))
        self.ensurePolished()

        self.search.textChanged.connect(self._apply_filter)
        self.search.returnPressed.connect(self._choose_current)
        self.search.installEventFilter(self)
        self.list.itemClicked.connect(self._pick_item)
        self.list.itemActivated.connect(self._pick_item)
        self._apply_filter("")

    # ── 生命周期 ──

    def exec_(self, point=None) -> None:
        self._anchor = QPoint(point) if point is not None else QPoint(0, 0)
        self._reposition()
        self.show()
        self.raise_()
        self.activateWindow()
        self.search.setFocus()
        self._loop = QEventLoop(self)
        self._loop.exec_()
        self._loop = None
        return None

    def closeEvent(self, event):  # noqa: N802 - Qt 回调
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        super().closeEvent(event)
        loop, self._loop = self._loop, None
        if loop is not None:
            loop.quit()

    def showEvent(self, event):  # noqa: N802 - Qt 回调
        super().showEvent(event)
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
        QTimer.singleShot(0, self.search.setFocus)

    def hideEvent(self, event):  # noqa: N802 - Qt 回调
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        super().hideEvent(event)

    # ── 定位 ──

    @staticmethod
    def _divider(parent: QWidget) -> QFrame:
        line = QFrame(parent)
        line.setFixedHeight(1)
        line.setStyleSheet(f"background-color: {Colors.BORDER}; border: none;")
        return line

    def _reposition(self) -> None:
        anchor = self._anchor or QPoint(0, 0)
        screen = QApplication.screenAt(anchor) or QApplication.primaryScreen()
        bounds = screen.availableGeometry() if screen is not None else None
        width = min(_PICKER_WIDTH, bounds.width()) if bounds is not None else _PICKER_WIDTH
        self.setFixedWidth(width)
        # 过滤后列表变矮时，面板/浮层必须跟着收缩。实测坑：
        # 1) 只 adjustSize() 不重排已有几何（搜索框被居中顶到中间、列表浮在半空）；
        # 2) 只 self.layout().activate() 后 resize 浮层，文档窗口自身仍不会
        #    收缩（QWidget.resize 对顶层窗口有最小尺寸缓存），必须让内容
        #    布局把尺寸变化扩散出去：直接 setFixedSize 浮层到目标尺寸。
        panel = self._panel
        panel.setFixedWidth(width)
        if panel.layout() is not None:
            panel.layout().invalidate()
        self.layout().invalidate()
        height = panel.sizeHint().height()
        self.setFixedSize(width, height)
        w, h = self.width(), self.height()
        x, y = anchor.x(), anchor.y()
        if bounds is not None:
            x = min(max(x, bounds.left()), bounds.right() - w + 1)
            y = min(max(y, bounds.top()), bounds.bottom() - h + 1)
        self.move(x, y)

    # ── 过滤与选择 ──

    def _apply_filter(self, text: str) -> None:
        q = (text or "").strip().casefold()
        current = self.list.currentItem()
        first = None
        current_ok = False
        match_count = 0
        shown = 0
        for i in range(self.list.count()):
            item = self.list.item(i)
            if not (item.flags() & Qt.ItemIsSelectable):
                hidden = bool(q)
                item.setHidden(hidden)
                if not hidden:
                    shown += 1
                continue
            ok = not q or q in item.text().casefold()
            item.setHidden(not ok)
            if ok:
                shown += 1
                match_count += 1
                if first is None:
                    first = item
                if item is current:
                    current_ok = True
        if not current_ok:
            self.list.setCurrentItem(first)
        self.list.setVisible(match_count > 0)
        self.empty.setVisible(match_count == 0)
        rows = max(1, min(shown, _PICKER_MAX_ROWS))
        self.list.setFixedHeight(self._row_height * rows + 2)
        if self._anchor is not None:
            self._reposition()

    def _pick_item(self, item) -> None:
        if item is None or not (item.flags() & Qt.ItemIsSelectable):
            return
        self.picked_index = item.data(Qt.UserRole)
        self.close()

    def _first_visible(self):
        for i in range(self.list.count()):
            item = self.list.item(i)
            if not item.isHidden() and (item.flags() & Qt.ItemIsSelectable):
                return item
        return None

    def _choose_current(self) -> None:
        item = self.list.currentItem()
        if item is None or item.isHidden() or not (item.flags() & Qt.ItemIsSelectable):
            item = self._first_visible()
        if item is not None:
            self._pick_item(item)

    def _move_current(self, delta: int) -> None:
        count = self.list.count()
        if count <= 0:
            return
        row = self.list.currentRow()
        row = (row + delta) if row >= 0 else (0 if delta > 0 else count - 1)
        while 0 <= row < count:
            item = self.list.item(row)
            if not item.isHidden() and (item.flags() & Qt.ItemIsSelectable):
                self.list.setCurrentRow(row)
                self.list.scrollToItem(item, QAbstractItemView.EnsureVisible)
                return
            row += delta

    # ── 键盘 / 外部点击 ──

    def eventFilter(self, watched, event):
        if watched is self.search and event.type() == QEvent.KeyPress:
            key = event.key()
            if key == Qt.Key_Escape:
                self.close()
                return True
            if key == Qt.Key_Down:
                self._move_current(1)
                return True
            if key == Qt.Key_Up:
                self._move_current(-1)
                return True
            if key in (Qt.Key_Return, Qt.Key_Enter):
                self._choose_current()
                return True
        kind = event.type()
        if kind == QEvent.MouseButtonPress:
            if not self.frameGeometry().contains(event.globalPos()):
                self.close()
                # 吞掉这次按下：避免点击下层控件在浮层关闭后「接力」响应
                return True
        elif kind == QEvent.ApplicationDeactivate:
            self.close()
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event):  # noqa: N802 - Qt 回调
        if event.key() == Qt.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)


class _DangerMenuRow(QWidget):
    """危险操作菜单行：QMenu 的 QSS 无法按 QAction 设字色，用自绘行画红字。"""

    clicked = pyqtSignal()

    def __init__(self, label: str, icon_name, parent: QWidget | None = None):
        super().__init__(parent)
        self._hover = False
        self.setAttribute(Qt.WA_Hover, True)
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(max(32, scale_font_size(13) + 20))
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 0, 24, 0)
        # 自绘 QWidgetAction 不吃 QSS 的 QMenu::item padding，文字起点比普通行
        # 偏左 26px（实测）；图标已对齐，只能靠这段间距补齐。
        layout.setSpacing(36)
        glyph = QLabel(self)
        glyph.setFixedWidth(16)
        glyph.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        if icon_name in _ICONS:
            glyph.setPixmap(get_icon(_ICONS[icon_name]).pixmap(16, 16))
        layout.addWidget(glyph)
        text = QLabel(label, self)
        text.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        text.setStyleSheet(
            f"color: {Colors.ERROR}; background: transparent; "
            f"{get_font_family_css()} {font_size_css(13)}"
        )
        layout.addWidget(text, 1)

    def enterEvent(self, event):  # noqa: N802 - Qt 回调
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802 - Qt 回调
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):  # noqa: N802 - Qt 回调
        if not self._hover:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(Qt.NoPen)
        painter.setBrush(qcolor_from_token(Colors.TAB_HOVER_BG))
        painter.drawRoundedRect(self.rect(), 8, 8)
        painter.end()

    def mouseReleaseEvent(self, event):  # noqa: N802 - Qt 回调
        if event.button() == Qt.LeftButton and self.rect().contains(event.pos()):
            self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)


def _add_danger_action(menu: QMenu, item: dict, root: QMenu) -> None:
    """危险操作项：自绘 QWidgetAction，点击后回写 picked_index 供调用方取用。"""
    row = _DangerMenuRow(str(item.get("label") or ""), item.get("icon"), menu)
    index = item.get("index")

    def _pick():
        root.picked_index = index
        menu.close()

    row.clicked.connect(_pick)
    action = QWidgetAction(menu)
    action.setDefaultWidget(row)
    menu.addAction(action)


def _apply_icon(action: QAction, item: dict) -> None:
    if item.get("icon") in _ICONS:
        action.setIcon(get_icon(_ICONS[item["icon"]]))


def _add_pending_action(menu: QMenu, item: dict, root: QMenu) -> None:
    """超长子菜单：QMenu 里只留一行，点击后由独立浮层承接（可搜索）。"""
    label = item["label"].replace("&", "&&")
    action = QAction(label, menu)
    children = item.get("children") or []

    def remember(_checked=False, entries=children, r=root):
        r.pending_entries = entries
        r.pending_point = _cursor_point()

    action.triggered.connect(remember)
    menu.addAction(action)
    _apply_icon(action, item)


def _fill_menu(menu: QMenu, entries: list, root: QMenu, style: str) -> None:
    for item in entries:
        if item is None:
            menu.addSeparator()
            continue
        if "children" in item:
            children = item.get("children") or []
            if _leaf_count(children) > _PICKER_THRESHOLD:
                _add_pending_action(menu, item, root)
                continue
            label = item["label"].replace("&", "&&")
            action = QAction(label, menu)
            child = _build_menu(menu, children, root, style)
            child.setTitle(label)
            action.setMenu(child)
            menu.addAction(action)
            _apply_icon(action, item)
            if "checked" in item:
                action.setCheckable(True)
                action.setChecked(bool(item["checked"]))
            continue
        if item.get("danger"):
            _add_danger_action(menu, item, root)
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


def build_menu(parent: QWidget, items: list):
    """构建菜单：条目少用 QMenu；叶子超阈值改用 PickerPopup（独立 Qt.Tool 浮层）。"""
    Colors.refresh()
    if _leaf_count(items) > _PICKER_THRESHOLD:
        popup = PickerPopup(items, parent)
        popup.pending_entries = None
        return popup

    from app.utils import icons_rc as _icons_rc  # noqa: F401
    from app.utils import icons_light_rc as _icons_light_rc  # noqa: F401

    root = QMenu(parent)
    root.setProperty("tree_menu_root", True)
    root.pending_entries = None
    root.pending_point = None
    root.picked_index = None
    root.setWindowFlag(Qt.WindowType.FramelessWindowHint)
    root.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    root.setStyleSheet(_menu_style())
    _fill_menu(root, items, root, _menu_style())
    return root
