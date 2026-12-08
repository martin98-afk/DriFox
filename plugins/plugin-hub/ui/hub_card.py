# -*- coding: utf-8 -*-
"""PluginHubCard —— 左侧浮动卡「插件扩展」

数据面全部走能力池 ``plugin.entries``（与主程序侧栏同源，插件不自行重算分组）：
- ``grouped()``           → {"system": [...], "custom": [...]}，本卡只列 custom
- ``icon_path(plugin)``   → 当前主题图标
- ``activate(kind, key)`` → 按条目激活（sidebar 回调 / window 开关 / card 开关）
- ``move(kind, key, pos)``→ 卡片方位迁移（仅 card 类）
- ``set_pinned(plugin)``  → 固定到常驻区 / 取消固定

刷新时机：``EV_PLUGIN_ENTRIES_CHANGED``（条目增删/分组变化）、主题切换、卡片显示。
"""
from typing import Any, Dict, List, Optional

from PyQt5.QtCore import QSize, Qt
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import (
    QFrame,
    QGridLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from loguru import logger

from app.plugins.sdk import (
    EV_PLUGIN_ENTRIES_CHANGED,
    EV_THEME_CHANGED,
    Colors,
    caps_for,
    font_size_css,
    get_font_family_css,
    get_unified_scrollbar_style,
)

_PLUGIN = "plugin-hub"
_GAP = 6
_CELL_MIN_H = 72
_COLS = 2
# 与内置弹窗「创建自己的插件」同一段提示词：入口换了载体，行为保持一致
_CREATE_PROMPT = (
    "/plugin-creator 帮我创建一个插件：先问清我要的功能、入口形态"
    "（侧栏项/浮动卡/设置页）和需要哪些配置项，再按项目插件规范"
    "生成完整插件目录，并验证能正常加载。"
)
_POSITIONS = (("下", "bottom"), ("左", "left"), ("右", "right"), ("替换", "full"))


class PluginHubCard(QWidget):
    """用户插件入口卡（container="left"）"""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._api = None
        self._grid_items: List[QWidget] = []
        self._subscribed = False
        self.setAttribute(Qt.WA_TranslucentBackground)
        self._setup_ui()
        self._subscribe_events()
        self.reload()

    # ── 能力面 ──
    def _entries_api(self):
        """plugin.entries 能力入口（provider 返回 facade 工厂，调一次拿 dict）"""
        if self._api is None:
            self._api = caps_for("plugin.entries", plugin=_PLUGIN, surface="ui")
        try:
            return self._api() if callable(self._api) else None
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[plugin-hub] 取 plugin.entries 失败: {e}")
            return None

    def _custom_entries(self) -> List[Dict[str, Any]]:
        api = self._entries_api()
        grouped = (api or {}).get("grouped")
        if not callable(grouped):
            return []
        try:
            return list((grouped() or {}).get("custom") or [])
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[plugin-hub] 取 custom 分组失败: {e}")
            return []

    # ── 界面 ──
    def _setup_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        self._create_btn = QPushButton("＋   创建自己的插件", self)
        self._create_btn.setObjectName("hubCreate")
        self._create_btn.setCursor(Qt.PointingHandCursor)
        self._create_btn.setMinimumHeight(30)
        self._create_btn.clicked.connect(self._on_create_clicked)
        root.addWidget(self._create_btn)

        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._grid_host = QWidget(self._scroll)
        self._grid = QGridLayout(self._grid_host)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(_GAP)
        self._grid.setVerticalSpacing(_GAP)
        for col in range(_COLS):
            self._grid.setColumnStretch(col, 1)
        self._scroll.setWidget(self._grid_host)
        root.addWidget(self._scroll, 1)

    def _apply_styles(self):
        Colors.refresh()
        ff = get_font_family_css()
        fs = font_size_css(12)
        self.setStyleSheet("PluginHubCard { background: transparent; }")
        self._scroll.setStyleSheet(
            f"""
            QScrollArea {{ background: transparent; border: none; }}
            QScrollArea > QWidget > QWidget {{ background: transparent; }}
            {get_unified_scrollbar_style(6)}
            """
        )
        self._grid_host.setStyleSheet("background: transparent;")
        self._create_btn.setStyleSheet(
            f"QPushButton#hubCreate {{ background: transparent; border: none; border-radius: 6px;"
            f" color: {Colors.TEXT_SECONDARY}; text-align: left; padding-left: 8px;"
            f" {ff} {fs}; }}"
            f"QPushButton#hubCreate:hover {{ background: {Colors.HOVER_BG}; color: {Colors.TEXT_PRIMARY}; }}"
        )
        cell_qss = (
            f"QToolButton#hubCell {{ background: transparent; border: none; border-radius: 8px;"
            f" color: {Colors.TEXT_PRIMARY}; {ff} {fs}; padding: 6px 2px; }}"
            f"QToolButton#hubCell:hover {{ background: {Colors.HOVER_BG}; }}"
        )
        for item in self._grid_items:
            if isinstance(item, QToolButton):
                item.setStyleSheet(cell_qss)
            elif isinstance(item, QLabel):
                item.setStyleSheet(
                    f"QLabel#hubEmpty {{ color: {Colors.TEXT_MUTED}; background: transparent;"
                    f" {ff} {fs}; }}"
                )
        self._cell_qss = cell_qss

    def _clear_items(self):
        while self._grid.count():
            item = self._grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._grid_items = []

    def reload(self):
        """按当前 custom 条目重建网格（条目增删/主题切换/卡片显示时调用）"""
        entries = self._custom_entries()
        self._clear_items()
        self._apply_styles()
        if not entries:
            hint = QLabel("还没有安装额外插件\n点上方按钮可以让 AI 帮你创建一个", self._grid_host)
            hint.setObjectName("hubEmpty")
            hint.setAlignment(Qt.AlignCenter)
            hint.setWordWrap(True)
            hint.setStyleSheet(
                f"QLabel#hubEmpty {{ color: {Colors.TEXT_MUTED}; background: transparent; }}"
            )
            self._grid.addWidget(hint, 0, 0, 1, _COLS)
            self._grid_items.append(hint)
            return
        for idx, entry in enumerate(entries):
            cell = self._make_cell(entry)
            self._grid.addWidget(cell, idx // _COLS, idx % _COLS)
            self._grid_items.append(cell)
        # 行高收口：条目少时不留空白拉伸行
        self._grid.setRowStretch((len(entries) + _COLS - 1) // _COLS, 1)

    def _make_cell(self, entry: Dict[str, Any]) -> QToolButton:
        cell = QToolButton(self._grid_host)
        cell.setObjectName("hubCell")
        cell.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
        cell.setText(str(entry.get("title") or entry.get("key") or ""))
        cell.setIcon(self._entry_icon(entry))
        cell.setIconSize(QSize(22, 22))
        cell.setMinimumHeight(_CELL_MIN_H)
        cell.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        cell.setAutoRaise(True)
        cell.setCursor(Qt.PointingHandCursor)
        cell.setAttribute(Qt.WA_Hover, True)
        cell.setStyleSheet(getattr(self, "_cell_qss", ""))
        cell.setContextMenuPolicy(Qt.CustomContextMenu)
        cell.customContextMenuRequested.connect(
            lambda pos, e=entry, c=cell: self._show_entry_menu(e, c.mapToGlobal(pos))
        )
        cell.clicked.connect(lambda _checked=False, e=entry: self._activate_entry(e))
        return cell

    def _entry_icon(self, entry: Dict[str, Any]) -> QIcon:
        api = self._entries_api() or {}
        path = ""
        try:
            resolve = api.get("icon_path")
            if callable(resolve):
                path = str(resolve(entry.get("plugin_name") or "") or "")
        except Exception:  # noqa: BLE001
            path = ""
        if path:
            icon = QIcon(path)
            if not icon.isNull():
                return icon
        icons = caps_for("ui.icons", plugin=_PLUGIN, surface="ui")
        try:
            return icons.APPLICATION.icon()
        except Exception:  # noqa: BLE001
            return QIcon()

    # ── 交互 ──
    def _activate_entry(self, entry: Dict[str, Any]) -> None:
        api = self._entries_api() or {}
        activate = api.get("activate")
        if not callable(activate):
            return
        try:
            activate(entry.get("kind"), entry.get("key"))
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[plugin-hub] 激活条目 {entry.get('key')} 失败: {e}")

    def _show_entry_menu(self, entry: Dict[str, Any], global_pos) -> None:
        menu = QMenu(self)
        menu.setStyleSheet(self._menu_qss())
        if entry.get("kind") == "card":
            for label, container in _POSITIONS:
                action = menu.addAction(label)
                action.triggered.connect(
                    lambda _checked=False, c=container, e=entry: self._move_entry(e, c)
                )
            menu.addSeparator()
        plugin_name = str(entry.get("plugin_name") or "")
        if plugin_name:
            is_pinned = bool(entry.get("pinned"))
            pin_action = menu.addAction("取消固定" if is_pinned else "固定到常驻区")
            pin_action.triggered.connect(
                lambda _checked=False, n=plugin_name, p=is_pinned: self._pin_entry(n, not p)
            )
        try:
            menu.exec_(global_pos)
        finally:
            menu.deleteLater()

    def _move_entry(self, entry: Dict[str, Any], container: str) -> None:
        api = self._entries_api() or {}
        move = api.get("move")
        if not callable(move):
            return
        try:
            move(entry.get("kind"), entry.get("key"), container)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[plugin-hub] 迁移条目 {entry.get('key')} 方位失败: {e}")

    def _pin_entry(self, plugin_name: str, pinned: bool) -> None:
        api = self._entries_api() or {}
        set_pinned = api.get("set_pinned")
        if not callable(set_pinned):
            return
        try:
            set_pinned(plugin_name, pinned)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[plugin-hub] 固定标记写入失败 ({plugin_name}): {e}")

    def _on_create_clicked(self) -> None:
        writer = caps_for("input.write", plugin=_PLUGIN, surface="ui")
        if not callable(writer):
            return
        try:
            writer(_CREATE_PROMPT, append=True, focus=True)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[plugin-hub] 写入创建插件提示失败: {e}")

    # ── 主题 / 事件 ──
    def _menu_qss(self) -> str:
        Colors.refresh()
        return (
            f"QMenu {{ background: {Colors.CARD_BG.format(alpha=180)};"
            f" border: 1px solid {Colors.BORDER}; border-radius: 6px; padding: 4px; }}"
            f"QMenu::item {{ padding: 6px 20px; border-radius: 4px; color: {Colors.TEXT_PRIMARY};"
            f" {get_font_family_css()} {font_size_css(13)} }}"
            f"QMenu::item:selected {{ background: {Colors.HOVER_BG}; }}"
        )

    def refresh_style(self) -> None:
        """主题/字号刷新（宿主 ensure_theme_fresh 与 theme_changed 双入口）"""
        self.reload()

    def _subscribe_events(self) -> None:
        if self._subscribed:
            return
        events_api = caps_for("ui.events", plugin=_PLUGIN, surface="ui")
        try:
            events = events_api() if callable(events_api) else None
            subscribe = (events or {}).get("subscribe")
            if not callable(subscribe):
                return
            subscribe(EV_PLUGIN_ENTRIES_CHANGED, self._on_entries_changed)
            subscribe(EV_THEME_CHANGED, self._on_theme_changed)
            self._subscribed = True
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[plugin-hub] 订阅 UI 事件失败: {e}")

    def _on_entries_changed(self, **_payload) -> None:
        self.reload()

    def _on_theme_changed(self, **_payload) -> None:
        self.reload()

    def showEvent(self, event):
        super().showEvent(event)
        self.reload()
