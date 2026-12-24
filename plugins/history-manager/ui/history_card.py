# -*- coding: utf-8 -*-
"""历史会话卡片 - 当前会话列表 + 归档会话列表

归属 ``history-manager`` 插件（原 ``app/widgets/cards/settings/history_card.py``）。
通用辅助 ``format_relative_time`` / ``get_message_preview`` 已上移到
``app.utils.session_preview``（消息卡片等非历史模块也复用），此处仅转引，
保持 ``from .history_card import get_message_preview`` 的旧导入路径可用。
"""

import datetime
import json
import os
from typing import Dict, List, Optional

from PyQt5.QtCore import Qt, QTimer, pyqtSignal, QThread, pyqtSlot
from PyQt5.QtGui import QColor, QDragEnterEvent, QFontMetrics
from PyQt5.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
    QFrame,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    MaskDialogBase,
    PushButton,
    SimpleCardWidget,
    TransparentToolButton,
)
from qfluentwidgets import FluentIcon
from app.plugins.sdk import caps_for

from app.plugins.sdk import ElidedLabel as _ElidedLabel

icons = caps_for("ui.icons", plugin="history-manager", surface="ui") or FluentIcon

# ── 分页常量 ──
_PAGE_SIZE = 30  # 每页显示的会话数（含当前会话）

# 项目过滤器哨兵值（HistoryPage 项目切换器语义）
_PROJECT_ALL = "__all__"  # 全部项目混合视图


def _caps(cap_id):
    """取某能力（无 ctx 场景统一走 sdk 的 caps_for，host 由宿主解析）。

    原实现自建 ``host=None`` 池并自报 ``declared={cap_id, ...}``：等于插件给
    自己发权限，manifest 声明永不生效，`window.*` 这类吃 host 的能力还恒为空。
    """
    from app.plugins.sdk import caps_for

    return caps_for(cap_id)


def split_pinned_entries(entries: List[tuple], exclude_index: Optional[int] = None) -> tuple:
    """拆分置顶/非置顶条目（纯函数，供置顶分组与单测使用）

    Args:
        entries: [(original_index, session)]；session 需含 pinned 字段（缺省 False）
        exclude_index: 剔除的 original_index（当前会话已在顶部独立区显示，需排除防重复）

    Returns:
        (pinned, rest)：pinned 组内按 last_time 降序；rest 保持入参相对顺序
    """
    pinned = [(i, s) for i, s in entries if i != exclude_index and s.get("pinned")]
    rest = [(i, s) for i, s in entries if i == exclude_index or not s.get("pinned")]
    pinned.sort(key=lambda x: x[1].get("last_time", ""), reverse=True)
    return pinned, rest


from app.plugins.sdk import apply_font_size_to_widget, bind_theme_qss, font_size_css
from app.plugins.sdk import Colors, format_relative_time, get_font_family_css, get_icon, get_message_preview
from app.plugins.sdk import get_ui_font_size, scale_font_size


class _UrlImportThread(QThread):
    """后台线程：从 URL 拉取并校验导入内容，避免最长 30s 的同步请求冻结 UI。

    finished 信号携带 (content, error)，二者有且仅有一个非空。
    """

    finished = pyqtSignal(str, str)

    def __init__(self, url: str):
        super().__init__()
        self._url = url

    def run(self):
        try:
            import requests

            resp = requests.get(self._url, timeout=30)
            resp.raise_for_status()
            content = resp.text
            # 验证是否是有效的 JSON
            json.loads(content)
            self.finished.emit(content, "")
        except json.JSONDecodeError:
            self.finished.emit("", "URL内容不是有效的JSON格式")
        except Exception as e:
            self.finished.emit("", f"无法从URL获取数据: {e}")


def _matches_search(session: Dict, search_text: str, pinyin_cache: dict = None) -> bool:
    """检查会话是否匹配搜索文本（支持拼音搜索）

    Args:
        session: 会话数据
        search_text: 搜索文本
        pinyin_cache: 拼音缓存字典 {session_id: {"pinyin": str, "initials": str}}，
                      传入后可避免重复计算
    """
    if not search_text:
        return True
    search_lower = search_text.lower().replace(" ", "")
    if not search_lower:
        return True

    title = session.get("title", "") or ""
    preview = session.get("preview", "") or ""

    # 1. 直接子串匹配（快速路径，不走拼音）
    if search_lower in title.lower() or search_lower in preview.lower():
        return True

    # 2. 拼音匹配（尝试从缓存读取，避免重复计算）
    session_id = session.get("session_id", "")
    try:
        # 内存治理(#21-B)：pypinyin 惰性导入，避免模块加载即常驻拼音词典内存。
        # 必须放在 try 内——导入失败（依赖缺失）时降级为纯子串匹配，
        # 不能把 ImportError 抛给调用方（列表推导里的调用点无异常保护）。
        from pypinyin import lazy_pinyin

        if pinyin_cache is not None and session_id:
            cached = pinyin_cache.get(session_id)
            if cached:
                title_pinyin = cached.get("title_pinyin", "")
                preview_pinyin = cached.get("preview_pinyin", "")
                title_initials = cached.get("title_initials", "")
                preview_initials = cached.get("preview_initials", "")
            else:
                title_pinyin = "".join(lazy_pinyin(title)).lower()
                preview_pinyin = "".join(lazy_pinyin(preview)).lower()
                title_initials = "".join(p[0] for p in lazy_pinyin(title) if p).lower()
                preview_initials = "".join(p[0] for p in lazy_pinyin(preview) if p).lower()
                pinyin_cache[session_id] = {
                    "title_pinyin": title_pinyin,
                    "preview_pinyin": preview_pinyin,
                    "title_initials": title_initials,
                    "preview_initials": preview_initials,
                }
        else:
            title_pinyin = "".join(lazy_pinyin(title)).lower()
            preview_pinyin = "".join(lazy_pinyin(preview)).lower()
            title_initials = "".join(p[0] for p in lazy_pinyin(title) if p).lower()
            preview_initials = "".join(p[0] for p in lazy_pinyin(preview) if p).lower()

        if search_lower in title_pinyin or search_lower in preview_pinyin:
            return True
        if search_lower in title_initials or search_lower in preview_initials:
            return True
    except Exception:
        pass

    # 3. worktree 分支名匹配（目录名作为分支名）
    worktree_path = session.get("worktree_path", "") or ""
    if worktree_path:
        branch_name = os.path.basename(worktree_path.rstrip("/\\"))
        if search_lower in branch_name.lower():
            return True

    return False


def _style_history_title(label, selected, size, family):
    weight = "font-weight: bold;" if selected else ""
    label.setStyleSheet(
        f"color: {Colors.TEXT_PRIMARY}; font-size: {size}px; {weight} background: transparent; {family}"
    )
    # 同一字号的粗体与常规字体可能相差一个像素，选择状态切换时保持行高。
    label.ensurePolished()
    font = label.font()
    font.setBold(not selected)
    label.setMinimumHeight(max(label.fontMetrics().height(), QFontMetrics(font, label).height()))


class _HistoryItemCard(QFrame):
    """历史会话条目（行式）：双行文本 + 右侧时间，hover 时时间换操作按钮"""

    sessionClicked = pyqtSignal(int)
    deleteRequested = pyqtSignal(int)
    pinToggleRequested = pyqtSignal(int, bool)  # (index, 目标状态)
    moveToProjectRequested = pyqtSignal(int, str)  # (index, 目标项目)

    def __init__(
        self,
        index: int,
        title: str,
        last_time: str,
        message_count: int,
        is_current: bool,
        preview: str = "",
        worktree_branch: str = "",
        pinned: bool = False,
        project: str = "",
        show_project: bool = False,
        menu_provider=None,
        parent=None,
    ):
        super().__init__(parent)
        self._index = index
        self._is_current = is_current
        self._is_editing = False
        self._session_id = None  # 用于缓存匹配
        self._worktree_branch = worktree_branch
        self._pinned = pinned
        self._project = project
        self._menu_provider = menu_provider
        self.setCursor(Qt.PointingHandCursor)
        self.setObjectName("historyItemCard")

        # 批量读取颜色 token 和字体尺寸
        Colors.refresh()
        self._font_family = get_font_family_css()
        self._font_size = scale_font_size(13)
        self._caption_size = scale_font_size(11)

        h = QHBoxLayout(self)
        h.setContentsMargins(8, 4, 6, 4)
        h.setSpacing(6)

        body = QVBoxLayout()
        body.setSpacing(1)
        self._body = body

        title_row = QHBoxLayout()
        title_row.setSpacing(4)
        prefix = "📌 " if pinned else ""
        self.title_label = _ElidedLabel(f"{prefix}{title}", self)
        self._apply_title_style()
        title_row.addWidget(self.title_label, 1)

        # worktree 分支标记（沿用既有语义：仅非主分支显示）
        self._branch_label = CaptionLabel("", self)
        self._branch_label.setStyleSheet(
            f"color: {Colors.ACCENT_WARM}; background-color: {Colors.TAB_ACTIVE_BG};"
            f" border-radius: 3px; padding: 0px 4px; font-size: {self._caption_size - 1}px; {self._font_family}"
        )
        self._branch_label.setVisible(bool(worktree_branch))
        if worktree_branch:
            self._branch_label.setText(f"🌿 {worktree_branch}")
        title_row.addWidget(self._branch_label, 0)

        # 项目标签（仅「全部项目」视图显示）
        self._project_label = CaptionLabel("", self)
        self._project_label.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background-color: {Colors.HOVER_BG};"
            f" border-radius: 3px; padding: 0px 4px; font-size: {self._caption_size - 1}px; {self._font_family}"
        )
        title_row.addWidget(self._project_label, 0)
        body.addLayout(title_row)

        # 预览行
        self._preview_label: Optional[_ElidedLabel] = None
        if preview:
            self._ensure_preview_label(preview)

        h.addLayout(body, 1)

        # 右侧相对时间（hover 时隐藏、换操作按钮）
        self.meta_label = CaptionLabel(format_relative_time(last_time), self)
        self.meta_label.setStyleSheet(
            f"color: {Colors.TEXT_SECONDARY}; font-size: {self._caption_size}px; {self._font_family}"
        )
        h.addWidget(self.meta_label, 0, Qt.AlignVCenter)

        # hover 浮现的操作按钮（与 meta_label 同位置互斥显隐）
        self._btns = QWidget(self)
        btns_layout = QHBoxLayout(self._btns)
        btns_layout.setContentsMargins(0, 0, 0, 0)
        btns_layout.setSpacing(0)
        self.pin_btn = TransparentToolButton(get_icon("取消置顶" if pinned else "置顶"), self._btns)
        self.pin_btn.setToolTip("取消置顶" if pinned else "置顶")
        self.pin_btn.setFixedSize(22, 22)
        self.pin_btn.clicked.connect(lambda: self.pinToggleRequested.emit(self._index, not self._pinned))
        btns_layout.addWidget(self.pin_btn)
        self.delete_btn = TransparentToolButton(get_icon("归档"), self._btns)
        self.delete_btn.setToolTip("归档")
        self.delete_btn.setFixedSize(22, 22)
        self.delete_btn.clicked.connect(lambda: self.deleteRequested.emit(self._index))
        btns_layout.addWidget(self.delete_btn)
        self._btns.hide()
        h.addWidget(self._btns, 0, Qt.AlignVCenter)

        self._apply_style()
        self._update_project_label(show_project)

    # ── 样式 ──

    def _apply_style(self):
        """行式样式：当前会话左色条 + 淡底；普通行透明，hover 微底色"""
        Colors.refresh()
        if self._is_current:
            self.setStyleSheet(
                f"QFrame#historyItemCard {{ background-color: {Colors.SELECTED_BG};"
                f" border-left: 3px solid {Colors.TEXT_ACCENT}; border-radius: 4px; }}"
                f"QFrame#historyItemCard:hover {{ background-color: {Colors.TAB_ACTIVE_BG}; }}"
            )
        else:
            self.setStyleSheet(
                "QFrame#historyItemCard { background-color: transparent; border: none; border-radius: 4px; }"
                f"QFrame#historyItemCard:hover {{ background-color: {Colors.HOVER_BG}; }}"
            )

    def _apply_title_style(self):
        """标题样式（当前会话加粗；构造与主题刷新共用）"""
        _style_history_title(self.title_label, self._is_current, self._font_size, self._font_family)

    def refresh_style(self):
        """主题切换后重刷行样式（颜色在构造时已固化为 f-string，需在此重建）"""
        Colors.refresh()
        self._apply_style()
        self._apply_title_style()
        self._branch_label.setStyleSheet(
            f"color: {Colors.ACCENT_WARM}; background-color: {Colors.TAB_ACTIVE_BG};"
            f" border-radius: 3px; padding: 0px 4px; font-size: {self._caption_size - 1}px; {self._font_family}"
        )
        self._project_label.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background-color: {Colors.HOVER_BG};"
            f" border-radius: 3px; padding: 0px 4px; font-size: {self._caption_size - 1}px; {self._font_family}"
        )
        self.meta_label.setStyleSheet(
            f"color: {Colors.TEXT_SECONDARY}; font-size: {self._caption_size}px; {self._font_family}"
        )
        if self._preview_label is not None:
            self._preview_label.setStyleSheet(
                f"color: {Colors.TEXT_MUTED}; font-size: {self._caption_size}px; {self._font_family}"
            )

    def _update_project_label(self, show_project: bool):
        """项目小标签显隐（仅全部项目视图且有项目名时显示）"""
        text = f"📁 {self._project}" if show_project and self._project else ""
        self._project_label.setText(text)
        self._project_label.setVisible(bool(text))

    def _ensure_preview_label(self, text: str):
        """预览行（标题行下方独立一行，空文本时隐藏）"""
        if self._preview_label is None:
            self._preview_label = _ElidedLabel("", self)
            self._preview_label.setStyleSheet(
                f"color: {Colors.TEXT_MUTED}; font-size: {self._caption_size}px; {self._font_family}"
            )
            self._body.addWidget(self._preview_label)
        self._preview_label.setText(text)
        self._preview_label.setVisible(bool(text))

    # ── hover：时间 ↔ 操作按钮互斥 ──

    def enterEvent(self, event):  # noqa: N802 (Qt 命名)
        if not self._is_editing:
            self.meta_label.hide()
            self._btns.show()
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802 (Qt 命名)
        self._btns.hide()
        self.meta_label.show()
        super().leaveEvent(event)

    # ── 右键菜单（菜单构建委托 HistoryCard 注入的 provider，项目列表集中持有） ──

    def contextMenuEvent(self, event):
        if self._menu_provider is not None:
            self._menu_provider(self, event.globalPos())
            event.accept()
        else:
            super().contextMenuEvent(event)

    # ── 数据更新 ──

    def update_data(
        self,
        index: int,
        title: str,
        last_time: str,
        message_count: int,
        is_current: bool,
        preview: str = "",
        worktree_branch: str = "",
        pinned: bool = False,
        project: str = "",
        show_project: bool = False,
    ):
        """原地更新卡片数据（增量复用关键路径，字段级 diff 避免 QSS 重设）"""
        self._index = index

        # 标题变化（含置顶前缀变化）
        prefix_changed = self._pinned != pinned
        self._pinned = pinned
        if getattr(self.title_label, "_full_text", "") != title or prefix_changed:
            self.title_label.setText(f"{'📌 ' if pinned else ''}{title}")

        # 活跃状态变化 → 重设样式
        if self._is_current != is_current:
            self._is_current = is_current
            self._apply_style()
            self._apply_title_style()

        # 元信息变化
        self.meta_label.setText(format_relative_time(last_time))

        # worktree 分支变化
        self._worktree_branch = worktree_branch
        self._branch_label.setText(f"🌿 {worktree_branch}" if worktree_branch else "")
        self._branch_label.setVisible(bool(worktree_branch))

        # 项目标签变化
        self._project = project
        self._update_project_label(show_project)

        # 置顶按钮提示与图标跟随状态（带右下划线的取消置顶图标直观表达「点击=取消」）
        self.pin_btn.setIcon(get_icon("取消置顶" if pinned else "置顶"))
        self.pin_btn.setToolTip("取消置顶" if pinned else "置顶")

        # 预览变化
        self._ensure_preview_label(preview)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and not self._is_editing:
            self.sessionClicked.emit(self._index)
        super().mousePressEvent(event)


