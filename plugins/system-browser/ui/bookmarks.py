# -*- coding: utf-8 -*-
"""收藏管理 — 收藏面板 + 数据操作

H2 修复：_reload 走 AsyncDataLoader 后台线程，主线程不阻塞。

通过浏览器卡片的菜单 → 收藏夹 打开面板。
支持：打开收藏、删除收藏、从当前页添加收藏。
"""

from typing import List

from PyQt5.QtCore import QBuffer, QByteArray, QIODevice, QSize, Qt, pyqtSignal
from PyQt5.QtGui import QIcon, QPixmap
from PyQt5.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import FluentIcon

from .data import AsyncDataLoader, add_bookmark, remove_bookmark
from .panel_base import PageRowDelegate, _PanelMixin, build_footer, build_header, show_singleton_panel
from .theme import font_css, scrollbar_style, theme_colors


_ICON_PX = 32


def _elide_title(title: str, budget: int = 18) -> str:
    """按显示宽度估算截断：中文算 2、其余算 1，超预算末尾加省略号。

    QToolButton 默认是中省略（“北京还是…bili”），读不出站点名；
    这里自己截成尾部省略，全文仍放在 tooltip。
    """
    width = 0
    out = []
    for ch in title or "":
        w = 2 if ord(ch) > 0x2E80 else 1
        if width + w > budget:
            return "".join(out).rstrip() + "…"
        width += w
        out.append(ch)
    return title or ""


def icon_to_base64(icon) -> str:
    """QIcon → base64 PNG（收藏时持久化 favicon）"""
    if icon is None or icon.isNull():
        return ""
    pixmap = icon.pixmap(_ICON_PX, _ICON_PX)
    if pixmap.isNull():
        return ""
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.WriteOnly)
    pixmap.save(buf, "PNG")
    buf.close()
    return bytes(data.toBase64()).decode("ascii")


def icon_from_base64(text: str) -> QIcon:
    """base64 PNG → QIcon（空/坏数据返回空图标）"""
    if not text:
        return QIcon()
    try:
        raw = QByteArray.fromBase64(text.encode("ascii"))
    except Exception:
        return QIcon()
    pixmap = QPixmap()
    if not pixmap.loadFromData(raw, "PNG"):
        return QIcon()
    return QIcon(pixmap)


