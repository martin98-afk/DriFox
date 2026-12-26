# -*- coding: utf-8 -*-
"""PluginHubCard —— 左侧浮动卡「插件扩展」

数据面全部走能力池 ``plugin.entries``（与主程序侧栏同源，插件不自行重算分组）：
- ``grouped()``           → {"system": [...], "custom": [...]}，本卡只列 custom
- ``icon_path(plugin)``   → 当前主题图标
- ``activate(kind, key)`` → 按条目激活（sidebar 回调 / window 开关 / card 开关）
- ``move(kind, key, pos)``→ 卡片方位迁移（仅 card 类）
- ``set_pinned(plugin)``  → 固定到常驻区 / 取消固定

交互：点条目 → 激活目标并收起本卡（本卡是「选择器」，选完就该让位；目标若是
同侧 left 卡，CardManager 也会因同容器互斥先隐藏本卡，两条路径收敛到同一结果）。
关闭钮 → ``closed`` 信号，UIPluginRegistry 首建时已接 ``hide_card``。

刷新时机：``EV_PLUGIN_ENTRIES_CHANGED``（条目增删/分组变化）、主题切换、卡片显示。
"""
from typing import Any, Dict, List, Optional

from PyQt5.QtCore import QSize, Qt, pyqtSignal
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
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
from app.plugins.sdk import AppIcon, TransparentToolButton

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
_CARD_ID = "plugin-hub"
_GAP = 8
_CELL_MIN_H = 84
_COLS = 2
# 与内置弹窗「创建自己的插件」同一段提示词：入口换了载体，行为保持一致
_CREATE_PROMPT = (
    "/plugin-creator 帮我制作一个插件，先问清用途。按安装版流程使用 plugin_workspace 和随包接口说明，"
    "只在独立草稿目录制作和检查。不要读取当前项目或宿主源码，等我确认再安装。"
)
_POSITIONS = (("下", "bottom"), ("左", "left"), ("右", "right"), ("替换", "full"))

# 条目图标缓存：同一条目在多次重载里复用 QIcon，省掉重复读 SVG/位图
# （键含主题解析出的真实路径，深浅色切换天然分桶）
_ICON_CACHE: Dict[str, QIcon] = {}
_ICON_CACHE_MAX = 64


def _cached_icon(path: str) -> Optional[QIcon]:
    """按路径取缓存的 QIcon；空路径/加载失败返回 None（调用方回退默认图标）"""
    if not path:
        return None
    cached = _ICON_CACHE.get(path)
    if cached is not None:
        return cached
    icon = QIcon(path)
    if icon.isNull():
        return None
    if len(_ICON_CACHE) >= _ICON_CACHE_MAX:
        _ICON_CACHE.clear()
    _ICON_CACHE[path] = icon
    return icon