class _ArchivedItemCard(QFrame):
    """归档会话条目（行式，与 _HistoryItemCard 同构）：恢复 / 彻底删除"""

    restored = pyqtSignal(str)  # 文件路径
    permanentlyDeleted = pyqtSignal(str)  # 文件路径

    def __init__(
        self,
        file_path: str,
        title: str,
        session_id: str,
        last_time: str,
        message_count: int = 0,
        preview: str = "",
        project: str = "",
        parent=None,
    ):
        super().__init__(parent)
        self._file_path = file_path
        self._title = title
        self._session_id = session_id
        self._is_editing = False
        self._message_count = message_count
        self._project = project
        self.setCursor(Qt.PointingHandCursor)
        self.setObjectName("archivedItemCard")

        h = QHBoxLayout(self)
        h.setContentsMargins(8, 4, 6, 4)
        h.setSpacing(6)

        body = QVBoxLayout()
        body.setSpacing(1)
        self._body = body

        title_row = QHBoxLayout()
        title_row.setSpacing(4)
        self.title_label = _ElidedLabel(f"📦 {title}", self)
        self.title_label.setStyleSheet(
            f"color: {Colors.TEXT_PRIMARY}; font-size: {scale_font_size(13)}px;"
            f" background: transparent; {get_font_family_css()}"
        )
        title_row.addWidget(self.title_label, 1)

        # 项目标签（归档会话显示原项目）
        self._project_label = CaptionLabel("", self)
        self._project_label.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background-color: {Colors.HOVER_BG};"
            f" border-radius: 3px; padding: 0px 4px; font-size: {scale_font_size(11)}px; {get_font_family_css()}"
        )
        title_row.addWidget(self._project_label, 0)
        body.addLayout(title_row)

        # 预览行
        self._preview_label: Optional[_ElidedLabel] = None
        if preview:
            self._init_preview_label(preview)

        h.addLayout(body, 1)

        # 右侧元信息（相对时间 [+ 轮次]），hover 时隐藏换操作按钮
        caption_size = scale_font_size(11)
        rel_time = format_relative_time(last_time)
        meta_text = rel_time
        if message_count > 0:
            meta_text += f" · {message_count} 轮"
        self.meta_label = CaptionLabel(meta_text, self)
        self.meta_label.setStyleSheet(
            f"color: {Colors.TEXT_SECONDARY}; font-size: {caption_size}px; {get_font_family_css()}"
        )
        h.addWidget(self.meta_label, 0, Qt.AlignVCenter)

        # hover 浮现的操作按钮
        self._btns = QWidget(self)
        btns_layout = QHBoxLayout(self._btns)
        btns_layout.setContentsMargins(0, 0, 0, 0)
        btns_layout.setSpacing(0)
        self.delete_btn = TransparentToolButton(icons.DELETE, self._btns)
        self.delete_btn.setToolTip("彻底删除")
        self.delete_btn.setFixedSize(22, 22)
        self.delete_btn.clicked.connect(lambda: self.permanentlyDeleted.emit(self._file_path))
        btns_layout.addWidget(self.delete_btn)
        self._btns.hide()
        h.addWidget(self._btns, 0, Qt.AlignVCenter)

        self._apply_style()
        self._update_project_label()

    # ── 样式 ──

    def _apply_style(self):
        """行式样式：普通行透明 + hover 微底色"""
        Colors.refresh()
        self.setStyleSheet(
            "QFrame#archivedItemCard { background-color: transparent; border: none; border-radius: 4px; }"
            f"QFrame#archivedItemCard:hover {{ background-color: {Colors.HOVER_BG}; }}"
        )

    def refresh_style(self):
        """主题切换后重刷行样式（颜色在构造时已固化，需在此重建）"""
        Colors.refresh()
        self._apply_style()
        caption = scale_font_size(11)
        self.title_label.setStyleSheet(
            f"color: {Colors.TEXT_PRIMARY}; font-size: {scale_font_size(13)}px;"
            f" background: transparent; {get_font_family_css()}"
        )
        self._project_label.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background-color: {Colors.HOVER_BG};"
            f" border-radius: 3px; padding: 0px 4px; font-size: {caption - 1}px; {get_font_family_css()}"
        )
        self.meta_label.setStyleSheet(
            f"color: {Colors.TEXT_SECONDARY}; font-size: {caption}px; {get_font_family_css()}"
        )
        if self._preview_label is not None:
            self._preview_label.setStyleSheet(
                f"color: {Colors.TEXT_MUTED}; font-size: {caption}px; {get_font_family_css()}"
            )

    def _update_project_label(self):
        """项目标签显隐（有项目名才显示）"""
        text = f"📁 {self._project}" if self._project else ""
        self._project_label.setText(text)
        self._project_label.setVisible(bool(text))

    def _init_preview_label(self, text: str):
        """预览行（标题行下方独立一行）"""
        self._preview_label = _ElidedLabel(text, self)
        self._preview_label.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; font-size: {scale_font_size(11)}px; {get_font_family_css()}"
        )
        self._body.addWidget(self._preview_label)

    # ── hover：时间 ↔ 操作按钮互斥 ──

    def enterEvent(self, event):  # noqa: N802 (Qt 命名)
        if not self._is_editing:
            self.meta_label.hide()
            self._btns.show()
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802 (Qt 命名)
        self._btns.hide()
        self.meta_label.show()
        super().leaveEvent(event)

    # ── 数据更新 ──

    def update_data(
        self,
        file_path: str,
        title: str,
        session_id: str,
        last_time: str,
        message_count: int = 0,
        preview: str = "",
        project: str = "",
    ):
        """原地更新归档条目数据"""
        self._file_path = file_path
        self._session_id = session_id

        if getattr(self.title_label, "_full_text", "") != title:
            self.title_label.setText(f"📦 {title}")

        rel_time = format_relative_time(last_time)
        meta_text = rel_time
        if message_count > 0:
            meta_text += f" · {message_count} 轮"
        self.meta_label.setText(meta_text)

        # 预览更新
        if self._preview_label is None:
            if preview:
                self._init_preview_label(preview)
        else:
            self._preview_label.setText(preview)
            self._preview_label.setVisible(bool(preview))

        # 项目标签更新
        self._project = project
        self._update_project_label()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and not self._is_editing:
            # 单击也可以恢复会话
            self.restored.emit(self._file_path)
        super().mousePressEvent(event)


class _HistorySectionHeader(QLabel):
    def __init__(self, text: str, count: int = 0, parent=None):
        super().__init__(parent)
        display_text = text if count == 0 else f"{text} ({count})"
        self.setText(display_text)
        self._apply_style()

    def _apply_style(self):
        """应用/刷新样式（支持主题切换时重刷）

        走主题 QSS 登记而非一次性 setStyleSheet：宿主 / 页面重放子树时
        自动带上本控件，不依赖上层 refresh_style 的枚举清单。
        """
        bind_theme_qss(
            self,
            lambda c: f"""
            color: {c.TEXT_SECONDARY};
            {get_font_family_css()} font-size: {scale_font_size(12)}px;
            font-weight: bold;
            padding: 4px 2px;
            """,
        )