class BookmarkBar(QWidget):
    """地址栏下方的动态收藏栏，空间不足时把剩余项目放入溢出面板。"""

    open_url = pyqtSignal(str)

    def __init__(self, owner, parent=None):
        super().__init__(parent)
        self._owner = owner
        self._items: List[dict] = []
        self._visible_buttons = []
        self._overflow_items: List[dict] = []
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(8, 2, 8, 2)
        self._layout.setSpacing(4)
        self._more_btn = QToolButton(self)
        self._more_btn.setIcon(FluentIcon.MORE.qicon())
        self._more_btn.setToolTip("更多收藏")
        self._more_btn.clicked.connect(self._toggle_overflow)
        self._overflow = self._build_overflow(owner)
        self.setFixedHeight(34)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.hide()

    def _build_overflow(self, parent):
        panel = QFrame(parent)
        panel.setObjectName("bookmarkOverflow")
        panel.setFixedSize(280, 300)
        root = QVBoxLayout(panel)
        root.setContentsMargins(6, 6, 6, 6)
        scroll = QScrollArea(panel)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        body = QWidget(scroll)
        self._overflow_layout = QVBoxLayout(body)
        self._overflow_layout.setContentsMargins(0, 0, 0, 0)
        self._overflow_layout.setSpacing(2)
        self._overflow_layout.addStretch(1)
        scroll.setWidget(body)
        root.addWidget(scroll)
        self._overflow_scroll = scroll
        panel.hide()
        return panel

    def set_items(self, items):
        self._items = list(items)
        self.setVisible(bool(self._items))
        self._rebuild()

    def apply_theme(self):
        c = theme_colors(self._owner)
        button = (
            "QToolButton { border: none; border-radius: 6px; padding: 3px 10px;"
            f" {font_css(c['ff'], c['fs'] - 1)} color: {c['text']};"
            " background: transparent; text-align: left; }"
            f"QToolButton:hover {{ background: {c['hover']}; }}"
        )
        self.setStyleSheet(
            f"BookmarkBar {{ background: {c['surface']};"
            f" border-bottom: 1px solid {c['border']}; }}"
            + button
        )
        self._overflow.setStyleSheet(
            f"QFrame#bookmarkOverflow {{ background: {c['surface']}; border: 1px solid {c['border']}; border-radius: 8px; }}"
            + button
            + scrollbar_style(self._owner)
        )

    def _clear_layout(self):
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None and widget is not self._more_btn:
                widget.deleteLater()
        self._visible_buttons.clear()

    def _make_button(self, item, parent):
        title = item.get("title") or item.get("url") or "收藏"
        btn = QToolButton(parent)
        btn.setText(_elide_title(title))
        icon = icon_from_base64(item.get("icon", ""))
        if not icon.isNull():
            btn.setIcon(icon)
            btn.setIconSize(QSize(16, 16))
        btn.setToolTip(f"{title}\n{item.get('url', '')}")
        btn.setMaximumWidth(200)
        btn.clicked.connect(
            lambda checked=False, url=item.get("url", ""): self._open(url)
        )
        return btn

    def _rebuild(self):
        self._clear_layout()
        if not self._items:
            self._overflow.hide()
            return
        available = max(80, self.width() - 30)
        used = 0
        visible, overflow = [], []
        for item in self._items:
            probe = self._make_button(item, self)
            width = min(160, max(60, probe.sizeHint().width())) + self._layout.spacing()
            if used + width <= available:
                visible.append((item, probe))
                used += width
            else:
                probe.deleteLater()
                overflow.append(item)
        for item, button in visible:
            self._layout.addWidget(button)
            self._visible_buttons.append(button)
        self._overflow_items = overflow
        self._layout.addStretch(1)
        if overflow:
            self._layout.addWidget(self._more_btn)
            self._more_btn.show()
        else:
            self._more_btn.hide()
            self._overflow.hide()
        self._rebuild_overflow()
        self.apply_theme()

    def _rebuild_overflow(self):
        while self._overflow_layout.count() > 1:
            item = self._overflow_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        for bookmark in self._overflow_items:
            self._overflow_layout.insertWidget(
                self._overflow_layout.count() - 1,
                self._make_button(bookmark, self._overflow),
            )

    def _toggle_overflow(self):
        visible = not self._overflow.isVisible()
        if visible:
            anchor = self._more_btn.mapTo(
                self._owner, self._more_btn.rect().bottomRight()
            )
            x = max(8, anchor.x() - self._overflow.width())
            self._overflow.move(x, anchor.y() + 4)
            self._overflow.raise_()
        self._overflow.setVisible(visible)

    def _open(self, url):
        if url:
            self._overflow.hide()
            self.open_url.emit(url)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._rebuild()