class PluginHubCard(QWidget):
    """用户插件入口卡（container="left"）"""

    # 页内关闭钮 / 选中条目后收起 → UIPluginRegistry 自动接 hide_card。
    # 必须是 Signal：注册表对 closed.connect(...) 有专门分支。
    closed = pyqtSignal()

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._api = None
        self._grid_items: List[QWidget] = []
        self._subscribed = False
        self._cell_qss = ""
        # 重载短路：条目签名 / 样式签名未变时直接跳过整树重建。
        # 首次显示前只铺骨架样式，格子留给 showEvent 那一轮建（原来
        # 构造时建一遍、showEvent 再全量重建一遍，首次点开白付一次）。
        self._dirty = True
        self._entry_sig: Optional[tuple] = None
        self._style_sig: Optional[tuple] = None
        self.setAttribute(Qt.WA_TranslucentBackground)
        self._setup_ui()
        self._subscribe_events()
        self._apply_styles()
        # 骨架样式已铺好：记下签名，首次 reload 只建格子，不重复铺样式
        self._style_sig = self._style_sig_now()

    def _close_self(self) -> None:
        """收起本卡

        主路径走 ``closed`` 信号（宿主首建时已接 ``CardManager.hide_card``，
        窗口作用域 GLOBAL_WINDOW_ID 正确）；信号无人接线时（热重载时序、
        测试宿主）退到注册表公开面 ``hide_floating_card_globally``。

        不用 ``ui.card.hide``：它的 host 解析成当前对话窗口，而本卡注册在
        GLOBAL_WINDOW_ID 下，``hide_card`` 会因找不到 card_id 而静默返回。
        """
        if self.receivers(self.closed) > 0:
            self.closed.emit()
            return
        try:
            from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

            UIPluginRegistry.get_instance().hide_floating_card_globally(_CARD_ID)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[plugin-hub] 隐藏自身失败: {e}")

    # ── 能力面 ──
    def _entries_api(self) -> Any:
        """plugin.entries 能力入口（provider 返回 facade 工厂，调一次拿 dict）"""
        if self._api is None:
            self._api = caps_for("plugin.entries", plugin=_PLUGIN, surface="ui")
        try:
            return self._api() if callable(self._api) else None
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[plugin-hub] 取 plugin.entries 失败: {e}")
            return None

    def _snapshot(self) -> tuple:
        """一次取齐能力面与当前 custom 条目（后续建格子复用同一份 api）"""
        api: Dict[str, Any] = self._entries_api() or {}
        grouped = api.get("grouped")
        if not callable(grouped):
            return api, []
        try:
            snap = grouped()
            custom = snap.get("custom") if isinstance(snap, dict) else None
            return api, list(custom or [])
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[plugin-hub] 取 custom 分组失败: {e}")
            return api, []

    @staticmethod
    def _entries_sig(entries: List[Dict[str, Any]]) -> tuple:
        """条目签名：驱动重建的全部可变字段（顺序敏感，pin 会改排序）"""
        return tuple(
            (
                str(e.get("kind") or ""),
                str(e.get("key") or ""),
                str(e.get("title") or ""),
                str(e.get("icon_path") or ""),
                str(e.get("badge") or ""),
                bool(e.get("pinned")),
            )
            for e in entries
        )

    @staticmethod
    def _style_sig_now() -> tuple:
        """样式签名：主题色 + 字体 + 字号（Colors.refresh 幂等，便宜）"""
        Colors.refresh()
        return (
            Colors.DIVIDER_COLOR,
            Colors.BORDER,
            Colors.HOVER_BG,
            Colors.HOVER_BG_STRONG,
            Colors.TAB_ACTIVE_BG,
            Colors.TEXT_PRIMARY,
            Colors.TEXT_SECONDARY,
            Colors.TEXT_MUTED,
            Colors.CARD_BG,
            get_font_family_css(),
            font_size_css(11),
            font_size_css(12),
            font_size_css(13),
        )

    # ── 界面 ──
    def _setup_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 10)
        root.setSpacing(0)

        # 头部一行：创建入口（左，占满）+ 计数 + 关闭钮（右）
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 8)
        head.setSpacing(4)

        self._create_btn = QPushButton(AppIcon.ADD.qicon(), "创建自己的插件", self)
        self._create_btn.setIconSize(QSize(16, 16))
        self._create_btn.setObjectName("hubCreate")
        self._create_btn.setCursor(Qt.PointingHandCursor)
        self._create_btn.setMinimumHeight(28)
        self._create_btn.clicked.connect(self._on_create_clicked)
        head.addWidget(self._create_btn, 1)

        self._count_label = QLabel("", self)
        self._count_label.setObjectName("hubCount")
        self._count_label.setAlignment(Qt.AlignCenter)
        head.addWidget(self._count_label, 0)

        self._close_btn = TransparentToolButton(self)
        self._close_btn.setIcon(AppIcon.CLOSE)
        self._close_btn.setIconSize(QSize(10, 10))
        self._close_btn.setFixedSize(24, 24)
        self._close_btn.setCursor(Qt.PointingHandCursor)
        self._close_btn.setToolTip("关闭插件扩展")
        self._close_btn.setAccessibleName("关闭插件扩展")
        # clicked(bool) 连无参槽会把 False 当实参传出，lambda 显式吞掉
        self._close_btn.clicked.connect(lambda *_a: self._close_self())
        head.addWidget(self._close_btn, 0)
        root.addLayout(head)

        self._divider = QFrame(self)
        self._divider.setObjectName("hubDivider")
        self._divider.setFixedHeight(1)
        root.addWidget(self._divider)

        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._grid_host = QWidget(self._scroll)
        self._grid = QGridLayout(self._grid_host)
        self._grid.setContentsMargins(0, 8, 0, 0)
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
        self._divider.setStyleSheet(f"QFrame#hubDivider {{ background: {Colors.DIVIDER_COLOR}; border: none; }}")
        self._create_btn.setStyleSheet(
            f"QPushButton#hubCreate {{ background: transparent; border: none; border-radius: 6px;"
            f" color: {Colors.TEXT_SECONDARY}; text-align: left; padding-left: 6px;"
            f" {ff} {font_size_css(13)}; }}"
            f"QPushButton#hubCreate:hover {{ background: {Colors.HOVER_BG}; color: {Colors.TEXT_PRIMARY}; }}"
            f"QPushButton#hubCreate:pressed {{ background: {Colors.TAB_ACTIVE_BG}; color: {Colors.TEXT_PRIMARY}; }}"
        )
        self._count_label.setStyleSheet(
            f"QLabel#hubCount {{ background: {Colors.HOVER_BG}; color: {Colors.TEXT_MUTED};"
            f" border-radius: 7px; padding: 0px 6px; {ff} {font_size_css(11)}; }}"
        )
        # 格子表面设在 cell 自身：祖先 panel 的 QSS 只继承字体，
        # 背景/hover 的绘制规则不进入 QToolButton 的绘制路径。
        cell_qss = (
            f"QToolButton#hubCell {{ background: transparent;"
            f" border: 1px solid {Colors.DIVIDER_COLOR}; border-radius: 8px;"
            f" color: {Colors.TEXT_PRIMARY}; {ff} {fs}; padding: 8px 4px; }}"
            f"QToolButton#hubCell:hover {{ background: {Colors.HOVER_BG_STRONG};"
            f" border-color: {Colors.BORDER}; }}"
            f"QToolButton#hubCell:pressed {{ background: {Colors.TAB_ACTIVE_BG};"
            f" border-color: {Colors.BORDER}; }}"
        )
        self._cell_qss = cell_qss
        # QScrollArea 的两根滚动条在宿主 polish 前不参与样式计算：构造期设好
        # 的 QSS 到首次显示时不会自动补到滚动条上，表现为系统原生 14px 宽条
        # + 上下箭头按钮（QSS 里的 6px 宽度与 add-line 高度 0 都没生效）。
        # 这里每次铺样式后显式重抛光，保证任何调用时机都落到最终形态。
        for _bar in (self._scroll.verticalScrollBar(), self._scroll.horizontalScrollBar()):
            if _bar is not None:
                _bar.style().unpolish(_bar)
                _bar.style().polish(_bar)
                _bar.updateGeometry()

    def _clear_items(self):
        while self._grid.count():
            item = self._grid.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._grid_items = []

    def reload(self):
        """按当前 custom 条目重建网格（条目增删/主题切换/卡片显示时调用）

        短路：条目签名与样式签名都没变时整树不动。开着关着反复点时，
        原来每次都要清空重建全部格子并逐个重设 QSS，是首开之后最主要的
        残余开销（条目越多越明显）。
        """
        style_sig = self._style_sig_now()
        api, entries = self._snapshot()
        entry_sig = self._entries_sig(entries)
        if (
            not self._dirty
            and entry_sig == self._entry_sig
            and style_sig == self._style_sig
        ):
            return
        self._dirty = False
        self._entry_sig = entry_sig
        style_changed = style_sig != self._style_sig
        self._style_sig = style_sig

        self._clear_items()
        if style_changed:
            self._apply_styles()
        self._count_label.setText(str(len(entries)) if entries else "")
        self._count_label.setVisible(bool(entries))
        if not entries:
            self._add_empty_hint()
            return
        icons = caps_for("ui.icons", plugin=_PLUGIN, surface="ui")
        for idx, entry in enumerate(entries):
            cell = self._make_cell(entry, api, icons)
            self._grid.addWidget(cell, idx // _COLS, idx % _COLS)
            self._grid_items.append(cell)
        # 行高收口：条目少时不留空白拉伸行
        self._grid.setRowStretch((len(entries) + _COLS - 1) // _COLS, 1)

    def _add_empty_hint(self) -> None:
        hint = QLabel("还没有安装额外插件\n点上方按钮可以让 AI 帮你创建一个", self._grid_host)
        hint.setObjectName("hubEmpty")
        hint.setAlignment(Qt.AlignCenter)
        hint.setWordWrap(True)
        hint.setStyleSheet(
            f"QLabel#hubEmpty {{ color: {Colors.TEXT_MUTED}; background: transparent;"
            f" {get_font_family_css()} {font_size_css(12)}; padding: 24px 8px; }}"
        )
        self._grid.addWidget(hint, 0, 0, 1, _COLS)
        self._grid_items.append(hint)

    def _make_cell(self, entry: Dict[str, Any], api: Dict[str, Any], icons) -> QToolButton:
        cell = QToolButton(self._grid_host)
        cell.setObjectName("hubCell")
        cell.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
        title = str(entry.get("title") or entry.get("key") or "")
        cell.setText(title)
        cell.setToolTip(title)
        cell.setIcon(self._entry_icon(entry, api, icons))
        cell.setIconSize(QSize(24, 24))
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

    def _entry_icon(self, entry: Dict[str, Any], api: Dict[str, Any], icons) -> QIcon:
        path = ""
        try:
            resolve = api.get("icon_path")
            if callable(resolve):
                path = str(resolve(entry.get("plugin_name") or "") or "")
        except Exception:  # noqa: BLE001
            path = ""
        icon = _cached_icon(path)
        if icon is not None:
            return icon
        try:
            return icons.APPLICATION.icon()
        except Exception:  # noqa: BLE001
            return QIcon()

    # ── 交互 ──
    def _activate_entry(self, entry: Dict[str, Any]) -> None:
        """激活条目并收起本卡

        本卡是「选择器」：选中即让位给目标（同侧 left 目标还会因同容器互斥
        先被 CardManager 隐藏，两条路径结果一致，hide 对已隐藏卡幂等）。
        """
        key = str(entry.get("key") or "")
        if not key or key == _CARD_ID:
            return
        api = self._entries_api() or {}
        activate = api.get("activate")
        if callable(activate):
            try:
                activate(entry.get("kind"), key)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[plugin-hub] 激活条目 {key} 失败: {e}")
                return
        self._close_self()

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
            return
        # 提示词已送进输入框：本卡让位，别挡着侧栏（与内置弹窗行为一致）
        self._close_self()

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
        self._dirty = True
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
        self._dirty = True
        self.reload()

    def _on_theme_changed(self, **_payload) -> None:
        self._dirty = True
        self.reload()

    def showEvent(self, event):
        super().showEvent(event)
        self.reload()