class _TeamGroupCard(QFrame):
    """团队对话合并条目（行式，与普通/归档会话行同款式）

    方案 A（M4）：取消顶部团队分组区，团队会话在普通列表内按 run_id 合并为
    单一条目（数据层 merge_team=True 提供），此处渲染该条目：
    - 标题行：展开箭头 + 👥 团队任务名 + 成员/轮数小标签（一眼识别团队）
    - 预览行：团队首问（样式与普通会话行一致）
    - 右侧：相对时间，hover 时换「恢复团队 / 归档」图标按钮
    - 展开区：点击行切换成员展开/收起；展开后渲染成员行
      （角色胶囊 + 标题 + 相对时间），点击成员行 → memberSelected(session_record)
    """

    restoreRequested = pyqtSignal(str)  # run_id
    archiveRequested = pyqtSignal(str)  # run_id
    memberSelected = pyqtSignal(dict)  # 成员 session_record

    def __init__(self, group: Dict, parent=None, is_current: bool = False):
        super().__init__(parent)
        self._run_id = group.get("team_run_id") or ""
        self._members: List[Dict] = []
        self._members_visible = False
        self._last_time = group.get("last_time", "")
        # 当前会话标识：本窗口正打开的会话属于该团队成员时置 True（与普通会话
        # 行 _is_current 同语义），由渲染队列 / _sync_current_highlight 驱动。
        self._is_current = bool(is_current)
        self.setCursor(Qt.PointingHandCursor)
        self.setObjectName("teamGroupCard")

        Colors.refresh()
        self._font_family = get_font_family_css()
        self._font_size = scale_font_size(13)
        self._caption_size = scale_font_size(11)

        h = QHBoxLayout(self)
        h.setContentsMargins(8, 4, 6, 4)
        h.setSpacing(6)

        body = QVBoxLayout()
        body.setSpacing(1)
        self._body = body

        # 标题行：展开箭头 + 👥 团队任务名 + 成员/轮数小标签
        title_row = QHBoxLayout()
        title_row.setSpacing(4)
        self._arrow_label = QLabel("▸", self)
        self._arrow_label.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; font-size: {self._caption_size}px; background: transparent;"
            f" {self._font_family}"
        )
        self._arrow_label.setFixedWidth(12)
        title_row.addWidget(self._arrow_label, 0)

        self.title_label = _ElidedLabel("", self)
        title_row.addWidget(self.title_label, 1)

        # 成员/轮数小标签（胶囊样式，与分支/项目标签同款）
        self.meta_label = CaptionLabel("", self)
        self.meta_label.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background-color: {Colors.HOVER_BG};"
            f" border-radius: 3px; padding: 0px 4px; font-size: {self._caption_size - 1}px; {self._font_family}"
        )
        title_row.addWidget(self.meta_label, 0)
        body.addLayout(title_row)

        # 预览行（团队首问，样式与普通会话行一致）
        self._preview_label: Optional[_ElidedLabel] = None
        self._ensure_preview_label(group.get("preview", "") or "")

        h.addLayout(body, 1)

        # 右侧相对时间（hover 时隐藏、换操作按钮）
        self.time_label = CaptionLabel(format_relative_time(self._last_time), self)
        self.time_label.setStyleSheet(
            f"color: {Colors.TEXT_SECONDARY}; font-size: {self._caption_size}px; {self._font_family}"
        )
        h.addWidget(self.time_label, 0, Qt.AlignVCenter)

        # hover 浮现操作按钮（与时间同位置互斥）：恢复团队 + 归档
        self._btns = QWidget(self)
        btns_layout = QHBoxLayout(self._btns)
        btns_layout.setContentsMargins(0, 0, 0, 0)
        btns_layout.setSpacing(0)
        self.restore_btn = TransparentToolButton(icons.PLAY, self._btns)
        self.restore_btn.setToolTip("恢复团队")
        self.restore_btn.setFixedSize(22, 22)
        self.restore_btn.clicked.connect(lambda: self.restoreRequested.emit(self._run_id))
        btns_layout.addWidget(self.restore_btn)
        self.archive_btn = TransparentToolButton(get_icon("归档"), self._btns)
        self.archive_btn.setToolTip("归档该团队")
        self.archive_btn.setFixedSize(22, 22)
        self.archive_btn.clicked.connect(lambda: self.archiveRequested.emit(self._run_id))
        btns_layout.addWidget(self.archive_btn)
        self._btns.hide()
        h.addWidget(self._btns, 0, Qt.AlignVCenter)

        # 展开区容器：成员行列表（懒创建）
        self._members_container: Optional[QWidget] = None
        self._members_layout: Optional[QVBoxLayout] = None

        self._apply_style()
        self._apply_title_style()
        self.update_group(group)

    # ── 样式 ──

    def _apply_style(self):
        """行式样式与普通会话行对齐：透明底，hover 微底色

        当前会话（本窗口正打开的会话属于该团队成员）时与普通会话行同步：
        左色条 + 淡底（``_HistoryItemCard._apply_style`` 同语义），保证
        「当前会话只有颜色标识」的规则对团队合并条目同样成立。
        """
        Colors.refresh()
        if self._is_current:
            self.setStyleSheet(
                f"QFrame#teamGroupCard {{ background-color: {Colors.SELECTED_BG};"
                f" border-left: 3px solid {Colors.TEXT_ACCENT}; border-radius: 4px; }}"
                f"QFrame#teamGroupCard:hover {{ background-color: {Colors.TAB_ACTIVE_BG}; }}"
            )
        else:
            self.setStyleSheet(
                "QFrame#teamGroupCard { background-color: transparent; border: none; border-radius: 4px; }"
                f"QFrame#teamGroupCard:hover {{ background-color: {Colors.HOVER_BG}; }}"
            )

    def _apply_title_style(self):
        """标题样式（当前会话加粗；与普通会话行 _apply_title_style 同语义）"""
        _style_history_title(self.title_label, self._is_current, self._font_size, self._font_family)

    def set_current(self, is_current: bool) -> bool:
        """就地切换当前会话标识，返回是否发生实质变化"""
        is_current = bool(is_current)
        if self._is_current == is_current:
            return False
        self._is_current = is_current
        self._apply_style()
        self._apply_title_style()
        return True

    def _ensure_preview_label(self, text: str):
        """确保存在预览标签（独立一行，样式与普通会话行一致）"""
        if self._preview_label is None:
            self._preview_label = _ElidedLabel("", self)
            self._preview_label.setStyleSheet(
                f"color: {Colors.TEXT_MUTED}; font-size: {self._caption_size}px; {self._font_family}"
            )
            self._body.addWidget(self._preview_label)
        self._preview_label.setText(text)
        self._preview_label.setVisible(bool(text))

    def _ensure_members_container(self):
        """懒创建成员展开容器（左缩进体现层级）"""
        if self._members_container is not None:
            return
        self._members_container = QWidget(self)
        self._members_layout = QVBoxLayout(self._members_container)
        self._members_layout.setContentsMargins(14, 2, 0, 0)
        self._members_layout.setSpacing(4)
        self._body.addWidget(self._members_container)

    def _toggle_members(self):
        """切换成员展开/收起"""
        self._members_visible = not self._members_visible
        self._arrow_label.setText("▾" if self._members_visible else "▸")
        if not self._members_visible:
            if self._members_container is not None:
                self._members_container.hide()
            return
        self._ensure_members_container()
        self._rebuild_member_rows()
        self._members_container.show()

    def _rebuild_member_rows(self):
        """重建成员行（展开时渲染；成员列表变化时增量刷新）"""
        if self._members_layout is None:
            return
        # 清空旧成员行（先 setParent(None) 摘除，确保 findChildren 立即不再命中）
        while self._members_layout.count():
            item = self._members_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                try:
                    w.setParent(None)
                except Exception:
                    pass
                w.deleteLater()
        if not self._members:
            empty = CaptionLabel("（无成员会话）", self._members_container)
            empty.setStyleSheet(
                f"color: {Colors.TEXT_MUTED}; font-size: {scale_font_size(11)}px; background: transparent; "
                f"{get_font_family_css()}"
            )
            self._members_layout.addWidget(empty)
            return
        _ff = get_font_family_css()
        _caption = scale_font_size(11)
        _accent = Colors.TEXT_ACCENT
        _tag_bg = Colors.TAB_ACTIVE_BG
        _text_secondary = Colors.TEXT_SECONDARY
        _text_primary = Colors.TEXT_PRIMARY
        for member in self._members:
            row = QWidget(self._members_container)
            row.setCursor(Qt.PointingHandCursor)
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(8, 2, 2, 2)
            row_layout.setSpacing(6)

            agent = member.get("agent_name") or ""
            # T3：同角色多成员（两个 build 异 window_id）→ 胶囊加 window_id 后缀
            # 区分（如 build·w01，window_id 前缀 win_ 简写为 w）
            _wid = member.get("window_id") or ""
            capsule_text = f"{agent}·{_wid.replace('win_', 'w')}" if _wid else (agent or "?")
            capsule = QLabel(capsule_text, row)
            capsule.setStyleSheet(f"""
                QLabel {{
                    color: {_accent};
                    background-color: {_tag_bg};
                    border-radius: 8px;
                    padding: 1px 8px;
                    font-size: {_caption}px;
                    {_ff}
                }}
            """)
            row_layout.addWidget(capsule, 0)

            title = member.get("title") or member.get("name") or "团队对话"
            title_label = QLabel(title, row)
            title_label.setStyleSheet(
                f"color: {_text_primary}; font-size: {_caption}px; background: transparent; {_ff}"
            )
            row_layout.addWidget(title_label, 1)

            mt = member.get("last_time") or member.get("saved_at") or ""
            if mt:
                rel = format_relative_time(mt)
                time_label = QLabel(rel, row)
                time_label.setStyleSheet(
                    f"color: {_text_secondary}; font-size: {_caption}px; background: transparent; {_ff}"
                )
                row_layout.addWidget(time_label, 0)

            member_record = dict(member)
            row.mousePressEvent = lambda event, rec=member_record, w=row: self._on_member_row_clicked(event, rec, w)
            self._members_layout.addWidget(row)

    def _on_member_row_clicked(self, event, member_record: Dict, row: QWidget):
        """成员行点击 → 发射 memberSelected（携带成员 session_record）"""
        if event.button() == Qt.LeftButton:
            self.memberSelected.emit(member_record)

    def update_group(self, group: Dict):
        """增量刷新团队合并条目（团队名/时间/成员·轮数标签/预览/成员列表）"""
        self._run_id = group.get("team_run_id", self._run_id)
        title = (group.get("title") or group.get("team_name") or "团队对话").strip()
        self.title_label.setText(f"👥 {title}")

        self._last_time = group.get("last_time", "") or ""
        self.time_label.setText(format_relative_time(self._last_time))

        member_count = group.get("member_count", len(group.get("agent_names") or []))
        message_count = group.get("message_count", 0)
        self.meta_label.setText(f"{member_count}人 · {message_count}轮")
        self.meta_label.setVisible(member_count > 0 or message_count > 0)

        preview = group.get("preview", "") or ""
        self._ensure_preview_label(preview)

        # 成员列表：展开区数据刷新（数据层 merge_team 条目恒带 members）
        members = group.get("members") or []
        self._members = [dict(m) for m in members if isinstance(m, dict)]
        if self._members_visible:
            self._rebuild_member_rows()

    def mousePressEvent(self, event):
        # 点击卡片空白区域仅切换成员展开/收起（不再触发恢复；恢复走按钮）
        if event.button() == Qt.LeftButton:
            self._toggle_members()
        super().mousePressEvent(event)

    def enterEvent(self, event):  # noqa: N802 (Qt 命名)
        self.time_label.hide()
        self._btns.show()
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802 (Qt 命名)
        self._btns.hide()
        self.time_label.show()
        super().leaveEvent(event)

    def refresh_style(self):
        """主题切换后重刷行样式（颜色在构造时已固化，需在此重建）"""
        Colors.refresh()
        self._apply_style()
        self._arrow_label.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; font-size: {self._caption_size}px; background: transparent;"
            f" {self._font_family}"
        )
        self._apply_title_style()  # 当前会话加粗在此维护，主题刷新不得抹掉
        self.meta_label.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background-color: {Colors.HOVER_BG};"
            f" border-radius: 3px; padding: 0px 4px; font-size: {self._caption_size - 1}px; {self._font_family}"
        )
        self.time_label.setStyleSheet(
            f"color: {Colors.TEXT_SECONDARY}; font-size: {self._caption_size}px; {self._font_family}"
        )
        if self._preview_label is not None:
            self._preview_label.setStyleSheet(
                f"color: {Colors.TEXT_MUTED}; font-size: {self._caption_size}px; {self._font_family}"
            )
        if self._members_visible:
            self._rebuild_member_rows()