class BookmarksPanel(QFrame, _PanelMixin):
    """收藏管理面板（卡片内嵌悬浮 QFrame，与历史/下载弹窗同格式）

    H2 修复：异步加载，统一基类 _PanelMixin。
    弹窗格式统一：原为 QDialog 独立窗口，现与历史面板一致 —
    浏览器卡片内悬浮、菜单按钮下方定位（owner._position_popup）。
    """

    open_url = pyqtSignal(str)

    def __init__(self, owner, parent=None):
        super().__init__(parent or owner)
        self._owner = owner
        self.setObjectName("bookmarksPanel")
        self._loader = AsyncDataLoader(self)
        self._items_cache: List[dict] = []
        self._setup_ui()

    def _setup_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        def _header_actions(header: QHBoxLayout, _colors):
            self._btn_add = QPushButton("收藏当前页", self)
            self._btn_add.clicked.connect(self._add_current)
            header.addWidget(self._btn_add)

        root.addLayout(
            build_header(
                self, self._owner, "收藏夹",
                icon=FluentIcon.BOOK_SHELF, actions=_header_actions,
            )
        )

        self._list = QListWidget(self)
        self._list.setIconSize(QSize(16, 16))
        self._list.setItemDelegate(PageRowDelegate(self._list))
        self._list.itemDoubleClicked.connect(self._open_item)
        root.addWidget(self._build_results(), 1)

        def _footer_actions(footer: QHBoxLayout):
            self._btn_open = QPushButton("打开", self)
            self._btn_delete = QPushButton("删除", self)
            self._btn_open.clicked.connect(self._open_selected)
            self._btn_delete.clicked.connect(self._delete_selected)
            self._list.itemSelectionChanged.connect(self._update_selection)
            self._update_selection()
            footer.addWidget(self._btn_open)
            footer.addWidget(self._btn_delete)

        root.addLayout(build_footer(_footer_actions))

        from .panel_base import apply_panel_theme
        apply_panel_theme(self, self._owner)

    def _update_selection(self):
        selected = bool(self._list.selectedItems())
        self._btn_open.setEnabled(selected)
        self._btn_delete.setEnabled(selected)

    def _list_query(self):
        return "bookmarks", {"limit": 500}

    def _render_items(self):
        """同步渲染缓存到 QListWidget"""
        self._list.clear()
        if not self._items_cache:
            self._show_message("还没有收藏\n浏览网页时可按 Ctrl+D 收藏当前页")
            return
        for bm in self._items_cache:
            title = bm.get("title") or bm.get("url")
            item = QListWidgetItem(title)
            icon = icon_from_base64(bm.get("icon", ""))
            if not icon.isNull():
                item.setIcon(icon)
            item.setData(Qt.UserRole, bm.get("url"))
            item.setToolTip(bm.get("url"))
            self._list.addItem(item)

    def _add_current(self):
        view = self._owner._current_view()
        if view is None:
            return
        url = view.url().toString()
        if not url or url == "about:blank":
            return
        idx = self._owner._tab_bar.currentIndex()
        title = self._owner._views[idx].get("title", "")
        add_bookmark(url, title, icon=icon_to_base64(view.icon()))
        self._reload()
        self._notify_owner_refresh()

    def _notify_owner_refresh(self):
        """同步刷新卡片顶部收藏栏（收藏栏与面板各持一套数据）"""
        refresh = getattr(self._owner, "_refresh_bookmarks", None)
        if callable(refresh):
            refresh()

    def _open_item(self, item):
        self._open_url(item)

    def _open_selected(self):
        item = self._list.currentItem()
        if item:
            self._open_url(item)

    def _open_url(self, item):
        url = item.data(Qt.UserRole)
        if url:
            self._owner._new_tab(url)
            self.hide()  # 与历史面板一致：打开后收起悬浮面板

    def _delete_selected(self):
        item = self._list.currentItem()
        if item:
            url = item.data(Qt.UserRole)
            if url:
                remove_bookmark(url)
            self._reload()
            self._notify_owner_refresh()

    def keyPressEvent(self, event):
        # 列表焦点下的 Delete 与底部「删除」按钮同路径；mac 的 ⌘⌫ 由
        # app/utils/mac_text_keys 守卫转成 Delete 后冒泡到此。
        if event.key() == Qt.Key_Delete:
            self._delete_selected()
            return
        super().keyPressEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        from .panel_base import apply_panel_theme
        apply_panel_theme(self, self._owner)


def show_bookmarks_panel(owner):
    """从浏览器卡片打开收藏面板（单例复用 + 主题刷新 + 卡片内定位）

    与历史/下载面板同格式：position=True → owner._position_popup 在
    菜单按钮下方定位，卡片内悬浮显示。
    """
    show_singleton_panel(
        owner, "_bookmarks_panel",
        factory=lambda o: BookmarksPanel(o, o),
        position=True,
    )