class HistoryCard(QWidget):
    """历史会话卡片内容 - 支持历史会话和归档会话切换"""

    sessionSelected = pyqtSignal(int)
    sessionArchived = pyqtSignal(int)
    refreshRequested = pyqtSignal()
    sessionImported = pyqtSignal(dict)  # 导入会话时发出
    sessionRestored = pyqtSignal(str)  # 恢复归档会话
    sessionPermanentlyDeleted = pyqtSignal(str)  # 彻底删除归档会话
    teamRestoreRequested = pyqtSignal(str)  # 恢复团队会话（参数 = run_id）
    teamArchiveRequested = pyqtSignal(str)  # 归档团队会话（参数 = run_id）
    memberSelected = pyqtSignal(dict)  # 团队成员 session_record 被选中进入会话
    pinToggled = pyqtSignal(int, bool)  # 右键置顶/取消置顶
    moveToProjectRequested = pyqtSignal(int, str)  # 右键移动到项目
    dataChanged = pyqtSignal()  # 列表渲染完成（页面刷新项目下拉等联动）

    def __init__(self, parent=None):
        super().__init__(parent)
        self._all_history: List[Dict] = []
        self._current_index: Optional[int] = None
        self._archived_sessions: List[Dict] = []
        self._current_tab = "history"  # "history" or "archived"
        self._current_project: Optional[str] = None  # 当前过滤的项目
        self._search_filter: str = ""  # 搜索过滤文本

        # run_id → 团队合并条目卡片缓存（避免重复创建 widget）
        self._cached_team_cards: Dict[str, QWidget] = {}

        # === 分页控制 ===
        self._page_size = _PAGE_SIZE
        self._show_limit = _PAGE_SIZE  # 当前最多显示的会话数
        self._remaining_count = 0  # 未显示的会话数
        self._total_session_count = 0  # 当前列表总会话数
        self._load_more_btn = None  # 加载更多按钮引用
        # 最近一次「决定渲染形态」的列表签名（快路径判定用，见 _history_signature）：
        # 签名一致 → 结构未变，只就地更新当前会话高亮，不重建布局。
        # ``_update_display`` 启动时置 None（强制走全量渲染）。
        self._rendered_signature: Optional[tuple] = None
        # 「加载更多」前的滚动位置（渲染完成后恢复；其他刷新路径保持 None）
        self._pending_scroll_restore: Optional[int] = None
        # 全量重建期间钉住的内容控件（``_capture_scroll_anchor`` 写入，收尾释放）
        self._scroll_anchor_widget: Optional[QWidget] = None
        # 切页签后待补刷主题（目标页签卡片在主题切换期间不可见、被 refresh_style 跳过）
        self._pending_theme_refresh = False

        # === 增量更新缓存 ===
        # session_id → _HistoryItemCard 缓存（避免重复创建 widget）
        self._cached_cards: Dict[str, _HistoryItemCard] = {}
        # file_path → _ArchivedItemCard 缓存
        self._cached_archived: Dict[str, _ArchivedItemCard] = {}
        # 最近一次显示的历史会话 ID 集合（用于检测变化）
        self._last_displayed_ids: set = set()

        # 拼音缓存：session_id → {"pinyin": str, "initials": str}
        self._pinyin_cache: Dict[str, Dict[str, str]] = {}

        # worktree 分支名缓存：worktree_path → branch_name（避免重复调 git）
        self._worktree_branch_cache: Dict[str, str] = {}

        # 项目列表（右键「移动到项目」子菜单数据源，页面从 HistoryManager 拉取注入）
        self._project_list: List[str] = []
        # 行内项目标签显隐（仅「全部项目」视图为 True）
        self._show_project_labels = False
        # 条目右键菜单构建器（项目列表由本卡片集中持有）
        self._item_menu_provider = self._make_item_menu_provider()

        # === 搜索防抖 ===
        from PyQt5.QtCore import QTimer

        self._search_debounce_timer = QTimer(self)
        self._search_debounce_timer.setSingleShot(True)
        self._search_debounce_timer.setInterval(200)  # 200ms 防抖
        self._search_debounce_timer.timeout.connect(self._do_search)

        # === 分批渲染 ===
        self._render_queue: List[tuple] = []
        self._render_batch_index = 0
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        # [PERF] 原为 0ms：0 间隔的定时器在事件循环空闲时会连续抢占，
        # 历史列表上千条（30/批 → 数十批）期间主线程被批处理独占，
        # 输入法/滚动/流式渲染全部饿死（表现为打开历史面板时界面卡住）。
        # 改为 8ms：每批之间让出事件循环，整体仍在一两百毫秒内完成，
        # 但不再阻塞其它交互。
        self._render_timer.setInterval(8)
        self._render_timer.timeout.connect(self._process_render_batch)
        self._batch_size = 30  # 每批渲染 30 个 widget（增大批次减少事件循环次数）

        # 分组标题 + 间隔线缓存（避免重复创建/销毁）
        self._cached_headers: Dict[str, _HistorySectionHeader] = {}
        self._cached_spacers: List[QWidget] = []

        self._setup_ui()
        # 启用拖放支持
        self.setAcceptDrops(True)

        # 初始化时应用配置中的字体大小
        QTimer.singleShot(0, self._refresh_font_size)

    def _refresh_font_size(self):
        """刷新字体大小"""
        actual_size = get_ui_font_size()
        apply_font_size_to_widget(self, actual_size)

    def refresh_style(self):
        """刷新主题样式：分组标题 + 当前页签可见的缓存卡（颜色构造时固化，必须重建）

        隐藏卡（其他页签的缓存）跳过：它们在切回所在页签时由
        ``_pending_theme_refresh`` 在渲染完成后补刷，避免主题切换时对全部缓存卡
        做 O(N) 次 setStyleSheet（每次都重建 QStyleSheetStyle 并 repolish 子树）。
        """
        Colors.refresh()
        for header in self.findChildren(_HistorySectionHeader):
            header._apply_style()
        self._refresh_visible_cards()

    def _refresh_visible_cards(self):
        """刷新当前可见的缓存卡（隐藏卡留到切回页签时补刷）"""
        for cache in (self._cached_cards, self._cached_archived, self._cached_team_cards):
            for card in cache.values():
                if not card.isVisible():
                    continue
                if hasattr(card, "refresh_style"):
                    card.refresh_style()

    def _setup_ui(self):
        """不需要创建自己的布局，直接使用父控件的 scroll_area"""
        pass

    def set_current_project(self, project: str):
        """设置当前过滤项目"""
        self._current_project = project

    # ── 置顶 / 项目标签 / 右键菜单 ──

    def set_project_list(self, projects: List[str]):
        """注入项目列表（右键菜单「移动到项目」数据源，页面从 HistoryManager 拉取）"""
        self._project_list = list(projects or [])

    def get_project_list(self) -> List[str]:
        """从当前列表数据聚合 distinct 项目名（页面下拉兑底数据源）"""
        projects = {(s.get("project") or "默认项目").strip() or "默认项目" for s in self._all_history}
        return sorted(projects)

    def set_show_project_labels(self, show: bool):
        """设置行内项目标签显隐（仅全部项目视图为 True；变化时全量重渲染）"""
        if self._show_project_labels != show:
            self._show_project_labels = show
            self._update_display()

    def _make_item_menu_provider(self):
        """会话条目右键菜单构建器（置顶 / 移动到项目 / 归档）

        样式与 TabPanel.contextMenuEvent 一致（主题色插值，深浅自适配）。
        """

        def provider(card: "_HistoryItemCard", global_pos):
            from PyQt5.QtWidgets import QMenu

            menu_style = f"""
                QMenu {{
                    background: {Colors.CARD_BG.format(alpha=180)};
                    border: 1px solid {Colors.BORDER};
                    border-radius: 6px;
                    padding: 4px;
                }}
                QMenu::item {{
                    padding: 6px 20px;
                    border-radius: 4px;
                    color: {Colors.TEXT_PRIMARY};
                    {get_font_family_css()} {font_size_css(13)}
                }}
                QMenu::item:selected {{
                    background: {Colors.HOVER_BG};
                }}
            """
            menu = QMenu(card)
            menu.setStyleSheet(menu_style)
            pin_text = "取消置顶" if card._pinned else "置顶"
            act_pin = menu.addAction(pin_text)
            move_menu = menu.addMenu("移动到项目")
            move_menu.setStyleSheet(menu_style)
            for proj in self._project_list:
                if proj and proj != card._project:
                    move_menu.addAction(proj, lambda p=proj: self.moveToProjectRequested.emit(card._index, p))
            menu.addSeparator()
            act_archive = menu.addAction("归档")
            chosen = menu.exec(global_pos)
            if chosen is act_pin:
                self.pinToggled.emit(card._index, not card._pinned)
            elif chosen is act_archive:
                card.deleteRequested.emit(card._index)

        return provider

    def _resolve_worktree_branch(self, worktree_path: str) -> str:
        """从 worktree 路径解析分支名（带缓存）

        [PERF] 快路径直接读 HEAD 文件解析（零子进程，微秒级）：
        - 主仓库：``<path>/.git/HEAD``，内容 ``ref: refs/heads/<branch>``
        - worktree：``<path>/.git`` 是文件（``gitdir: <主仓库>/.git/worktrees/<名>``），
          HEAD 在该 gitdir 目录下
        旧实现每个**不同** worktree 路径都要起一次 ``git branch --show-current``
        子进程，且发生在渲染批次（主线程）内串行执行 —— Windows + Defender 下
        实测每个子进程 100-300ms（见 git_worktree.py 注释），首屏几十条跨
        worktree 的会话 = 数秒冻结，是历史页初始加载卡顿的主因。
        """
        if not worktree_path:
            return ""
        # 缓存命中
        cached = self._worktree_branch_cache.get(worktree_path)
        if cached is not None:
            return cached

        branch, head_readable = self._read_head_branch(worktree_path)
        if not branch and not head_readable:
            # HEAD 读不到/异常路径：退回 git 子进程兜底
            try:
                from app.plugins.sdk import GitWorktreeDetector

                branch = GitWorktreeDetector.get_current_branch(worktree_path)
            except Exception:
                branch = ""
        if not branch:
            # detached HEAD（head_readable=True 但无分支名）或 git 也为空：
            # 与旧 ``git branch --show-current`` 空串语义一致，用目录名显示
            branch = os.path.basename(worktree_path.rstrip("/\\"))
        self._worktree_branch_cache[worktree_path] = branch
        return branch

    @staticmethod
    def _read_head_branch(path: str) -> tuple:
        """读 ``.git/HEAD`` 解析当前分支名（零子进程）

        Returns:
            (branch, head_readable)：branch 为空表示 detached HEAD 或无法解析；
            head_readable=False 表示 HEAD 不可读（调用方据此决定是否走 git 兜底）
        """
        try:
            git_path = os.path.join(path, ".git")
            gitdir = git_path
            if os.path.isfile(git_path):
                # worktree：.git 是文件，内容 ``gitdir: <路径>``（可能为相对路径）
                with open(git_path, "r", encoding="utf-8", errors="replace") as f:
                    content = f.read().strip()
                if not content.startswith("gitdir:"):
                    return "", False
                gitdir = content[len("gitdir:") :].strip().rstrip("/\\")
                if gitdir and not os.path.isabs(gitdir):
                    gitdir = os.path.join(path, gitdir)
            elif not os.path.isdir(git_path):
                return "", False
            head_path = os.path.join(gitdir, "HEAD")
            if not os.path.isfile(head_path):
                return "", False
            with open(head_path, "r", encoding="utf-8", errors="replace") as f:
                head = f.read().strip()
            if head.startswith("ref: refs/heads/"):
                return head[len("ref: refs/heads/") :].strip(), True
            # detached HEAD：HEAD 可读但非分支引用
            return "", True
        except Exception:
            return "", False

    def clear_search(self) -> bool:
        """清空搜索过滤（外投影切换入口），返回是否原本有搜索词。

        标签页切换时必须调用：HistoryCard 是单例，``_search_filter`` 挂在卡片上
        而非窗口上。不清的话 A 页搜过的词会跨页残留，B 页列表 = B 项目会话 ∩
        A 页搜索词，用户不知情地看到残缺列表。
        """
        if not self._search_filter:
            # 过滤词已空，但仍可能有待触发的防抖定时器（输入痕迹），一并停掉
            self._search_debounce_timer.stop()
            return False
        self._search_filter = ""
        self._show_limit = self._page_size  # 与清空搜索同口径：恢复分页首屏
        # 🛡️ 必须停掉防抖定时器：否则上一标签页敲字残留的 200ms 定时器到期后
        # 会用已废弃的语义再刷一次列表（且此时 list 数据已换成新标签页的）。
        self._search_debounce_timer.stop()
        return True

    def set_search_filter(self, text: str):
        """设置搜索过滤文本（带防抖 200ms）"""
        self._search_filter = text.strip()
        # 防抖：每次输入重启定时器，停止输入 200ms 后才触发刷新
        self._search_debounce_timer.stop()
        self._search_debounce_timer.start()

    def _do_search(self):
        """防抖超时后执行实际搜索刷新"""
        # 注意：不再清空 _pinyin_cache。会话标题/预览的拼音与 session_id 绑定，
        # 只要 session 存在，拼音结果就不变。删除会话时其缓存条目自然失效。
        # 这样每次搜索避免 O(n) 次 lazy_pinyin 重复计算。
        # 搜索框清空时恢复分页首屏（避免用户看到展开后的全部列表）
        if not self._search_filter:
            self._show_limit = self._page_size
        self._update_display()

    def get_content_layout(self) -> QVBoxLayout:
        """返回内容布局，供外部使用"""
        # 找到 BaseSettingsCard 的 content_layout
        parent = self.parent()
        while parent:
            if hasattr(parent, "content_layout"):
                return parent.content_layout
            parent = parent.parent()
        # 如果没找到，返回自己的默认布局
        if self.layout() is None:
            layout = QVBoxLayout(self)
            layout.setContentsMargins(4, 4, 4, 4)
            layout.setSpacing(6)
        return self.layout()

    def _get_date_category(self, last_time_str: str) -> str:
        if not last_time_str or last_time_str == "未知":
            return "更早"
        try:
            session_date = datetime.datetime.strptime(last_time_str[:10], "%Y-%m-%d").date()
            today = datetime.datetime.now().date()
            yesterday = today - datetime.timedelta(days=1)
            week_start = today - datetime.timedelta(days=today.weekday())
            last_week_start = week_start - datetime.timedelta(days=7)
            month_start = today.replace(day=1)

            if session_date == today:
                return "今天"
            elif session_date == yesterday:
                return "昨天"
            elif week_start <= session_date <= today:
                return "本周"
            elif last_week_start <= session_date < week_start:
                return "上周"
            elif session_date >= month_start:
                return "本月"
            elif session_date.year == today.year:
                month_names = [
                    "一月",
                    "二月",
                    "三月",
                    "四月",
                    "五月",
                    "六月",
                    "七月",
                    "八月",
                    "九月",
                    "十月",
                    "十一月",
                    "十二月",
                ]
                return month_names[session_date.month - 1]
            else:
                return f"{session_date.year}年"
        except (ValueError, TypeError):
            return "更早"

    def _clear_content(self):
        """清理内容区域（保留所有缓存的 widget，包括分组标题和间隔线）"""
        layout = self.get_content_layout()
        # 收集所有需要保留下来的 widget
        cached_set = set(id(w) for w in self._cached_cards.values())
        cached_set.update(id(w) for w in self._cached_archived.values())
        cached_set.update(id(w) for w in self._cached_headers.values())
        cached_set.update(id(w) for w in self._cached_spacers)
        cached_set.update(id(w) for w in self._cached_team_cards.values())

        # 清理「加载更多」按钮引用（它不在缓存中，会被 deleteLater 清理）
        self._load_more_btn = None

        while layout.count():
            item = layout.takeAt(0)
            if item.widget() and item.widget() != self:
                if id(item.widget()) in cached_set:
                    item.widget().hide()
                else:
                    item.widget().deleteLater()

    def set_history(self, history_list: List[Dict], current_index=None, clear_archived=False):
        """设置历史会话列表

        Args:
            history_list: 历史会话列表
            current_index: 当前会话索引
            clear_archived: 是否清理缓存的归档卡片（归档操作后调用，
                            下次切到归档标签时重新加载）
        """
        self._all_history = history_list
        self._current_index = current_index
        if clear_archived:
            self._cached_archived.clear()
        if self._current_tab != "history":
            return
        # ★ 快路径：列表「渲染形态」未变（典型场景 = 点击记录后数据变更通知
        #   触发的 refresh，只有 current_session 归属变了）→ 不重建布局，只就地
        #   换高亮。全量重建会在 _clear_content 阶段把内容高度清空，QScrollArea
        #   的滚动值被 Qt clamp 到顶部（点击下方记录后「滚轮跳到上方」的根因）。
        #   ``_update_display`` 会把 _rendered_signature 置 None，故任何真正
        #   改变列表形态的调用（首屏 / 分页 / 搜索 / 切页签）仍走全量渲染 ——
        #   后者由 ``_capture_scroll_anchor`` 保住视口位置。
        if self._rendered_signature is not None and self._rendered_signature == self._history_signature(history_list):
            if self._sync_current_highlight(current_index):
                self.dataChanged.emit()
            return
        self._update_display()

    def remove_session_card(self, session_id: str) -> bool:
        """手术式删除单个历史会话卡片，避免全量刷新。

        直接从布局和缓存中移除指定 session_id 的卡片，
        同时更新 _all_history 数据。
        如果当前在归档标签页或该 session 不在显示列表中，则回退到全量刷新。

        Returns:
            True 表示成功手术式删除；False 表示需要调用方回退到全量刷新
        """
        if self._current_tab != "history":
            return False
        if self._search_filter:
            # 搜索模式下缓存/布局不一致，回退全量刷新
            return False

        # 从缓存中查找卡片
        card = self._cached_cards.get(session_id)
        if card is None:
            return False

        # 记录被删除会话的原始索引（用于后续修正 _current_index）
        removed_index = None
        for idx, s in enumerate(self._all_history):
            if s.get("session_id") == session_id:
                removed_index = idx
                break

        # 从布局中移除该卡片
        layout = self.get_content_layout()
        if layout is None:
            return False

        # 找到卡片在布局中的位置并移除
        for i in range(layout.count()):
            item = layout.itemAt(i)
            if item and item.widget() is card:
                layout.takeAt(i)
                break

        # 删除卡片 widget
        card.deleteLater()
        self._cached_cards.pop(session_id, None)
        self._pinyin_cache.pop(session_id, None)

        # 从 _all_history 中移除该会话
        self._all_history = [s for s in self._all_history if s.get("session_id") != session_id]

        # 更新 _current_index：如果被删除的是当前会话，index 置 None；
        # 如果删除位置在当前会话之前，当前会话索引减 1
        if self._current_index is not None and removed_index is not None:
            if removed_index == self._current_index:
                self._current_index = None
            elif removed_index < self._current_index:
                self._current_index -= 1

        # 【关键修复】同步更新剩余缓存卡片的 _index，使其与 _all_history 中的新位置一致
        for new_idx, s in enumerate(self._all_history):
            sid = s.get("session_id", "")
            cached_card = self._cached_cards.get(sid)
            if cached_card is not None and cached_card._index != new_idx:
                cached_card._index = new_idx

        return True

    def get_history_at_index(self, index: int) -> Optional[Dict]:
        """安全获取历史会话缓存在 index 位置的记录

        返回 _all_history 中缓存的轻量记录（不含 messages），
        供 main_widget 通过 session_id 加载完整数据。
        避免外部直接访问私有属性 _all_history。
        """
        if index < 0 or index >= len(self._all_history):
            return None
        return self._all_history[index]

    def _history_signature(self, history_list: List[Dict]) -> tuple:
        """列表「渲染形态」签名：决定布局结构的字段集合（顺序敏感）。

        只取影响条目顺序 / 分组归属 / 分页截断 / 行内标签的字段，不含
        ``preview`` / ``message_count`` / 团队 ``agent_names`` 等纯内容字段 ——
        后者变化不需要重建布局（复用缓存卡片时由 ``update_data`` 原地刷新）。

        字段选取依据 ``_prepare_history_render_queue`` 的消费面：
        session_id（条目身份）、pinned（置顶分组，不占分页）、last_time（日期
        分组 + 置顶组排序）、project（行内项目标签）、team_merged / team_run_id
        （团队卡身份与分组）、title（空标题兜底文案）。

        Returns:
            ``(页签, 截断位次, 条目字段元组...)``；签名相同 → 可走就地更新快路径。
        """
        entries = []
        for session in history_list:
            entries.append(
                (
                    session.get("session_id", ""),
                    bool(session.get("pinned", False)),
                    session.get("last_time", ""),
                    session.get("project", ""),
                    bool(session.get("team_merged", False)),
                    session.get("team_run_id", ""),
                    session.get("title", ""),
                )
            )
        return (self._current_tab, self._show_limit, self._show_project_labels, self._search_filter) + tuple(entries)

    def _sync_current_highlight(self, current_index: Optional[int]) -> bool:
        """就地同步「当前会话」高亮（不重建布局），返回是否发生了实质变化。

        只改条目的选中样式与加粗，不动位置 —— 点击列表下方记录时列表内容
        不变（数据层仅 current_session 归属变化），重排成「当前会话置顶」会让
        整块内容位移、滚轮跳到上方。方案：位置保持，只换高亮。

        团队合并条目按成员命中（与页面 ``_locate_current_index`` 同语义）。
        """
        if not self._all_history:
            return False
        current = None
        if current_index is not None and 0 <= current_index < len(self._all_history):
            current = self._all_history[current_index]
        current_sid = current.get("session_id", "") if current else ""
        # 当前会话是团队成员时，命中面是**团队合并条目**：current.["members"]
        # 里含该成员 session_id（与页面 _locate_current_index 同语义）。
        current_runs = set()
        if current is not None and current.get("team_merged"):
            run_id = current.get("team_run_id", "")
            if run_id:
                current_runs.add(run_id)
        changed = False
        for sid, card in self._cached_cards.items():
            should = bool(current_sid) and sid == current_sid
            if card._is_current != should:
                card._is_current = should
                card._apply_style()
                card._apply_title_style()
                changed = True
        # 🛡️ 团队合并条目同样要走高亮同步：旧实现只遍历 _cached_cards，
        # 团队会话作为当前会话时颜色标识完全不更新（"当前会话无高亮"）。
        for run_id, card in self._cached_team_cards.items():
            should = run_id in current_runs
            if getattr(card, "_is_current", False) != should:
                changed = card.set_current(should) or changed
        return changed

    def set_archived_sessions(self, archived_list: List[Dict]):
        """设置归档会话列表"""
        self._archived_sessions = archived_list
        if self._current_tab == "archived":
            self._update_display()

    def switch_tab(self, tab: str):
        """切换标签页"""
        if self._current_tab != tab:
            self._current_tab = tab
            self._show_limit = self._page_size
            # 目标页签的卡片在主题切换期间不可见、被 refresh_style 跳过；
            # 渲染完成（卡片已 show）后补刷一次，避免显示旧主题。
            self._pending_theme_refresh = True
            self._update_display()

    def _update_display(self):
        """逐步渲染：先准备数据队列，再分批创建 widget（避免一次创建全部导致 UI 冻结）"""
        self._render_timer.stop()
        self._render_queue.clear()
        self._remaining_count = 0
        # 全量渲染前作废快路径签名：本方法结束（_process_render_batch 收尾）
        # 才重新回写。↰ 若渲染期间又来一次 set_history，签名不匹配 → 仍走全量，
        # 不会拿「半成品布局」当已渲染形态。
        self._rendered_signature = None
        # ── 视口保全（重建路径）──
        # _clear_content 会把条目全部摘出布局，内容高度瞬塌到 viewport 高，
        # QScrollArea 的滚动值被 Qt clamp 到顶部（用户在列表深处时 =“跳顶”）。
        # 先把内容最小高度钉在现值，等布局尺寸稳定后再放开 —— 全程 range 不塌，
        # value 不被 clamp，无需事后回补（事后 setValue 会有 1 帧闪动）。
        self._capture_scroll_anchor()

        layout = self.get_content_layout()
        content_widget = layout.parentWidget() if layout else None
        if content_widget:
            content_widget.setUpdatesEnabled(False)

        self._clear_content()

        # 快速阶段：只做数据分组/过滤，不创建任何 widget
        if self._current_tab == "history":
            self._prepare_history_render_queue()
        else:
            self._prepare_archived_render_queue()

        layout.addStretch(1)

        if content_widget:
            # [PERF] 原此处在 setUpdatesEnabled(True) 后又调 repaint()：
            # setUpdatesEnabled(True) 本身已会调度一次 update()，额外的
            # repaint() 强制同步重绘整棵子树，本次渲染的内容还是空的
            # （widget 尚未创建），纯粹是白开销。
            content_widget.setUpdatesEnabled(True)

        # 分批渲染 widget
        # 关键修复：第一批也延迟到下一个事件循环执行，确保 _on_system_card_opened
        # 完成的输入区收缩布局已生效后再开始创建 widget，避免工具栏抖动。
        self._render_batch_index = 0
        QTimer.singleShot(0, self._process_render_batch)

    def _process_render_batch(self):
        """处理下一批渲染任务"""
        layout = self.get_content_layout()
        if layout is None:
            return

        queue = self._render_queue
        start = self._render_batch_index
        end = min(start + self._batch_size, len(queue))

        # content_widget 是 layout 的 parent（即 BaseSettingsCard 的 content_widget）
        parent_widget = layout.parentWidget() if layout else None
        suspend_repaint = bool(parent_widget) and (end - start) > 1

        if suspend_repaint:
            parent_widget.setUpdatesEnabled(False)

        for i in range(start, end):
            item = queue[i]
            item_type = item[0]

            if item_type == "header":
                section_name, count = item[1], item[2]
                # 复用或创建分组标题
                header = self._cached_headers.get(section_name)
                if header is None:
                    header = _HistorySectionHeader(section_name, count, self)
                    self._cached_headers[section_name] = header
                else:
                    header.setText(f"{section_name} ({count})" if count else section_name)
                layout.insertWidget(layout.count() - 1, header)
                header.show()

            elif item_type == "team_group":
                group = item[1]
                # 队列第 4 位 = 是否当前会话（渲染层判定，不写回源 dict）
                is_current = item[3] if len(item) > 3 else False
                run_id = group.get("team_run_id") or ""
                card = self._cached_team_cards.get(run_id)
                if card is None:
                    card = _TeamGroupCard(group, self, is_current=is_current)
                    card.restoreRequested.connect(self.teamRestoreRequested)
                    card.archiveRequested.connect(self.teamArchiveRequested)
                    card.memberSelected.connect(self._on_team_member_selected)
                    self._cached_team_cards[run_id] = card
                else:
                    # 🛡️ 缓存命中：增量刷新成员列表/元信息/预览（agent_names
                    # 可能已变化，如新成员加入/成员清理），避免 UI 与实际不一致
                    card.update_group(group)
                    card.set_current(is_current)
                layout.insertWidget(layout.count() - 1, card)
                card.show()

            elif item_type == "spacer":
                # 从缓存池复用间隔线
                spacer = self._cached_spacers.pop() if self._cached_spacers else QWidget()
                spacer.setFixedHeight(8)
                layout.insertWidget(layout.count() - 1, spacer)
                spacer.show()

            elif item_type == "session":
                session, original_index, is_current = item[1], item[2], item[3]
                preview = session.get("preview", "")
                card = self._get_or_create_history_card(session, original_index, is_current, preview)
                layout.insertWidget(layout.count() - 1, card)
                card.show()

            elif item_type == "archived":
                session = item[1]
                card = self._get_or_create_archived_card(session)
                layout.insertWidget(layout.count() - 1, card)
                card.show()

            elif item_type == "empty":
                # ★ 空态标签是渲染期动态创建、不进 _cached_* 缓存表 → HistoryCard
                #   .refresh_style 枚举不到，必须登记主题 QSS 由宿主/页面重放，
                #   否则主题切换后（搜索无结果、列表为空时）文字颜色残留旧主题。
                text = item[1]
                empty_label = QLabel(text)
                empty_label.setAlignment(Qt.AlignCenter)
                bind_theme_qss(
                    empty_label,
                    lambda c: f"color: {c.TEXT_MUTED}; padding: 16px; {font_size_css(14)} {get_font_family_css()}",
                )
                layout.insertWidget(layout.count() - 1, empty_label)

        if suspend_repaint:
            # [PERF] 同上：去掉每批一次的强制同步 repaint()，交给事件循环合并重绘。
            parent_widget.setUpdatesEnabled(True)

        self._render_batch_index = end

        if self._render_batch_index < len(queue):
            self._render_timer.start()
        else:
            # 全部渲染完成
            self._prune_cached_spacers()
            self._add_load_more_if_needed(layout)
            self._refresh_font_size()
            self._restore_scroll_if_pending()
            # 放开重建前钉住的内容最小高度（见 _capture_scroll_anchor）
            self._release_scroll_anchor()
            # 兜底：页面尚未完成布局就渲染完（首屏 / 卡片刚插入停靠区）时，
            # QScrollArea 已按当时的 viewport 高度结算过内容高度，此后布局最小
            # 高度变大不会再触发结算 → 条目被等比压扁、滚动条 range=0。
            self._ensure_content_fits()
            # ★ 记录本次已落地布局的「渲染形态」签名（历史页签专属；归档页签与
            #   搜索态无法走快路径 —— 前者每批都全量重建，后者依赖过滤器命中的
            #   条目集合本身变化）。下同形态的 set_history 即可就地只换高亮。
            if self._current_tab == "history" and not self._search_filter:
                self._rendered_signature = self._history_signature(self._all_history)
            else:
                self._rendered_signature = None
            # 通知页面（列表数据已就绪，页面据此刷新项目下拉等联动）
            # 切页签触发的渲染：目标页签卡片已 show，补刷主题（主题切换期间
            # 它们不可见、被 refresh_style 跳过）。
            if self._pending_theme_refresh:
                self._pending_theme_refresh = False
                self._refresh_visible_cards()
            self.dataChanged.emit()

    def _get_or_create_history_card(
        self, session: Dict, index: int, is_current: bool, preview: str
    ) -> _HistoryItemCard:
        """获取或创建缓存的 _HistoryItemCard（增量复用关键）"""
        session_id = session.get("session_id", "")
        worktree_path = session.get("worktree_path", "") or ""
        worktree_branch = self._resolve_worktree_branch(worktree_path) if worktree_path else ""
        card = self._cached_cards.get(session_id)

        if card is not None:
            # 缓存命中 → 原地更新数据
            card.update_data(
                index=index,
                title=session.get("title", "新对话"),
                last_time=session.get("last_time", "未知"),
                message_count=session.get("message_count", 0),
                is_current=is_current,
                preview=preview,
                worktree_branch=worktree_branch,
                pinned=bool(session.get("pinned", False)),
                project=session.get("project", ""),
                show_project=self._show_project_labels,
            )
            # 确保信号连接正确（用新 index）
            try:
                card.sessionClicked.disconnect()
            except TypeError:
                pass
            try:
                card.deleteRequested.disconnect()
            except TypeError:
                pass
            try:
                card.pinToggleRequested.disconnect()
            except TypeError:
                pass
            card.sessionClicked.connect(self._on_card_clicked)
            card.deleteRequested.connect(self._on_card_deleted)
            card.pinToggleRequested.connect(self.pinToggled)
        else:
            # 缓存未命中 → 创建新卡片并缓存
            card = _HistoryItemCard(
                index=index,
                title=session.get("title", "新对话"),
                last_time=session.get("last_time", "未知"),
                message_count=session.get("message_count", 0),
                is_current=is_current,
                preview=preview,
                worktree_branch=worktree_branch,
                pinned=bool(session.get("pinned", False)),
                project=session.get("project", ""),
                show_project=self._show_project_labels,
                menu_provider=self._item_menu_provider,
                parent=self,
            )
            card.sessionClicked.connect(self._on_card_clicked)
            card.deleteRequested.connect(self._on_card_deleted)
            card.pinToggleRequested.connect(self.pinToggled)
            card._session_id = session_id
            self._cached_cards[session_id] = card

        return card

    def _get_or_create_archived_card(self, session: Dict) -> _ArchivedItemCard:
        """获取或创建缓存的 _ArchivedItemCard"""
        file_path = session.get("path", "")
        card = self._cached_archived.get(file_path)

        if card is not None:
            card.update_data(
                file_path=file_path,
                title=session.get("title", "归档会话"),
                session_id=session.get("session_id", ""),
                last_time=session.get("last_time", session.get("saved_at", "未知")),
                message_count=session.get("message_count", 0),
                preview=session.get("preview", ""),
                project=session.get("project", ""),
            )
            # 重连信号
            try:
                card.restored.disconnect()
            except TypeError:
                pass
            try:
                card.permanentlyDeleted.disconnect()
            except TypeError:
                pass
            card.restored.connect(self._on_archived_restored)
            card.permanentlyDeleted.connect(self._on_archived_deleted)
        else:
            card = _ArchivedItemCard(
                file_path=file_path,
                title=session.get("title", "归档会话"),
                session_id=session.get("session_id", ""),
                last_time=session.get("last_time", session.get("saved_at", "未知")),
                message_count=session.get("message_count", 0),
                preview=session.get("preview", ""),
                project=session.get("project", ""),
                parent=self,
            )
            card.restored.connect(self._on_archived_restored)
            card.permanentlyDeleted.connect(self._on_archived_deleted)
            self._cached_archived[file_path] = card

        return card

    def _prepare_history_render_queue(self, skip_count: int = 0):
        """准备历史会话渲染队列（只做数据分组，不创建 widget）

        Args:
            skip_count: 已渲染的会话数（「加载更多」增量追加时传入）。大于 0 时
                只产出超出该数量的新增条目，且不再产出「当前会话」区与「置顶」
                分组（二者在首次渲染时已入列）。

        M4 混排：取消顶部团队分组区，团队合并条目（team_merged）与普通会话
        条目按 last_time 天然混排（数据层 merge_team=True 已合并，此处按
        session 条目统一渲染即可）。
        """
        queue = self._render_queue
        incremental = skip_count > 0

        if not self._all_history:
            if incremental:
                return
            if self._search_filter:
                queue.append(("empty", f"没有找到匹配「{self._search_filter}」的会话"))
            else:
                queue.append(("empty", "暂无历史对话记录"))
            self._cleanup_orphan_history_cards(set())
            self._cleanup_orphan_team_cards(set())
            return

        visible_ids = set()
        active_run_ids = set()

        # 「当前会话」不再独立成区（2026-10-15）：条目按其 last_time 留在所属
        # 日期分组的原位，仅靠行高亮区分（左色条 + 淡底 + 标题加粗，见
        # _HistoryItemCard._is_current / _sync_current_highlight）。
        # 旧实现把该条目提到列表最前并加「当前会话」分组标题，再从下方分组中
        # 剔除 → 用户新建会话后顶部恒驻一条、与下方「今天」分组重复出现，
        # 且点击其它记录时整块内容位移。原位 + 高亮语义等价且不跳动。
        # 保留 _current_index 仅用于标记高亮，不参与队列编排。
        if not incremental and self._current_index is not None and 0 <= self._current_index < len(self._all_history):
            current_session = self._all_history[self._current_index]
            if current_session.get("team_merged"):
                active_run_ids.add(current_session.get("team_run_id", ""))
            else:
                visible_ids.add(current_session.get("session_id", ""))

        other_sessions = list(enumerate(self._all_history))
        if self._search_filter:
            other_sessions = [
                (i, s) for i, s in other_sessions if _matches_search(s, self._search_filter, self._pinyin_cache)
            ]

        # ── 置顶拆分：置顶组优先渲染（组内 last_time 降序），不占分页 limit ──
        pinned_entries, other_sessions = split_pinned_entries(other_sessions)

        grouped = {}
        for original_index, session in other_sessions:
            category = self._get_date_category(session.get("last_time", ""))
            if category not in grouped:
                grouped[category] = []
            grouped[category].append((original_index, session))

        order = ["今天", "昨天", "本周", "上周", "本月"]

        extra_sections = [k for k in grouped if k not in order and k != "更早"]
        year_groups = {}
        month_groups = []
        for key in extra_sections:
            (year_groups if key.endswith("年") else month_groups).append((key, grouped[key]))

        final_order = []
        for section in order:
            if section in grouped:
                final_order.append((section, grouped[section]))
        for section, sessions in month_groups:
            final_order.append((section, sessions))
        for year in sorted(year_groups.keys(), reverse=True):
            final_order.append((year, year_groups[year]))

        # ── 计算分页 ──
        total_other = sum(len(sessions) for _, sessions in final_order)
        self._total_session_count = len(self._all_history)
        limit = self._show_limit if not self._search_filter else total_other
        session_count = 0
        self._remaining_count = max(0, total_other - limit)

        # 增量追加时列表已非空（has_items 只用于决定是否显示空态占位）。
        # 「当前会话」区移除后，条目本身已在分组队列里，has_items 由分组覆盖。
        has_items = incremental

        # ── 置顶分组（日期分组之前；不受分页限制） ──
        if pinned_entries and not incremental:
            has_items = True
            queue.append(("header", "置顶", len(pinned_entries)))
            for original_index, session in pinned_entries:
                if session.get("team_merged"):
                    continue  # 团队合并条目无置顶语义，防御跳过
                sid = session.get("session_id", "")
                visible_ids.add(sid)
                queue.append(("session", session, original_index, original_index == self._current_index))
            queue.append(("spacer",))

        for section, sessions in final_order:
            if not sessions:
                continue
            # 分页截断：已达到限制则跳过剩余分组
            if session_count >= limit:
                continue
            total_in_section = len(sessions)
            # 增量追加：本组前 offset 条已在列表中，跳过（offset>0 表示本组此前
            # 已渲染过一部分，其 header/spacer 已在布局里，不再重复插入）
            offset = max(0, skip_count - session_count)
            if offset >= total_in_section:
                session_count += total_in_section
                continue
            budget = max(0, limit - session_count - offset)
            if budget <= 0:
                session_count += total_in_section
                continue
            to_add = sessions[offset : offset + budget]
            has_items = True
            # header 显示该分组总会话数（而非仅可见数），让用户了解完整规模
            if offset == 0:
                queue.append(("header", section, total_in_section))
            for original_index, session in to_add:
                # 「当前会话」区移除后，高亮在此判定（普通条目与团队条目同口径）：
                # 条目落在所属日期分组原位，靠 is_current 驱动左色条 + 加粗。
                _is_cur = original_index == self._current_index
                if session.get("team_merged"):
                    # 团队合并条目：按 run_id 渲染团队卡（与普通条目同位置混排）
                    run_id = session.get("team_run_id", "")
                    if run_id:
                        active_run_ids.add(run_id)
                        # ⚠️ 不往 session dict 里写 _is_current：这些 dict 是
                        # _all_history 的元素（数据层的轻量条目），就地打 UI 标记
                        # 会污染源数据（_history_signature 比较、卡片 update_data
                        # 都可能读到残留值）。当前态随队列 tuple 传递，由渲染层
                        # 落到卡片实例。
                        queue.append(("team_group", session, original_index, _is_cur))
                else:
                    sid = session.get("session_id", "")
                    visible_ids.add(sid)
                    queue.append(("session", session, original_index, _is_cur))
            session_count += offset + len(to_add)
            if offset == 0:
                queue.append(("spacer",))

        if not has_items and not incremental:
            if self._search_filter:
                queue.append(("empty", f"没有找到匹配「{self._search_filter}」的会话"))
            else:
                queue.append(("empty", "暂无历史对话记录"))

        if incremental:
            # 增量路径下 visible_ids/active_run_ids 只覆盖新增条目，据此清理
            # 会把已渲染的缓存卡片误判为孤儿删掉 —— 整表清理留给全量渲染。
            return
        self._cleanup_orphan_history_cards(visible_ids)
        self._cleanup_orphan_team_cards(active_run_ids)

    def _cleanup_orphan_team_cards(self, active_run_ids: set):
        """清理不再显示的团队合并条目缓存卡片（搜索过滤时不清理，保留缓存）"""
        if self._search_filter:
            return
        orphan_ids = set(self._cached_team_cards.keys()) - active_run_ids
        for run_id in orphan_ids:
            card = self._cached_team_cards.pop(run_id, None)
            if card is not None:
                try:
                    card.deleteLater()
                except Exception:
                    pass

    def _cleanup_orphan_history_cards(self, active_ids: set):
        """清理不再显示的会话缓存卡片（搜索过滤时不清理，保留缓存）"""
        if self._search_filter:
            # 搜索过滤模式下，不清理未匹配的缓存卡片
            # 这样用户清除搜索时无需重建 widget
            return
        orphan_ids = set(self._cached_cards.keys()) - active_ids
        for sid in orphan_ids:
            card = self._cached_cards.pop(sid, None)
            if card:
                card.deleteLater()

    def _prepare_archived_render_queue(self, skip_count: int = 0):
        """准备归档会话渲染队列（只做数据分组，不创建 widget）

        Args:
            skip_count: 已渲染的会话数（「加载更多」增量追加时传入），语义同
                _prepare_history_render_queue。
        """
        queue = self._render_queue
        incremental = skip_count > 0

        if not self._archived_sessions:
            if incremental:
                return
            queue.append(("empty", "暂无归档会话"))
            self._cleanup_orphan_archived_cards(set())
            return

        sessions_to_show = self._archived_sessions
        if self._search_filter:
            sessions_to_show = [
                s for s in self._archived_sessions if _matches_search(s, self._search_filter, self._pinyin_cache)
            ]

        if not sessions_to_show:
            if incremental:
                return
            queue.append(("empty", f"没有找到匹配「{self._search_filter}」的会话"))
            self._cleanup_orphan_archived_cards(set())
            return

        grouped = {}
        for session in sessions_to_show:
            last_time = session.get("last_time", session.get("saved_at", ""))
            category = self._get_date_category(last_time)
            if category not in grouped:
                grouped[category] = []
            grouped[category].append(session)

        order = ["今天", "昨天", "本周", "上周", "本月"]
        final_order = []
        for section in order:
            if section in grouped:
                final_order.append((section, grouped[section]))
        for category, sessions in grouped.items():
            if category not in order:
                final_order.append((category, sessions))

        # ── 计算分页 ──
        total_archived = sum(len(sessions) for _, sessions in final_order)
        self._total_session_count = total_archived
        limit = self._show_limit if not self._search_filter else total_archived
        session_count = 0
        self._remaining_count = max(0, total_archived - limit)

        has_items = incremental
        active_paths = set()
        for section, sessions in final_order:
            if not sessions:
                continue
            # 分页截断
            if session_count >= limit:
                continue
            total_in_section = len(sessions)
            offset = max(0, skip_count - session_count)
            if offset >= total_in_section:
                session_count += total_in_section
                continue
            budget = max(0, limit - session_count - offset)
            if budget <= 0:
                session_count += total_in_section
                continue
            to_add = sessions[offset : offset + budget]
            has_items = True
            # header 显示该分组总会话数（而非仅可见数），让用户了解完整规模
            if offset == 0:
                queue.append(("header", section, total_in_section))
            for session in to_add:
                file_path = session.get("path", "")
                active_paths.add(file_path)
                queue.append(("archived", session))
            session_count += offset + len(to_add)
            if offset == 0:
                queue.append(("spacer",))

        if not has_items and not incremental:
            queue.append(("empty", "暂无归档会话"))

        if incremental:
            return
        self._cleanup_orphan_archived_cards(active_paths)

    def _prune_cached_spacers(self):
        """回收多余的间隔线缓存"""
        max_spacers = 20
        while len(self._cached_spacers) > max_spacers:
            spacer = self._cached_spacers.pop()
            spacer.deleteLater()

    # ── 加载更多 ──────────────────────────────────────────────

    def _add_load_more_if_needed(self, layout):
        """在列表底部添加「加载更多」按钮（stretch 之前）"""
        if self._remaining_count <= 0:
            self._remove_load_more_button()
            return
        if self._search_filter:
            return  # 搜索模式不显示加载更多（已显示全部结果）

        self._remove_load_more_button()

        total = self._total_session_count
        shown = total - self._remaining_count
        btn = PushButton(f"共 {total} 个会话，点击加载更多（已显示 {shown} 个）", self)
        # ★ 原实现硬编码 rgba(128,128,128,…) + hover 文字 rgba(255,255,255,0.85)：
        #   浅色主题下 hover 变白字压白底几乎不可见，且该按钮不在 refresh_style
        #   枚举范围内、主题切换后颜色永不更新。改用主题 token 并登记重放。
        bind_theme_qss(
            btn,
            lambda c: (
                f"PushButton {{ background: {c.CARD_BG_DIM}; border: 1px solid {c.BORDER};"
                f" border-radius: 8px; padding: 10px; color: {c.TEXT_MUTED}; }}"
                f"PushButton:hover {{ background: {c.HOVER_BG}; border-color: {c.BORDER_ACCENT};"
                f" color: {c.TEXT_PRIMARY}; }}"
            ),
        )
        btn.setCursor(Qt.PointingHandCursor)
        btn.clicked.connect(self._on_load_more)
        self._load_more_btn = btn
        # 插入到 stretch 之前
        count = layout.count()
        last_item = layout.itemAt(count - 1) if count > 0 else None
        if last_item and last_item.widget() is None:
            layout.insertWidget(count - 1, btn)
        else:
            layout.addWidget(btn)

    def _remove_load_more_button(self):
        """移除现有的「加载更多」按钮"""
        btn = self._load_more_btn
        if btn is None:
            return
        self._load_more_btn = None
        try:
            btn.clicked.disconnect()
        except TypeError:
            pass
        layout = self.get_content_layout()
        if layout is None:
            btn.deleteLater()
            return
        for i in range(layout.count()):
            item = layout.itemAt(i)
            if item and item.widget() is btn:
                layout.takeAt(i)
                break
        btn.deleteLater()

    def _render_incremental(self, skip: int):
        """只把新增的一页会话追加到列表尾部（不清空已渲染内容）。

        与 ``_update_display`` 全清重建的区别：已渲染卡片不出布局，滚动区
        range 只增不减 → 滚动条 value 不被 clamp，视口不会发生「弹回列表头
        再跳回」的两段式跳变；代价也小（只渲染新增 30 条，而非整列表重排）。

        Args:
            skip: 已渲染的会话数（追加前 ``_show_limit`` 的旧值）。
        """
        self._render_timer.stop()
        self._render_queue.clear()
        if self.get_content_layout() is None:
            return
        # 「加载更多」按钮位于 stretch 之前，先摘掉再追加，否则新条目会插到
        # 按钮之后（渲染完成后由 _add_load_more_if_needed 重建）。
        self._remove_load_more_button()
        # 摘按钮会让内容矮一截，贴底时 value 可能被 clamp —— 记录现值，
        # 渲染完成后仅在「视口被拽向上方」时补回。
        self._pending_scroll_restore = self._parent_scroll_vbar_value()
        if self._current_tab == "history":
            self._prepare_history_render_queue(skip_count=skip)
        else:
            self._prepare_archived_render_queue(skip_count=skip)
        self._render_batch_index = 0
        QTimer.singleShot(0, self._process_render_batch)

    def _on_load_more(self):
        """加载下一批会话（增量追加）"""
        skip = self._show_limit
        self._show_limit += self._page_size
        self._render_incremental(skip)

    def _parent_scroll_area(self):
        """沿父链找宿主滚动区（找不到返回 None）"""
        parent = self.parent()
        while parent:
            scroll_area = getattr(parent, "_scroll_area", None)
            if scroll_area is not None:
                return scroll_area
            parent = parent.parent()
        return None

    def _parent_scroll_vbar_value(self) -> Optional[int]:
        """沿父链找宿主滚动区，返回当前垂直滚动值（找不到返回 None）"""
        scroll_area = self._parent_scroll_area()
        if scroll_area is None:
            return None
        return scroll_area.verticalScrollBar().value()

    def _capture_scroll_anchor(self) -> None:
        """全量重建前钉住内容最小高度，防 QScrollArea 在清空瞬塌时 clamp 滚动值。

        QScrollArea 的 value 上限随内容高度变化：条目被 ``_clear_content`` 摘出
        布局后内容高度落到 viewport 高，range 上限随之缩到同值，Qt 自动把 value
        clamp 到新上限（用户在列表深处时表现 = 滚轮跳到上方）。

        钉住的是**最小值**，不阻碍重建后内容变高（min 不封顶）；渲染收尾由
        ``_release_scroll_anchor`` 放开。内容本就不满一屏（无可滚）时不动。
        """
        self._scroll_anchor_widget = None
        scroll_area = self._parent_scroll_area()
        if scroll_area is None:
            return
        content_widget = scroll_area.widget()
        if content_widget is None:
            return
        height = content_widget.height()
        viewport_h = scroll_area.viewport().height()
        if height <= viewport_h:
            return  # 无可滚空间：塌不塌都不影响 value
        content_widget.setMinimumHeight(height)
        self._scroll_anchor_widget = content_widget

    def _ensure_content_fits(self) -> None:
        """内容高度不足时撑开一拍（防「列表挤成一条条、滚轮无效」）

        QScrollArea(widgetResizable) 只在自身被 resize / 收到布局请求时按
        ``qSmartMinSize`` 结算一次内容尺寸。页面若在「未显示 / 尺寸未结算」
        阶段完成分批渲染，那次结算把内容 widget 定在 viewport 高度；之后
        条目入布局、最小高度涨到远大于 viewport，却不再有一次结算 —— 内容
        停在 viewport 高，QVBoxLayout 只能把几十个条目等比压到十几像素，
        滚动条 range 恒为 0（实测 content=826 / minimumSizeHint=1546 /
        range=0..0，条目 45px → 19px）。

        修法：把内容最小高度显式钉到布局最小高度一拍。setMinimumHeight 会
        同步触发 widget resize → QScrollArea 重新结算，尺寸与 range 恢复；
        下一拍放开临时 min（已结算的尺寸不会回缩）。内容本就够高时是空操作。
        """
        scroll_area = self._parent_scroll_area()
        if scroll_area is None:
            return
        content_widget = scroll_area.widget()
        layout = self.get_content_layout()
        if content_widget is None or layout is None:
            return
        try:
            need = max(layout.minimumSize().height(), content_widget.minimumSizeHint().height())
            if need <= content_widget.height():
                return
            content_widget.setMinimumHeight(need)
        except RuntimeError:
            return  # 页面/内容已销毁
        QTimer.singleShot(0, lambda: self._release_fit_floor(content_widget))

    @staticmethod
    def _release_fit_floor(content_widget) -> None:
        """放开 ``_ensure_content_fits`` 临时钉住的最小高度"""
        try:
            content_widget.setMinimumHeight(0)
        except RuntimeError:
            pass

    def showEvent(self, event):  # noqa: N802 (Qt 命名)
        """页面显示后再兜一次内容高度校正

        首屏渲染常在页面显示前完成，见 ``_ensure_content_fits``。延迟一拍：
        showEvent 时滚动区尺寸尚未结算，立即量到的 viewport 还是旧值。
        """
        super().showEvent(event)
        QTimer.singleShot(0, self._ensure_content_fits)

    def _release_scroll_anchor(self) -> None:
        """放开 ``_capture_scroll_anchor`` 钉住的最小高度（延迟一拍等布局落地）"""
        content_widget = self._scroll_anchor_widget
        self._scroll_anchor_widget = None
        if content_widget is None:
            return
        # 延迟一拍：本拍重建条目刚入布局、高度尚未结算完成，立即放开会把
        # min 拿掉再量一次，等于没钉。
        QTimer.singleShot(0, lambda: content_widget.setMinimumHeight(0))

    def _restore_scroll_if_pending(self):
        """渲染完成后补回被压缩的滚动位置（延迟一拍等布局生效）。

        只补偿「视口被系统拽向上方」（value < 记录值）的情形：追加期间用户
        若主动向下滚动，不应被反向拉回。
        """
        if self._pending_scroll_restore is None:
            return
        target = self._pending_scroll_restore
        self._pending_scroll_restore = None

        def _apply():
            parent = self.parent()
            while parent:
                scroll_area = getattr(parent, "_scroll_area", None)
                if scroll_area is not None:
                    sb = scroll_area.verticalScrollBar()
                    if sb.value() < target:
                        sb.setValue(min(target, sb.maximum()))
                    return
                parent = parent.parent()

        QTimer.singleShot(0, _apply)

    def _cleanup_orphan_archived_cards(self, active_paths: set):
        """清理不再显示的归档缓存卡片（搜索过滤时不清理）"""
        if self._search_filter:
            return
        orphan_paths = set(self._cached_archived.keys()) - active_paths
        for fp in orphan_paths:
            card = self._cached_archived.pop(fp, None)
            if card:
                card.deleteLater()

    def _on_card_clicked(self, index: int):
        self.sessionSelected.emit(index)

    def _on_team_member_selected(self, member_record: dict):
        """团队合并条目成员行被点击 → 转发给 main_widget 进入该会话"""
        self.memberSelected.emit(member_record)

    def _on_card_deleted(self, index: int):
        self.sessionArchived.emit(index)

    def _on_archived_restored(self, file_path: str):
        """恢复归档会话"""
        self.sessionRestored.emit(file_path)

    def _on_archived_deleted(self, file_path: str):
        """彻底删除归档会话"""
        self.sessionPermanentlyDeleted.emit(file_path)

    # ==================== 拖放和导入功能 ====================

    def dragEnterEvent(self, event: QDragEnterEvent):
        """处理拖入事件"""
        if event.mimeData().hasUrls():
            # 检查是否包含 JSON 文件
            urls = event.mimeData().urls()
            for url in urls:
                if url.isLocalFile() and url.toLocalFile().endswith(".json"):
                    event.acceptProposedAction()
                    return
        super().dragEnterEvent(event)

    def dragLeaveEvent(self, event):
        """处理拖离事件"""
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        """处理文件放下事件"""
        if event.mimeData().hasUrls():
            json_files = []
            for url in event.mimeData().urls():
                if url.isLocalFile():
                    file_path = url.toLocalFile()
                    if file_path.endswith(".json"):
                        json_files.append(file_path)

            if json_files:
                self._handle_import_files(json_files)
                event.acceptProposedAction()
                return

        super().dropEvent(event)

    def _handle_import_files(self, file_paths: List[str]):
        """处理导入的文件列表"""
        for file_path in file_paths:
            self.sessionImported.emit({"file_path": file_path})

    def get_import_button_handler(self):
        """返回一个可调用的导入处理函数，供外部设置"""

        def handle_import():
            dialog = ImportOptionDialog(parent=self.window())
            dialog.fileImportRequested.connect(self._on_import_from_file)
            dialog.urlImportRequested.connect(self._on_import_from_url)
            dialog.exec_()

        return handle_import

    def _on_import_from_file(self):
        """从文件导入"""
        from PyQt5.QtWidgets import QFileDialog

        files, _ = QFileDialog.getOpenFileNames(self, "导入会话", "", "JSON 文件 (*.json)")
        if files:
            self._handle_import_files(files)

    def _on_import_from_url(self):
        """从URL导入会话JSON"""
        from app.plugins.sdk import SingleInputDialog

        dialog = SingleInputDialog(
            title="🔗 从URL导入会话",
            hint="请输入会话 JSON 文件的分享链接",
            placeholder="https://example.com/xxx.json",
            default_text="https://",
            confirm_text="导入",
            cancel_text="取消",
            parent=self.window(),
        )
        dialog.confirmed.connect(self._on_url_import_confirmed)
        dialog.exec_()

    def _on_url_import_confirmed(self, url: str):
        """URL确认后的导入处理（请求在后台线程执行，不阻塞 UI）"""
        url = url.strip()
        if not url:
            return

        # 补全协议前缀
        if not (url.startswith("http://") or url.startswith("https://")):
            url = "https://" + url

        # 在后台线程拉取并校验，避免最长 30s 同步请求冻结界面
        self._url_import_thread = _UrlImportThread(url)
        self._url_import_thread.finished.connect(self._on_url_import_result)
        self._url_import_thread.finished.connect(self._url_import_thread.deleteLater)
        self._url_import_thread.start()

    @pyqtSlot(str, str)
    def _on_url_import_result(self, content: str, error: str):
        """后台导入线程完成后的回调（主线程执行）"""
        if error:
            from qfluentwidgets import InfoBar, InfoBarPosition
            # 挂到宿主顶层窗口（未就绪时兜底卡片所在窗口）
            _host = _caps("window.host")
            bar_parent = (_host() if _host else None) or self.window()
            InfoBar.error(
                title="导入失败",
                content=error,
                duration=3000,
                position=InfoBarPosition.BOTTOM,
                parent=bar_parent,
            )
            return

        # 保存到临时文件，复用现有导入流程
        import tempfile

        tmp = tempfile.NamedTemporaryFile(
            suffix=".json", prefix="drifox_import_url_", delete=False, mode="w", encoding="utf-8"
        )
        tmp.write(content)
        tmp_path = tmp.name
        tmp.close()

        self._handle_import_files([tmp_path])


class ImportOptionDialog(MaskDialogBase):
    """导入选项弹框：从文件导入 / 从URL导入，与 SingleInputDialog 同款样式"""

    fileImportRequested = pyqtSignal()
    urlImportRequested = pyqtSignal()

    DEFAULT_WIDTH = 400
    DEFAULT_HEIGHT = 300

    def __init__(self, parent=None):
        super().__init__(parent)
        self._init_ui()

    def _init_ui(self):
        Colors.refresh()
        self.setShadowEffect(60, (0, 10), QColor(0, 0, 0, 100))
        self.setClosableOnMaskClicked(True)
        self.setDraggable(True)
        self.setMaskColor(QColor(0, 0, 0, 76))

        self.widget.setObjectName("importOptionDialogWidget")
        self.widget.setStyleSheet(f"""
            #importOptionDialogWidget {{
                background-color: {Colors.CONTENT_BG};
                border: 1px solid {Colors.BORDER};
                border-radius: 8px;
            }}
        """)

        layout = QVBoxLayout(self.widget)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(12)

        # 标题
        title_label = BodyLabel("📥 导入会话", self.widget)
        title_label.setStyleSheet(
            f"color: {Colors.TEXT_PRIMARY}; background: transparent; {get_font_family_css()} {font_size_css(16)}"
        )
        layout.addWidget(title_label)

        # 从文件导入
        file_btn = QPushButton(get_icon("folder"), "从文件导入", self.widget)
        file_btn.setCursor(Qt.PointingHandCursor)
        file_btn.setFixedHeight(56)
        file_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {Colors.CARD_BG.format(alpha=180)};
                color: {Colors.TEXT_PRIMARY};
                border: 1px solid {Colors.BORDER};
                border-radius: 8px;
                padding: 8px 16px;
                text-align: left;
                {get_font_family_css()} {font_size_css(14)}
            }}
            QPushButton:hover {{
                background-color: {Colors.HOVER_BG};
                border-color: {Colors.INFO};
            }}
        """)
        file_btn.clicked.connect(lambda: self._on_choose("file"))
        layout.addWidget(file_btn)

        # 文件导入说明
        file_hint = CaptionLabel("选择本地 JSON 会话文件导入", self.widget)
        file_hint.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background: transparent; "
            f"{get_font_family_css()} {font_size_css(10)}; padding-left: 4px;"
        )
        layout.addWidget(file_hint)

        # 从URL导入
        url_btn = QPushButton(get_icon("link"), "从URL导入", self.widget)
        url_btn.setCursor(Qt.PointingHandCursor)
        url_btn.setFixedHeight(56)
        url_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {Colors.CARD_BG.format(alpha=180)};
                color: {Colors.TEXT_PRIMARY};
                border: 1px solid {Colors.BORDER};
                border-radius: 8px;
                padding: 8px 16px;
                text-align: left;
                {get_font_family_css()} {font_size_css(14)}
            }}
            QPushButton:hover {{
                background-color: {Colors.HOVER_BG};
                border-color: {Colors.INFO};
            }}
        """)
        url_btn.clicked.connect(lambda: self._on_choose("url"))
        layout.addWidget(url_btn)

        # URL导入说明
        url_hint = CaptionLabel("输入会话 JSON 文件的分享链接", self.widget)
        url_hint.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background: transparent; "
            f"{get_font_family_css()} {font_size_css(10)}; padding-left: 4px;"
        )
        layout.addWidget(url_hint)

        layout.addStretch()

        # 取消按钮
        cancel_btn = PushButton("取消", self.widget)
        cancel_btn.setStyleSheet(f"""
            PushButton {{
                background-color: {Colors.CARD_BG.format(alpha=180)};
                color: {Colors.TEXT_PRIMARY};
                border: 1px solid {Colors.BORDER};
                border-radius: 6px;
                padding: 4px 20px;
                {font_size_css(12)}
            }}
            PushButton:hover {{
                background-color: {Colors.HOVER_BG};
                border-color: {Colors.BORDER_ACCENT};
            }}
        """)
        cancel_btn.clicked.connect(self.close)
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        btn_layout.addWidget(cancel_btn)
        layout.addLayout(btn_layout)

        self.widget.setFixedSize(self.DEFAULT_WIDTH, self.DEFAULT_HEIGHT)
        self._center_widget()

    def _center_widget(self):
        x = max(0, (self.width() - self.widget.width()) // 2)
        y = max(0, (self.height() - self.widget.height()) // 2)
        self.widget.move(x, y)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._center_widget()

    def _on_choose(self, choice: str):
        self.close()
        if choice == "file":
            self.fileImportRequested.emit()
        else:
            self.urlImportRequested.emit()
