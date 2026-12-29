# -*- coding: utf-8 -*-
"""
文件提及卡片 - 输入 @ 时展开，显示当前根目录文件列表

触发方式：在输入框输入 @ 后，卡片自动展开
数据来源：当前工作目录下的文件列表
交互方式：↑/↓ 导航，Enter 选中，Esc 关闭
选中后：文件以 attachment chip 形式添加到输入框上方
"""

import fnmatch
import os
import re
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Dict, List, NamedTuple, Optional, Set, Tuple

from loguru import logger
from PyQt5.QtCore import QFileSystemWatcher, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QMouseEvent, QPainter, QPixmap
from PyQt5.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

if TYPE_CHECKING:
    pass

from ....qt.controls import ScrollArea
from ....utils.design_tokens import (
    Animations,
    CardStyles,
    Colors,
    font_size_css,
    get_unified_scrollbar_style,
    qcolor_from_token,
    set_style_sheet_if_changed,
)
from ....utils.motion import HoverMotion, LoopTimer
from ....utils.scroll_tuning import install_fast_wheel
from ....utils.appearance import get_font_family_css, get_icon
from ..._bounded_caches import _BoundedLRUCache
from .completion_row import CompletionKey, CompletionRow
from ...elided_label import _ElidedLabel
from ...waiting_dots import DOTS_WIDTH, PERIOD_MS, paint_waiting_dots

ITEM_HEIGHT = 36
MAX_VISIBLE_ITEMS = 14

# 面包屑路径条高度（顶部「工作区 > a > b」导航，可点击跳上级目录）
BREADCRUMB_HEIGHT = 32

# 只挂载可见行和上下缓冲区。总高度取完整结果集，键盘可直达末项。
INITIAL_RENDER_COUNT = 24

# 文件缓存硬上限：递归扫描累计到该数量即停止（防呆，避免根目录指到 C:\ 等爆炸）。
# 扫描已改为后台线程执行（不阻塞 UI），故上限从 2000 大幅放宽到 100000；
# 命中上限时 _on_scan_finished 会记日志告警。
MAX_SCAN_ITEMS = 100000

# 增量扫描（主线程、目录变更事件触发）的软上限：保留旧 2000 量级，
# 避免新建超大目录时主线程递归扫描导致 tab 切换尖峰；全量由后台扫描兜底。
MAX_INCREMENTAL_SCAN_ITEMS = 2000

# 实时查询每次处理一片就交还事件循环，限制连续输入时旧查询占用主线程的时间。
_SEARCH_BATCH = 4096


# gitignore 规则的匹配形态（按形态选择最廉价的比较方式）
_KIND_EXACT_PATH = 0  # 无通配符且含 "/"   → rel_path 字符串相等
_KIND_EXACT_NAME = 1  # 无通配符的纯文件名 → basename 字符串相等
_KIND_DIR_NAME = 2  # 无通配符且以 "/" 结尾 → 根层级目录前缀匹配
_KIND_REGEX = 3  # 含通配符 → 预编译正则


class IgnoreRules:
    """预编译的 gitignore 规则集合（语义：按文件顺序逐条匹配，最后一条生效）

    [PERF] 旧实现对每个 entry 逐条调用 fnmatch.fnmatch()，其内部每次都要做
           lru_cache 查表 + os.path.normcase + 正则匹配；63 条规则 × 数千条目时
           这一项占到全量扫描耗时的 88%（实测 113ms 中的 99ms）。
           这里在扫描开始前一次性把规则分类，匹配时走最廉价的比较：
             无通配符 + 含 "/"   → 字符串相等（rel_path）
             无通配符 + 纯文件名 → 字符串相等（basename）
             无通配符 + 目录     → 前缀匹配（根层级，与原 fnmatch 行为等价）
             含通配符            → 预编译正则
           实测 DriFox 项目（63 规则 / 1259 条目）扫描 113ms → 33ms，结果完全一致。

    纯 Python 对象，不触碰 Qt，可安全地在后台扫描线程中共享。
    """

    __slots__ = ("_rules",)

    # 按内容缓存编译结果：增量扫描路径会反复用同一份规则
    _compile_cache: Dict[Tuple[str, ...], "IgnoreRules"] = {}
    _CACHE_MAX = 8

    def __init__(self, patterns: List[str]):
        rules: List[Tuple[bool, int, object, bool, bool, str]] = []
        for raw in patterns:
            if not raw:
                continue
            negate = raw.startswith("!")
            p = raw[1:] if negate else raw
            if not p:
                continue
            trailing = p.endswith("/")
            p_trail = p.rstrip("/")
            if not p_trail:
                continue
            has_slash = "/" in p_trail
            p_norm = os.path.normcase(p_trail)
            if not any(c in p_trail for c in "*?["):
                if has_slash:
                    kind: int = _KIND_EXACT_PATH
                elif trailing:
                    kind = _KIND_DIR_NAME
                else:
                    kind = _KIND_EXACT_NAME
                matcher: object = p_norm
            else:
                kind = _KIND_REGEX
                matcher = re.compile(fnmatch.translate(p_norm)).match
            rules.append((negate, kind, matcher, has_slash, trailing, p_norm))
        self._rules = rules

    @classmethod
    def compile(cls, patterns: List[str]) -> "IgnoreRules":
        """编译并按内容缓存（避免增量路径反复编译同一份规则）"""
        key = tuple(patterns)
        hit = cls._compile_cache.get(key)
        if hit is not None:
            return hit
        obj = cls(patterns)
        if len(cls._compile_cache) >= cls._CACHE_MAX:
            cls._compile_cache.clear()
        cls._compile_cache[key] = obj
        return obj

    def matches(self, name: str, rel_path: str, parts_lower: List[str], is_dir: bool) -> bool:
        """判断条目是否被 gitignore 命中（大小写不敏感，与 fnmatch 行为一致）

        Args:
            name: 条目名（basename）
            rel_path: 相对根目录的路径（已用 "/" 分隔）
            parts_lower: 路径各层级的小写列表（由调用方预计算，避免重复 split/lower）
            is_dir: 是否为目录
        """
        rules = self._rules
        if not rules:
            return False
        name_cmp = os.path.normcase(name)
        path_cmp = os.path.normcase(rel_path.replace("\\", "/"))
        ignored = False
        for negate, kind, matcher, has_slash, trailing, p_trail in rules:
            hit = False
            if kind == _KIND_EXACT_PATH:
                hit = path_cmp == p_trail
            elif kind == _KIND_EXACT_NAME:
                hit = name_cmp == p_trail
            elif kind == _KIND_DIR_NAME:
                hit = path_cmp == p_trail or path_cmp.startswith(p_trail + "/")
            else:
                if matcher(path_cmp) is not None:
                    hit = True
                elif not has_slash and matcher(name_cmp) is not None:
                    hit = True
                elif trailing and (path_cmp == p_trail or path_cmp.startswith(p_trail + "/")):
                    hit = True
            if hit:
                ignored = not negate
        return ignored


_always_ignore_cache = None  # type: ignore[var-annotated]


def _get_always_ignore():
    """构建（并缓存）「总是忽略」规则的预编译形式

    返回 (小写目录名 frozenset, 扩展名 tuple, 目录通配符正则 tuple)。
    这些集合是硬编码类属性，构建一次即可复用；若运行时被改写，可调用
    FileMentionCard.invalidate_ignore_cache() 使缓存失效。
    """
    global _always_ignore_cache
    if _always_ignore_cache is None:
        _always_ignore_cache = (
            frozenset(d.lower() for d in FileMentionCard._IGNORED_DIRS),
            tuple(FileMentionCard._IGNORED_EXT),
            tuple(re.compile(fnmatch.translate(p.lower())).match for p in FileMentionCard._IGNORED_DIR_PATTERNS),
        )
    return _always_ignore_cache


def _file_sort_key(item):
    return item["type"] != "dir", item["name"].lower()


class _FileMatches(NamedTuple):
    files: list[dict[str, str]]
    size: int
    ranked: list[dict[str, str]]
    raw: list[dict[str, str]]


class _DirectoryIndex:
    """沿用扫描的目录优先顺序，按父路径保存引用。浏览和搜索共享原始文件清单。"""

    def __init__(self, files):
        self.files = files
        self.size = len(files)
        self.children = {}
        self.paths = {}
        for item in files:
            path = item["relative_path"]
            parent = path.rpartition("/")[0]
            # 本级名称就是原文件名。把展示字段随清单准备好，避免每次进入大目录复制全层。
            item["display_name"] = item["name"]
            self.children.setdefault(parent, []).append(item)
            if item["type"] == "dir":
                item["enterable"] = True
                self.paths.setdefault(path.lower(), path)


def _scan_tree(root_dir: str, rules: "IgnoreRules", max_items: int):
    """递归扫描目录树（纯 Python，供后台线程执行，不触碰任何 Qt 对象）

    [PERF] 相比旧实现的两处关键优化：
    1. 忽略判定改为内联快速路径 + IgnoreRules 预编译规则，避免每条 entry
       调用一次 Python 闭包（is_ignored_fn）并逐条跑 fnmatch；
    2. 递归时传递父层级的 parts_lower，省去每条 entry 的 split() + lower()。

    返回 (items, snapshots, watched, truncated)：
    - items: 文件缓存条目列表（达到 max_items 即停止）
    - snapshots: 目录绝对路径 → 文件名集合
    - watched: 需要注册文件系统监视器的目录集合
    - truncated: 是否因达到 max_items 上限而截断
    """
    items: List[Dict[str, str]] = []
    snapshots: Dict[str, Set[str]] = {}
    watched: Set[str] = set()
    truncated = False

    # 局部绑定：避免热循环内反复做类属性/全局查找
    ignored_dirs, ignored_ext, ignored_dir_patterns = _get_always_ignore()

    def walk(dirpath: str, rel_prefix: str, parent_parts: List[str]):
        nonlocal truncated
        dirpath = os.path.normpath(dirpath)
        watched.add(dirpath)
        names: Set[str] = set()
        try:
            with os.scandir(dirpath) as it:
                for entry in it:
                    if len(items) >= max_items:
                        truncated = True
                        return
                    name = entry.name
                    rel = f"{rel_prefix}/{name}" if rel_prefix else name
                    is_dir = entry.is_dir(follow_symlinks=False)
                    name_lower = name.lower()
                    parts = parent_parts + [name_lower]

                    # ---- 内联忽略判定（快速路径优先）----
                    skip = False
                    for part in parts:
                        if part in ignored_dirs:
                            skip = True
                            break
                    if not skip and ignored_dir_patterns:
                        for part in parts:
                            for rx in ignored_dir_patterns:
                                if rx(part):
                                    skip = True
                                    break
                            if skip:
                                break
                    if not skip and not is_dir:
                        for ext in ignored_ext:
                            if name_lower.endswith(ext):
                                skip = True
                            if skip:
                                break
                    # 目录才走 gitignore 判定（目录规则决定递归剪枝：build/、dist 等）；
                    # 文件级 gitignore 规则（如 *.json）不再过滤——@ 卡的场景是把文件
                    # 喂给 AI，config.json 这类被 gitignore 的文件恰恰是高频需求，
                    # 照搬 gitignore 会让大半内容在列表中消失（实测 config/_tools 全空）
                    if not skip and is_dir and rules.matches(name, rel, parts, True):
                        skip = True
                    if skip:
                        continue

                    names.add(name)
                    items.append(
                        {
                            "name": name,
                            "path": os.path.normpath(entry.path),
                            "relative_path": rel,
                            "type": "dir" if is_dir else "file",
                        }
                    )
                    if is_dir:
                        walk(os.path.normpath(entry.path), rel, parts)
        except (PermissionError, FileNotFoundError, OSError):
            pass
        snapshots[dirpath] = names

    walk(root_dir, "", [])
    return items, snapshots, watched, truncated


# 头像 pixmap 缓存：{icon_path: QPixmap}（mention 条目头像，尺寸固定 20×20）
_MENTION_ICON_CACHE: Dict[str, QPixmap] = {}
_MENTION_ICON_CACHE_MAX = 32  # 头像数量有限，封顶防异常环境膨胀（对齐 _FILE_ITEM_BG_CSS_CACHE 先例）
_MENTION_ICON_SIZE = 20


def _mention_icon_pixmap(icon_path: str) -> Optional[QPixmap]:
    """读 mention 条目头像为圆形 pixmap；失败返回 None（回退线性图标）

    主线程同步读小头像文件（助手头像通常 <100KB），数量有限，
    命中模块级缓存后零 I/O。
    """
    if not icon_path:
        return None
    cached = _MENTION_ICON_CACHE.get(icon_path)
    if cached is not None:
        return cached
    try:
        pm = QPixmap(icon_path)
        if pm.isNull():
            return None
        pm = pm.scaled(
            _MENTION_ICON_SIZE,
            _MENTION_ICON_SIZE,
            Qt.KeepAspectRatioByExpanding,
            Qt.SmoothTransformation,
        )
        if len(_MENTION_ICON_CACHE) >= _MENTION_ICON_CACHE_MAX:
            _MENTION_ICON_CACHE.clear()
        _MENTION_ICON_CACHE[icon_path] = pm
        return pm
    except Exception:
        return None


class _ScanIndicator(QWidget):
    """首次扫描期间占用一行，已有列表刷新时保留原来的高度与内容。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setAccessibleName("正在查找文件和会话")
        self._clock = LoopTimer(self, 33, self.update)
        self._clock.start()
        self.hide()

    def paintEvent(self, event):
        phase = time.monotonic() * 1000 / PERIOD_MS % 1 if Animations.motion_enabled() else None
        painter = QPainter(self)
        accent = qcolor_from_token(Colors.TEXT_ACCENT)
        paint_waiting_dots(painter, accent, (self.width() - DOTS_WIDTH) / 2, self.height() / 2, phase)


class _CrumbLabel(_ElidedLabel):
    """目录名过长时就地省略，点击仍按完整路径跳转。"""

    clicked = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.target = ""
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.setFixedHeight(BREADCRUMB_HEIGHT)
        self.setCursor(Qt.PointingHandCursor)
        self._hover = HoverMotion(self)

    def minimumSizeHint(self):
        # 为短目录保留原宽，长段优先省略中间部分。总宽不够时由路径条统一收窄。
        return QSize(min(56, self.sizeHint().width()), BREADCRUMB_HEIGHT)

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.target)
        else:
            super().mousePressEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        progress = self._hover.progress
        if not progress:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(qcolor_from_token(Colors.TEXT_ACCENT))
        painter.setOpacity(progress)
        width = self.width() * (0.5 + 0.5 * progress)
        painter.drawRoundedRect(QRectF((self.width() - width) / 2, self.height() - 4, width, 2), 1, 1)
        painter.end()


class FileMentionItemWidget(CompletionRow):
    """文件列表单项"""

    clicked = pyqtSignal()
    hovered = pyqtSignal(object)  # 鼠标悬停时发射自身引用

    directoryRequested = pyqtSignal(object)

    def __init__(self, file_data: Dict[str, str], query: str, parent=None):
        super().__init__(parent)
        self._data = file_data
        self._query = query
        self._path_style = None
        self._icon_key = None
        self.setFixedHeight(ITEM_HEIGHT)
        self._setup_ui()

    def _setup_ui(self):
        self.setAttribute(Qt.WA_StyledBackground, True)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 0, 12, 0)
        layout.setSpacing(8)

        self._icon_label = QLabel()
        self._icon_label.setFixedWidth(18)
        self._icon_label.setAlignment(Qt.AlignCenter)
        self._icon_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        # 图标静态样式——创建时设置一次，永不变化
        self._icon_label.setStyleSheet(f"""
            QLabel {{
                background: transparent;
                {get_font_family_css()} {font_size_css(14)};
            }}
        """)
        layout.addWidget(self._icon_label)

        # 相对路径标签（ElidedLabel，自动省略防止超出可见区域）
        rel = self._data.get("relative_path", "")
        self._path_label = _ElidedLabel(rel)
        self._path_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._path_label.setMinimumWidth(0)
        self._path_label.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        layout.addWidget(self._path_label)

        # 父路径、助手简介或会话时间，空间不足时优先让位给名称。
        self._desc_label = _ElidedLabel()
        self._desc_label.setMinimumWidth(0)
        self._desc_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._desc_label.setStyleSheet(f"""
            QLabel {{
                color: {Colors.TEXT_SECONDARY};
                {get_font_family_css()} {font_size_css(12)};
                background: transparent;
            }}
        """)
        layout.addWidget(self._desc_label, 1)

        # 右侧始终预留操作提示宽度，选中时不挤动文字。
        self._hint_label = CompletionKey(self, 58)
        layout.addWidget(self._hint_label)

        self._update_display()

    def _apply_path_style(self, section: bool):
        """路径/标题标签样式：普通条目主色 13px；分组标题次色 12px"""
        color = Colors.TEXT_SECONDARY if section else Colors.TEXT_PRIMARY
        size = 12 if section else 13
        style = (color, font_size_css(size), get_font_family_css())
        if self._path_style == style:
            return
        self._path_style = style
        self._path_label.setStyleSheet(f"""
            QLabel {{
                color: {color};
                {style[2]} {style[1]};
                background: transparent;
            }}
        """)

    def refresh_theme(self):
        """主题变更时更新文字、命中标记和当前选中态。"""
        self._desc_label.setStyleSheet(f"""
            QLabel {{
                color: {Colors.TEXT_SECONDARY};
                {get_font_family_css()} {font_size_css(12)};
                background: transparent;
            }}
        """)
        self._icon_key = None
        # 重跑显示更新：有 query 时按当前主题色重设搜索高亮
        self._update_display()
        self.update()

    @staticmethod
    def _all_highlight_queries(text: str, query: str) -> List[str]:
        """从多关键字 query 中提取所有能匹配到 text 的关键字

        返回列表可用于 _ElidedLabel.setHighlights()。
        """
        if not query or not text:
            return []
        text_lower = text.lower()
        found = []
        # 先找完整 query
        if query.lower() in text_lower:
            found.append(query)
            return found
        # 按 | & 拆解
        for or_term in query.split("|"):
            or_term = or_term.strip()
            if not or_term:
                continue
            for and_part in or_term.split("&"):
                and_part = and_part.strip()
                if and_part and and_part.lower() in text_lower and and_part not in found:
                    found.append(and_part)
        return found

    def _set_entry_icon(self, name: str, size: int = 16):
        # 文件和目录在同一屏中大量重复。滚动复用或改搜索词时保留已有图标。
        key = (name, size)
        if key != self._icon_key:
            self._icon_label.setPixmap(get_icon(name).pixmap(size, size))
            self._icon_key = key

    def _update_display(self):
        """更新路径显示（_ElidedLabel 自动处理省略，含多关键字高亮）"""
        rel = self._data.get("relative_path", "")
        item_type = self._data.get("type", "")

        muted = item_type in ("section_title", "empty_hint")
        self._apply_path_style(section=muted)
        cursor = Qt.CursorShape.ArrowCursor if muted else Qt.CursorShape.PointingHandCursor
        if self.cursor().shape() != cursor:
            self.setCursor(cursor)
        name = self._data.get("display_name") or self._data.get("name") or os.path.basename(rel)
        desc = self._data.get("description", "").strip()
        if item_type == "section_title":
            icon = {"助手": "团队", "文件": "folder", "会话": "message-square"}.get(name, "folder")
            self._set_entry_icon(icon, 15)
            desc = self._data.get("count_text", "")
        elif muted:
            self._icon_key = None
            self._icon_label.clear()
        elif item_type == "mention":
            self._icon_key = None
            avatar = _mention_icon_pixmap(self._data.get("icon_path", ""))
            self._icon_label.setPixmap(avatar or get_icon("团队").pixmap(16, 16))
        elif item_type == "session":
            self._set_entry_icon("message-square")
        else:
            icon = "folder" if item_type == "dir" else "read"
            self._set_entry_icon(icon)
            desc = rel.rpartition("/")[0] if self._query else ""

        for label, text in ((self._path_label, name), (self._desc_label, desc)):
            matches = [] if muted else self._all_highlight_queries(text, self._query)
            label.set_highlighted_text(text, matches, Colors.SEARCH_HIGHLIGHT if matches else "")
        self._update_hint()

    def _update_hint(self):
        directory = self._data.get("type") == "dir"
        self._hint_label.set_action(directory=directory)

    def update_data(self, file_data: Dict[str, str], query: str):
        """更新 widget 数据并刷新显示（用于回收复用）

        避免创建新 QWidget 的开销。
        """
        self._data = file_data
        self._query = query
        self._update_display()

    def reuse(self, file_data: Dict[str, str], query: str):
        """复用 widget，重置状态并更新数据

        与 update_data 的区别：额外重置 _hovered 和 _selected，
        防止前一次鼠标悬停/选中的状态残留到新生命周期。
        """
        self._hovered = False
        self._selected = False
        self._sync_selection()
        self.update_data(file_data, query)

    def set_selected(self, selected: bool, *, animate=True):
        """标题和空态行不可选。复用到新位置时直接显示目标状态。"""
        selected = selected and self._data.get("type") not in ("section_title", "empty_hint")
        if self._selected == selected:
            return
        super().set_selected(selected, animate=animate)
        self._update_hint()

    def enterEvent(self, event):
        # 分组标题/空态提示行不可交互：不响应 hover/选中
        if self._data.get("type") in ("section_title", "empty_hint"):
            return
        self._hovered = True
        # hover 即选中：通知父卡片同步选中索引到此 widget
        self.hovered.emit(self)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.LeftButton:
            if self._data.get("type") == "dir" and self._hint_label.geometry().contains(event.pos()):
                self.directoryRequested.emit(self._data["relative_path"])
                return
            self.clicked.emit()
        super().mousePressEvent(event)

    @property
    def item_data(self) -> Dict[str, str]:
        return self._data


class FileMentionCard(QWidget):
    """文件提及卡片 — 输入 @ 时展开显示当前目录文件"""

    fileSelected = pyqtSignal(str)  # file path
    mentionSelected = pyqtSignal(dict)  # 插件提及条目（含 provider_id）
    sessionSelected = pyqtSignal(dict)  # 历史会话引用条目（含 session_id）
    dismissed = pyqtSignal()
    # 目录浏览层变化（进/退目录）→ 参数为 "rel/path/" 形式；输入框据此同步 @ 后文本
    browseChanged = pyqtSignal(str)
    # 后台扫描完成信号（跨线程发射，队列连接回主线程应用结果）
    _scanFinished = pyqtSignal(object)
    _initialSessionsReady = pyqtSignal(object, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._all_items: List[Dict[str, str]] = []
        self._filtered_items: List[Dict[str, str]] = []
        self._group_starts: list[int] = []
        self._selected_index = 0
        self._last_selected_index = -1
        self._selected_path = None
        self._completion_budget = None
        self._item_widgets: List[FileMentionItemWidget] = []
        # 退格时原位恢复折起的行。与可见行合计最多 INITIAL_RENDER_COUNT 个。
        self._spare_rows: List[FileMentionItemWidget] = []
        self._visible = False
        self._current_query = ""
        self._root_dir: str = ""
        self._additional_roots: tuple[str, ...] = ()
        self._file_cache: List[Dict[str, str]] = []
        self._directory_index = None
        self._file_searches = _BoundedLRUCache(max_entries=4)
        self._cache_dirty = True
        self._gitignore_patterns: List[str] = []  # .gitignore 模式缓存
        self._ignore_rules: "IgnoreRules" = IgnoreRules([])  # 预编译的 gitignore 规则（扫描前更新）
        self._async_pending = False  # 异步扫描进行中标志，防重复调度
        self._scanning = False  # 扫描进行中标志，防止自身扫描触发目录变化信号
        self._pending_refresh = False  # 扫描完成后是否需要刷新显示
        self._pending_query = ""  # 扫描期间缓存的 query（完成后用于刷新）
        self._scan_thread: Optional[threading.Thread] = None  # 后台扫描线程引用
        self._scan_generation = 0  # 扫描代次：根目录切换时递增，用于丢弃过期后台扫描结果
        self._rendered_count = 0
        self._window_start = 0
        self._windowed = False
        self._window_query = None
        self._binding_window = False
        # 目录浏览层（DSH 式）：空串 = 根目录；Tab 进入子目录后为其相对路径。
        # 仅在无 query（浏览模式）时生效；有 query 时始终全局搜索。
        self._browse_rel = ""
        # ---- 历史会话列表缓存：load_items 每次按键都会触发，SQLite get_all
        #      是磁盘 I/O，不能每次按键同步查库（实测为输入卡顿主因）。
        #      TTL 内直接复用内存缓存；切换根目录时失效。
        self._session_items_cache: List[Dict[str, str]] = []
        self._session_cache_at: float = 0.0
        # 会话池 TTL：30s。搜索池扩到 2000 条后单次拉取 ~50ms（实测，含行映射），
        # 不能随 5s TTL 每次过期都打主线程；会话标题低频变，30s 陈旧可接受，
        # 切换项目/根目录立即失效（show_card 置零）。
        self._SESSION_CACHE_TTL = 30.0
        # 文件缓存 TTL：只监听根目录（全目录 addPath 在 macOS 上 30ms/个），
        # 深层新增/删除靠这个 TTL 触发后台重扫发现。重扫在后台线程，
        # 本仓 1009 目录实测 32ms，2s 足够新且不浪费。
        self._CACHE_TTL_S = 2.0
        # 会话量级口径：搜索池要覆盖历史全量（曾用 limit=30 导致只能搜到最近 30 条），
        # 浏览模式展示量保持卡片有限高度内的合理值
        self._SESSION_SEARCH_LIMIT = 2000
        self._SESSION_BROWSE_LIMIT = 30
        # TTL 过期后台刷新状态：首键返回旧缓存即时响应，线程预取新数据下次生效
        self._session_refreshing = False
        self._session_refresh_thread: Optional[threading.Thread] = None
        # 历史会话跨项目搜索。项目名用于拒绝切换前的异步结果。
        self._session_project = ""
        self._breadcrumb_sig = None  # 面包屑当前段签名（避免每次按键重建控件）
        # 滚动后短窗内抑制 hover→选中同步：滚轮滚动时内容掠过静止鼠标，
        # 逐行触发 enterEvent→hovered→ensureWidgetVisible→再滚动，
        # 形成反馈循环（滚动拉扯 + 每行一次 unpolish/polish，快速滚动时整卡抖动卡顿）。
        self._hover_suppress_until = 0.0  # time.monotonic() 时刻

        # ---- 文件系统监视器：本地新增/删除文件时自动标记缓存失效 ----
        self._fs_watcher = QFileSystemWatcher(self)
        self._fs_watcher.directoryChanged.connect(self._on_directory_changed)
        self._watched_dirs: Set[str] = set()
        # 缓存时间戳：卡片每次打开时按 TTL 判定是否后台重扫（替代全目录 watcher）
        self._cache_at: float = 0.0

        # ---- 目录快照：记录每个目录下的文件名集合，用于增量 diff ----
        self._dir_snapshots: Dict[str, Set[str]] = {}

        # ---- 增量更新防抖计时器：合并连续文件系统事件 ----
        self._incr_timer = QTimer(self)
        self._incr_timer.setSingleShot(True)
        self._incr_timer.setInterval(
            500
        )  # 500ms 覆盖 IDE 批量创建/删除（200→500：合并更多连续事件，降低 tab 切换尖峰）
        self._incr_timer.timeout.connect(self._do_incremental_update)
        self._changed_dirs: Set[str] = set()

        # ---- 防抖计时器：合并连续快速敲键的筛选调用 ----
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(0)  # 0ms → 下一轮事件循环执行
        self._filter_timer.timeout.connect(self._do_filter_and_render)
        self._filter_steps = None

        self.setVisible(False)
        self._setup_ui()
        # 后台扫描完成 → 回主线程应用结果（跨线程，Qt 自动使用队列连接）
        self._scanFinished.connect(self._on_scan_finished)
        self._initial_session_key = None
        self._initialSessionsReady.connect(self._on_initial_sessions_ready)

    def sizeHint(self):
        """返回卡片期望高度。

        Qt 的 QWidgetItem::sizeHint() 不尊重 setFixedHeight/setMinimumHeight 约束，
        它只读 raw sizeHint()。这里显式返回 minimumHeight() 确保容器 _do_expand
        能读到正确的卡片高度，而不是空 QScrollArea 返回的 QSize(0, 0)。
        """
        mh = self.minimumHeight()
        if mh > 0:
            w = super().sizeHint().width()
            if w <= 0:
                w = self.width()
            return QSize(w, mh)
        return super().sizeHint()

    def _setup_ui(self):
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        # 自定义 QWidget 子类不设 WA_StyledBackground 时，QSS 写的背景/边框/圆角
        # 一行都不会绘制（见 CardStyles.floating 说明）。
        self.setAttribute(Qt.WA_StyledBackground, True)

        Colors.refresh()
        style = CardStyles.floating("FileMentionCard", alpha=255, border="rgba(128,128,128,0.32)")
        self.setStyleSheet(style + "FileMentionCard {border-radius: 16px;}")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # ---- 面包屑路径条：工作区 > a > b，段可点击跳转到对应层级 ----
        self._breadcrumb_bar = QWidget(self)
        self._breadcrumb_bar.setAttribute(Qt.WA_StyledBackground, True)
        self._breadcrumb_bar.setFixedHeight(BREADCRUMB_HEIGHT)
        self._breadcrumb_bar.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self._breadcrumb_bar.setStyleSheet("background: transparent; border: none;")
        crumb_layout = QHBoxLayout(self._breadcrumb_bar)
        crumb_layout.setContentsMargins(12, 0, 12, 0)
        crumb_layout.setSpacing(4)
        crumb_layout.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self._crumb_layout = crumb_layout
        self._crumb_labels: List[QLabel] = []
        layout.addWidget(self._breadcrumb_bar)

        # 滚动区域
        self._scroll_area = ScrollArea(self)
        self._scroll_area.setWidgetResizable(True)
        install_fast_wheel(self._scroll_area)
        self._scroll_area.setFrameShape(ScrollArea.NoFrame)
        self._scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._scroll_area.setStyleSheet(f"""
            QScrollArea, QScrollArea * {{
                background: transparent;
                border: none;
                padding: 0;
                margin: 0;
            }}
            {get_unified_scrollbar_style(8)}
        """)

        self._scroll_content = QWidget()
        self._scroll_content.setStyleSheet("background: transparent; border: none;")
        self._scroll_layout = QVBoxLayout(self._scroll_content)
        self._scroll_layout.setContentsMargins(0, 0, 0, 0)
        self._scroll_layout.setSpacing(0)

        self._scroll_area.setWidget(self._scroll_content)
        self._scroll_area.viewport().setStyleSheet("background: transparent; border: none; padding: 0; margin: 0;")
        # 按绝对滚动位置复用当前窗口的行。
        self._scroll_area.verticalScrollBar().valueChanged.connect(self._on_scroll)
        layout.addWidget(self._scroll_area)
        self._indicator = _ScanIndicator(self)
        layout.addWidget(self._indicator)

    def _show_scan_indicator(self, loading):
        if self._indicator.isVisibleTo(self) == loading:
            return
        self._scroll_area.setVisible(not loading)
        self._breadcrumb_bar.setVisible(not loading and (self._completion_budget is None or bool(self._browse_rel)))
        self._indicator.setVisible(loading)

    def refresh_style(self):
        """响应主题切换：重烘焙卡片表面 + 滚动区 QSS + 已渲染条目

        卡片表面走 CardStyles.floating（CARD_BG/BORDER 主题源色），只在
        __init__ 烘焙一次会停留构造时主题（浅色构建 → 切深色后白底停留）。
        滚动条色取自 Colors.SCROLLBAR_HANDLE_BG（主题源属性），随主题重建并
        强制 unpolish/polish 即时生效。已渲染条目的文字/高亮色同理，逐个
        refresh_theme（懒加载下通常仅几十个，成本可忽略）。
        """
        Colors.refresh()
        style = CardStyles.floating("FileMentionCard", alpha=255, border="rgba(128,128,128,0.32)")
        self.setStyleSheet(style + "FileMentionCard {border-radius: 16px;}")
        if hasattr(self, "_scroll_area") and self._scroll_area is not None:
            self._scroll_area.setStyleSheet(f"""
                QScrollArea, QScrollArea * {{
                    background: transparent;
                    border: none;
                    padding: 0;
                    margin: 0;
                }}
                {get_unified_scrollbar_style(8)}
            """)
            self._scroll_area.viewport().setStyleSheet("background: transparent; border: none; padding: 0; margin: 0;")
            for sb in (self._scroll_area.verticalScrollBar(), self._scroll_area.horizontalScrollBar()):
                if sb is not None:
                    sb_style = sb.style()
                    if sb_style is not None:
                        sb_style.unpolish(sb)
                        sb_style.polish(sb)
        # 已渲染条目：文字色/高亮色随主题
        for w in (*self._item_widgets, *self._spare_rows):
            try:
                w.refresh_theme()
            except RuntimeError:
                continue
        # 同一路径的文字色和字号也会变化。
        self._breadcrumb_sig = None
        self._update_breadcrumb()

    def set_root_dir(self, root_dir: str, additional_roots=()):
        """设置根目录（自动归一化路径，避免 Windows 上混合斜杠）"""
        root_dir = os.path.normpath(root_dir) if root_dir else root_dir
        extras = tuple(os.path.normpath(path) for path in additional_roots)
        if root_dir != self._root_dir or extras != self._additional_roots:
            if self._root_dir:
                self._file_cache.clear()
            self._file_searches.clear()
            self._directory_index = None
            # 等待新目录时，旧行不能再响应 Enter 或继续显示。
            self._filter_timer.stop()
            self._filter_steps = None
            self._filtered_items = []
            self._group_starts = []
            self._cache_at = 0.0
            self._root_dir = root_dir
            self._additional_roots = extras
            self._changed_dirs.clear()
            self._browse_rel = ""
            self._cache_dirty = True
            self._scan_generation += 1  # 使进行中的后台扫描结果作废
            self._update_fs_watcher()

    def _update_fs_watcher(self):
        """重置文件系统监视器：移除旧路径，监视新根目录

        切换项目/根目录时，同时清理旧快照和监视器，避免累积泄漏。
        """
        if self._watched_dirs:
            self._fs_watcher.removePaths(list(self._watched_dirs))
            self._watched_dirs.clear()
        self._dir_snapshots.clear()
        for root in (self._root_dir, *self._additional_roots):
            if root and os.path.isdir(root):
                self._watched_dirs.add(root)
                self._fs_watcher.addPath(root)

    def _on_directory_changed(self, path: str):
        """目录内容变化 → 收集变化目录，启动防抖定时器，到期后增量更新缓存

        排除自身扫描期间触发的信号（某些平台 os.scandir 读目录时可能触发事件）。
        """
        if self._scanning:
            return
        self._changed_dirs.add(os.path.normpath(path))
        self._incr_timer.start()

    def _do_incremental_update(self):
        """防抖定时器超时后执行增量更新：处理累积的变化目录。

        [PERF] 单轮最多处理 8 个目录，剩余目录留在 _changed_dirs 并重启
        防抖定时器下轮继续——避免一次文件系统风暴（IDE 批量保存/目录重建）
        在主线程上同步扫描大量目录造成 tab 切换尖峰（T22 实测 file_mention
        占首切卡顿 56%）。
        """
        dirs = list(self._changed_dirs)  # set → list：可切片（_changed_dirs 为 Set[str]）
        self._changed_dirs.clear()

        if not self._root_dir or not os.path.isdir(self._root_dir):
            return

        if self._additional_roots or len(self._file_cache) > _SEARCH_BATCH:
            # 多根有显示前缀，大清单在主线程增删会触发全量排序和索引重建。
            # 复用带代次校验的后台扫描，隐藏时只标脏，下次展开再刷新。
            self.invalidate_cache()
            if self._visible and not self._async_pending and not self._pending_refresh:
                self._pending_query = self._current_query
                self._async_scan_and_refresh()
            return

        MAX_DIRS_PER_ROUND = 8
        processed = dirs[:MAX_DIRS_PER_ROUND]
        remaining = dirs[MAX_DIRS_PER_ROUND:]

        any_change = False
        for d in processed:
            if self._incremental_update_one(d):
                any_change = True

        if remaining:
            # 剩余目录下轮继续；重启防抖定时器（500ms）避免连续风暴时饿死
            self._changed_dirs.update(remaining)
            self._incr_timer.start()

        if any_change:
            self._sort_file_cache()
            # 如果卡片当前可见，即时刷新显示
            if self._visible:
                self._load_for_display(self._current_query)

    def _get_rel_prefix(self, abs_path: str) -> str:
        """根据根目录计算绝对路径对应的相对路径前缀"""
        if not self._root_dir:
            return ""
        try:
            rel = os.path.relpath(abs_path, self._root_dir)
            if rel == ".":
                return ""
            return rel.replace("\\", "/")
        except ValueError:
            return ""

    def _sort_file_cache(self):
        """重新排序文件缓存（目录优先，同名不区分大小写）"""
        self._file_searches.clear()
        self._file_cache.sort(key=_file_sort_key)
        self._directory_index = None

    def _directories(self):
        files = self._file_cache
        index = self._directory_index
        if index is None or index.files is not files or index.size != len(files):
            # 增量更新、手工装载的列表没有后台索引，首次浏览时补齐。
            index = self._directory_index = _DirectoryIndex(files)
            for children in index.children.values():
                children.sort(key=_file_sort_key)
        return index

    def _incremental_update_one(self, changed_dir: str) -> bool:
        """增量处理单个变化目录：diff 快照后增删缓存条目

        返回 True 表示有实际变化（新增或删除），False 表示无变化。
        """
        changed_dir = os.path.normpath(changed_dir)
        old_names = self._dir_snapshots.get(changed_dir, set())
        rel_prefix = self._get_rel_prefix(changed_dir)
        new_names: Set[str] = set()
        changed = False

        try:
            with os.scandir(changed_dir) as it:
                for entry in it:
                    name = entry.name
                    rel = f"{rel_prefix}/{name}" if rel_prefix else name
                    is_dir = entry.is_dir(follow_symlinks=False)

                    if self._is_ignored(rel, is_dir, self._gitignore_patterns):
                        continue

                    new_names.add(name)

                    if name not in old_names:
                        # ---- 新增条目 ----
                        item = {
                            "name": name,
                            "path": os.path.normpath(entry.path),
                            "relative_path": rel,
                            "type": "dir" if is_dir else "file",
                        }
                        self._file_cache.append(item)
                        changed = True

                        if is_dir:
                            # 新目录：递归扫描子文件 + 注册监视
                            self._incremental_scan_new_dir(os.path.normpath(entry.path), rel)
        except (PermissionError, FileNotFoundError, OSError):
            # 目录可能已被删除
            new_names = set()

        # ---- 删除条目 ----
        removed = old_names - new_names
        for name in removed:
            rel = f"{rel_prefix}/{name}" if rel_prefix else name
            # 移除缓存中以此路径为前缀的所有条目
            prefix = rel if rel.endswith("/") else rel + "/"
            before = len(self._file_cache)
            self._file_cache = [
                item
                for item in self._file_cache
                if item["relative_path"] != rel and not item["relative_path"].startswith(prefix)
            ]
            if len(self._file_cache) < before:
                changed = True

            # 清理快照和监视器
            self._cleanup_deleted_path(rel)

        # 更新快照
        self._dir_snapshots[changed_dir] = new_names
        return changed

    def _incremental_scan_new_dir(self, dirpath: str, rel_prefix: str):
        """递归扫描新创建的目录：填满缓存、快照、监视器

        在主线程运行（由目录变更事件触发），用 MAX_INCREMENTAL_SCAN_ITEMS 软上限
        防止新建超大目录时主线程递归扫描造成 tab 切换尖峰；完整文件列表由
        后台全量扫描（_scan_files → _scan_tree）兜底。
        """
        dirpath = os.path.normpath(dirpath)
        # 忽略目录不注册监视器、不扫描：新增 deps/node_modules 等大目录时
        # 避免全量递归扫描与后续变更事件风暴（对齐 _EXTRA_SKIP_DIRS 语义）
        rel_dir = f"{rel_prefix}/{os.path.basename(dirpath)}" if rel_prefix else os.path.basename(dirpath)
        if self._is_ignored(rel_dir, True, self._gitignore_patterns):
            return

        # 注册监视器
        if dirpath not in self._watched_dirs:
            self._watched_dirs.add(dirpath)
            self._fs_watcher.addPath(dirpath)

        # 记录快照
        max_items = MAX_INCREMENTAL_SCAN_ITEMS
        names: Set[str] = set()
        try:
            with os.scandir(dirpath) as it:
                for entry in it:
                    if len(self._file_cache) >= max_items:
                        break

                    name = entry.name
                    rel = f"{rel_prefix}/{name}" if rel_prefix else name
                    is_dir = entry.is_dir(follow_symlinks=False)

                    if self._is_ignored(rel, is_dir, self._gitignore_patterns):
                        continue

                    names.add(name)
                    item = {
                        "name": name,
                        "path": os.path.normpath(entry.path),
                        "relative_path": rel,
                        "type": "dir" if is_dir else "file",
                    }
                    self._file_cache.append(item)

                    if is_dir:
                        self._incremental_scan_new_dir(os.path.normpath(entry.path), rel)
        except (PermissionError, FileNotFoundError, OSError):
            pass

        self._dir_snapshots[dirpath] = names

    def _cleanup_deleted_path(self, rel_path: str):
        """清理已删除路径相关的快照和监视器"""
        prefix = rel_path if rel_path.endswith("/") else rel_path + "/"
        # 清理快照
        keys_to_remove = []
        for watched_path in list(self._dir_snapshots):
            # 用 _get_rel_prefix 判断是否在已删除路径下
            item_rel = self._get_rel_prefix(watched_path)
            if item_rel == rel_path or item_rel.startswith(prefix):
                keys_to_remove.append(watched_path)
        for k in keys_to_remove:
            del self._dir_snapshots[k]

        # 清理监视器
        watcher_paths_to_remove = []
        for wp in list(self._watched_dirs):
            wp_rel = self._get_rel_prefix(wp)
            if wp_rel == rel_path or wp_rel.startswith(prefix):
                watcher_paths_to_remove.append(wp)
        if watcher_paths_to_remove:
            self._fs_watcher.removePaths(watcher_paths_to_remove)
            for wp in watcher_paths_to_remove:
                self._watched_dirs.discard(wp)

    def invalidate_cache(self):
        """使缓存失效，下次 show 时重建"""
        self._cache_dirty = True

    def ensure_cache(self, root_dir: str):
        """确保文件缓存已就绪（异步预扫描）

        在下列时机调用：
        - main_widget 初始化完成后
        - 工作目录变更时

        扫描在下一轮事件循环执行，不阻塞 UI。
        用户按 @ 时若扫描未完成，show_card 也会自动触发异步扫描。
        """
        if not root_dir:
            return
        self.set_root_dir(root_dir)
        if self._cache_dirty:
            QTimer.singleShot(0, self._scan_files)

    # 总是忽略的目录名（不区分大小写精确匹配）
    _IGNORED_DIRS: Set[str] = {
        ".git",
        ".idea",
        ".vscode",
        ".venv",
        "venv",
        "env",
        "__pycache__",
        "build",
        "dist",
        "node_modules",
        ".svn",
        ".hg",
        ".bzr",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".drifox",  # 项目数据目录
        # 构建输出目录
        "target",  # Rust cargo build
        "bin",
        "obj",  # C#/.NET 构建
        # 前端框架构建缓存
        ".next",
        ".nuxt",
        # 基础设施构建缓存
        ".serverless",
        ".terraform",
        # 测试覆盖率报告
        "coverage",
        "htmlcov",
        ".coverage",
        # 日志/临时文件
        "logs",
        "log",
        "tmp",
        "temp",
        # 第三方依赖目录
        "vendor",  # Go/PHP
        "deps",  # Python/JS 插件依赖（数千文件级，见 plugin_host_service._EXTRA_SKIP_DIRS）
        "Pods",  # CocoaPods
        "Carthage",  # Carthage
        ".gradle",  # Gradle 缓存
        # Python 测试
        ".tox",
        # Python 包目录
        "site-packages",
        "lib",
        "lib64",
    }

    # 模糊匹配忽略的目录模式（fnmatch 通配符，不区分大小写）
    _IGNORED_DIR_PATTERNS: Set[str] = {
        "*venv*",  # 匹配 venv, .venv, myvenv, venv38, .venv38 等虚拟环境目录
        "*.egg-info*",  # Python egg-info 元数据目录
    }

    # 总是忽略的扩展名
    _IGNORED_EXT: Set[str] = {
        ".pyc",
        ".pyo",
        ".so",
        ".dll",
        ".dylib",
        ".egg-info",
        ".whl",
    }

    @staticmethod
    def _fuzzy_match(text: str, query: str) -> bool:
        """fuzzy 匹配：query 的字符按顺序出现在 text 中即可

        例如 "rqrmnts" 可匹配 "requirements" → r→q→r→m→n→t→s 均在 "requirements" 中按序出现。
        适用于拼写不精确但字符顺序正确的场景。
        """
        start = 0
        for char in query:
            pos = text.find(char, start)
            if pos < 0:
                return False
            start = pos + 1
        return True

    @staticmethod
    def _score_item(item: Dict[str, str], query: str, fuzzy=None) -> int:
        """根据匹配质量对单个 item 评分，0 表示不匹配

        得分梯度（确保唯一语义层级）：
          100 = 完全匹配
          80  = 文件名前缀匹配
          60  = 文件名子串匹配
          55  = 路径子串匹配（优先级低于文件名子串）
          40  = 文件名 fuzzy 匹配（query ≥3 字符才启用）
          0   = 不匹配
        """
        name_lower = item["name"].lower()

        # 大清单中绝大多数名称不含查询串。先排除未命中项，避免每项都调用 startswith。
        if query in name_lower:
            if query == name_lower:
                return 100
            return 80 if name_lower.startswith(query) else 60
        if query in item["relative_path"].lower():
            return 55
        # fuzzy 匹配（收紧：仅文件名子序列，且 query ≥3 字符才启用。
        # 路径子序列几乎永不失手——任意 2 字符都能在数千路径中按序命中，
        # 曾致搜索结果过宽；文件名短 query 同理）
        if len(query) < 3:
            return 0
        if fuzzy is not None:
            return 40 if fuzzy(name_lower) else 0
        return 40 if FileMentionCard._fuzzy_match(name_lower, query) else 0

    @staticmethod
    def _parse_gitignore(root: Path) -> List[str]:
        """解析 .gitignore 文件，返回模式列表（正反模式均已处理）

        返回的是 fnmatch 可用的模式，相对于根目录匹配。
        只支持基本的 gitignore 语法：
        - # 注释
        - ! 取反
        - / 结尾表示目录
        - 标准 glob (*, ?, [abc])
        """
        gitignore_path = root / ".gitignore"
        if not gitignore_path.exists():
            return []

        patterns = []
        try:
            text = gitignore_path.read_text(encoding="utf-8", errors="replace")
            for line in text.split("\n"):
                line = line.strip()
                # 跳过空行和注释
                if not line or line.startswith("#"):
                    continue
                patterns.append(line)
        except Exception:
            pass
        return patterns

    @staticmethod
    def _is_ignored(rel_path: str, is_dir: bool, gitignore_patterns: List[str]) -> bool:
        """检查相对路径是否被忽略

        规则：
        1. 检查是否命中 always-ignored 目录名（精确匹配）
        2. 检查是否命中 always-ignored 目录模式（fnmatch 通配符匹配）
        3. 检查是否命中 always-ignored 扩展名
        4. gitignore 模式仅对目录生效（与 _scan_tree 内联判定一致；
           文件级 gitignore 规则不再过滤，见 _scan_tree 内注释）

        [PERF] 全量扫描热路径已改为 _scan_tree 内联判定 + IgnoreRules 预编译规则；
        本方法保留给增量扫描等低频调用点，内部复用同一套规则对象，
        判定结果与内联路径严格一致。
        """
        rel_norm = rel_path.replace("\\", "/")
        raw_parts = rel_norm.split("/")
        name = raw_parts[-1]
        parts_lower = [p.lower() for p in raw_parts]

        ignored_dirs, ignored_ext, ignored_dir_patterns = _get_always_ignore()

        # 1. 始终忽略的目录名（精确匹配）
        for part in parts_lower:
            if part in ignored_dirs:
                return True

        # 1b. 始终忽略的目录模式（通配符匹配，已预编译）
        for part in parts_lower:
            for rx in ignored_dir_patterns:
                if rx(part):
                    return True

        # 2. 始终忽略的扩展名
        if not is_dir:
            for ext in ignored_ext:
                if name.lower().endswith(ext):
                    return True

        # 3. .gitignore 模式（仅目录；预编译，语义：按序匹配，最后一条生效）
        return is_dir and IgnoreRules.compile(gitignore_patterns).matches(name, rel_norm, parts_lower, True)

    @staticmethod
    def invalidate_ignore_cache():
        """使「总是忽略」规则的预编译缓存失效

        仅在运行时动态改写 _IGNORED_DIRS / _IGNORED_EXT / _IGNORED_DIR_PATTERNS
        后才需要调用（例如插件注入自定义忽略项）。
        """
        global _always_ignore_cache
        _always_ignore_cache = None

    @staticmethod
    def _workspace_labels(roots):
        from ....dependencies import base_paths

        return base_paths.workspace_labels(roots)

    def resolve_mention_path(self, token: str) -> str:
        if self._additional_roots and not os.path.isabs(token):
            prefix, _, rest = token.replace(os.sep, "/").partition("/")
            for name, root in self._workspace_labels((self._root_dir, *self._additional_roots)):
                if os.path.normcase(name) == os.path.normcase(prefix):
                    return os.path.join(root, rest)
        return os.path.join(self._root_dir, token)

    @staticmethod
    def _scan_workspaces(roots, max_items):
        """多根目录各用自己的忽略规则，虚拟顶层仅用于浏览，选中仍返回真实路径。"""
        items = []
        for name, root in FileMentionCard._workspace_labels(roots):
            if len(items) >= max_items:
                return items, {}, set(), True
            items.append({"name": name, "path": root, "relative_path": name, "type": "dir"})
            rules = IgnoreRules.compile(FileMentionCard._parse_gitignore(Path(root)))
            children, _, _, truncated = _scan_tree(root, rules, max_items - len(items))
            for child in children:
                child["relative_path"] = name + "/" + child["relative_path"]
            items.extend(children)
            if truncated:
                return items, {}, set(), True
        return items, {}, set(), False

    def _scan_files(self):
        """启动后台线程扫描根目录（不阻塞 UI，无 2000 文件硬上限）

        扫描在后台线程执行（_scan_tree 纯 Python，不触碰 Qt），完成后通过
        _scanFinished 信号（跨线程队列连接）回主线程应用结果。

        对比旧实现（主线程同步扫描 + max_items=2000 硬上限）：
        - 旧实现 >2000 文件时静默丢弃，@ 精确搜索也搜不到；
        - 新实现扫描全部文件（上限仅作防呆），且 UI 全程不卡。
        """
        if not self._root_dir or not os.path.isdir(self._root_dir):
            self._scan_unavailable()
            return
        if self._scan_thread and self._scan_thread.is_alive():
            # 已有扫描进行中：其完成信号会应用结果；若届时缓存仍脏会重扫
            return

        self._scanning = True
        root_dir = self._root_dir
        extras = self._additional_roots
        gen = self._scan_generation
        max_items = MAX_SCAN_ITEMS
        project = self._session_project
        prefetch = self._pending_refresh and (
            not self._session_cache_at or time.monotonic() - self._session_cache_at >= self._SESSION_CACHE_TTL
        )

        def worker():
            try:
                patterns = [] if extras else FileMentionCard._parse_gitignore(Path(root_dir))
                rules = IgnoreRules.compile(patterns)
                if extras:
                    result = FileMentionCard._scan_workspaces((root_dir, *extras), max_items)
                else:
                    result = _scan_tree(root_dir, rules, max_items)
                result[0].sort(key=_file_sort_key)
                # 首次 @ 需初始化存储并读取历史标题。复用本次扫描线程，结果随同目录一起校验。
                sessions = None
                if prefetch:
                    try:
                        sessions = self._fetch_session_items(project)
                    except Exception as exc:
                        logger.debug(f"[FileMention] 会话预取失败: {exc}")
                        sessions = []
                payload = (gen, *result, patterns, rules, project, sessions, _DirectoryIndex(result[0]))
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[FileMention] 后台扫描异常: {e}")
                payload = (gen, None, None, None, False)
            try:
                self._scanFinished.emit(payload)
            except RuntimeError:
                pass  # 读取结束前宿主已关闭并销毁卡片。

        self._scan_thread = threading.Thread(target=worker, name="file-mention-scan", daemon=True)
        self._scan_thread.start()

    def _scan_unavailable(self):
        # 失败后保留重试条件，避免等待提示无限循环。
        if self._pending_refresh:
            self._pending_refresh = False
            self._show_scan_indicator(False)
            if not self._filtered_items:
                hint = "暂时无法读取目录"
                self._filtered_items = [
                    {"type": "empty_hint", "path": "empty://error", "name": hint, "relative_path": hint}
                ]
                self._update_breadcrumb()
                self._do_filter_and_render()

    def _on_scan_finished(self, result):
        """后台扫描完成（主线程）：应用缓存、注册监视器、按需刷新显示"""
        gen, items, snapshots, _watched, truncated, *metadata = result
        self._scan_thread = None
        self._scanning = False

        if gen != self._scan_generation:
            if self._cache_dirty and self._root_dir:
                QTimer.singleShot(0, self._scan_files)
            return
        if items is None:
            self._scan_unavailable()
            return

        self._show_scan_indicator(False)
        self._file_searches.clear()
        self._file_cache = items
        self._dir_snapshots = snapshots

        # ⚠️ 不再为每个子目录注册 QFileSystemWatcher。
        # macOS 上 addPath 实测 30ms/个（Qt 为每条路径建独立 FSEvents 流），
        # 本仓 1009 个非忽略目录 = 主线程冻结约 30 秒；MainThreadWatchdog
        # 抓到的 1022ms 只是其中一段（同一次阻塞只报一次，日志看不出全貌）。
        # 现在只监听根目录（_update_fs_watcher 已注册），深层新增/删除由
        # 缓存 TTL 重扫兜底（_CACHE_TTL_S，后台线程扫描本仓仅 32ms）。
        self._cache_at = time.monotonic()

        if metadata:
            self._gitignore_patterns, self._ignore_rules, project, sessions, self._directory_index = metadata
            if sessions is not None and project == self._session_project:
                self._session_items_cache = sessions
                self._session_cache_at = self._cache_at
        else:
            self._sort_file_cache()
        self._cache_dirty = False

        if truncated:
            logger.warning(
                f"[FileMention] 扫描目录 {self._root_dir!r} 达到文件上限 {MAX_SCAN_ITEMS}，"
                f"存在未索引文件，@ 搜索将漏掉部分文件。"
            )

        if self._pending_refresh:
            self._pending_refresh = False
            self._async_pending = False
            # 冷启动时粘贴的目录可能还不在旧清单中，用最新一次输入在新索引上解析。
            query = self._pending_query
            if query.endswith("/"):
                self._browse_rel = self._resolve_browse_rel(query[:-1])
                query = ""
            if not self._load_for_display(query):
                return
            self._filter_timer.stop()
            self._do_filter_and_render()
            # 强制容器重算布局（扫描完成后卡片高度可能变化）
            parent = self.parentWidget()
            if parent and hasattr(parent, "_schedule_expand"):
                QTimer.singleShot(0, self._deferred_container_expand)
            has_items = len(self._filtered_items) > 0
            self._visible = has_items
            self.setVisible(has_items)
            self.updateGeometry()

    def _render_incremental(self):
        """一屏以内直接展示，更多结果由同一组控件随视口滚动。"""
        self._windowed = len(self._filtered_items) > INITIAL_RENDER_COUNT
        self._window_query = (self._root_dir, self._browse_rel, self._current_query)
        self._bind_window(0, reset=True)

    def _bind_window(self, first: int, *, reset=False, preserve=False):
        """固定行高，两端用布局边距占位。滚动时移用滑出视口的行，不构建跨过的条目。"""
        total = len(self._filtered_items)
        size = min(total, INITIAL_RENDER_COUNT)
        if not reset and size != len(self._item_widgets):
            return
        buffer = (INITIAL_RENDER_COUNT - MAX_VISIBLE_ITEMS) // 2
        start = min(max(first - buffer, 0), total - size)
        if self._binding_window or (not reset and start == self._window_start):
            return
        self._binding_window = True
        try:
            rows = self._item_widgets
            if reset:
                if not preserve:
                    self._scroll_area.verticalScrollBar().setValue(0)
                # 隐藏的布局项不占空间，按栈顺序恢复，保留原来的信号和布局位置。
                while len(rows) > size:
                    row = rows.pop()
                    row.hide()
                    self._spare_rows.append(row)
                while len(rows) < size:
                    item = self._filtered_items[len(rows)]
                    if self._spare_rows:
                        row = self._spare_rows.pop()
                        row.reuse(item, self._current_query)
                    else:
                        row = self._new_item_widget(item)
                        self._scroll_layout.addWidget(row)
                    rows.append(row)
                    row.show()
            delta = start - self._window_start
            self._window_start = start
            self._rendered_count = size
            # 只移动新露出的行，其余行继续使用已排版的文字与图标。
            if not reset and 0 < abs(delta) < size:
                for _ in range(abs(delta)):
                    old, new = (0, size - 1) if delta > 0 else (size - 1, 0)
                    row = rows.pop(old)
                    rows.insert(new, row)
                    self._scroll_layout.insertWidget(new, row)
            for i, row in enumerate(rows, start):
                item = self._filtered_items[i]
                if row.item_data is not item or row._query != self._current_query:
                    row.reuse(item, self._current_query)
                row.set_selected(i == self._selected_index, animate=False)
            self._scroll_layout.setContentsMargins(0, start * ITEM_HEIGHT, 0, (total - start - size) * ITEM_HEIGHT)
            if reset:
                # 更换行和边距后再收缩内容区，防止沿用上一次布局的滚动范围。
                self._scroll_content.setFixedHeight(total * ITEM_HEIGHT)
                self.setFixedHeight(self._card_height(total))
            self._scroll_layout.activate()
        finally:
            self._binding_window = False

    def _new_item_widget(self, item):
        row = FileMentionItemWidget(item, self._current_query, self._scroll_content)
        row.clicked.connect(self._on_item_clicked)
        row.directoryRequested.connect(self._enter_dir)
        row.hovered.connect(self._on_item_hovered)
        return row

    def _on_scroll(self, value: int):
        """滚动时更新行窗口，避免鼠标下的行随内容移动触发重新选择。"""
        # 抑制窗口：滚动期间/刚结束 150ms 内忽略 hover 同步（见 __init__ 注释）
        self._hover_suppress_until = time.monotonic() + 0.15
        if self._filter_timer.isActive() or self._binding_window:
            return
        if self._windowed:
            # 换向和小步滚动优先用足两侧缓冲。按最大展开高度预留，含底部可能露出的半行。
            first, offset = divmod(value, ITEM_HEIGHT)
            end = min(first + MAX_VISIBLE_ITEMS + bool(offset), len(self._filtered_items))
            if first < self._window_start or end > self._window_start + self._rendered_count:
                self._bind_window(first)

    def _search_files(self, query: str):
        """直接调用 load_items 的调用方仍可同步获取完整结果。"""
        for _ in self._search_file_steps(query):
            pass
        return self._file_searches[query].ranked

    def _search_file_steps(self, query):
        """只保留已完成的查询。输入撤销时复用排序，改词时从最长可用前缀继续。"""
        files = self._file_cache
        searches = self._file_searches
        if searches:
            previous = next(iter(searches.values()))
            if previous.files is not files or previous.size != len(files):
                searches.clear()
            elif query in searches:
                searches.move_to_end(query)
                return

        candidates = files
        boolean = "|" in query or "&" in query
        for prior in sorted(searches, key=len, reverse=True):
            if not query.startswith(prior):
                continue
            if boolean:
                # 新增或分支会扩大集合。末组已有条件时追加与条件才可沿用。
                last = prior.rsplit("|", 1)[-1]
                if not (
                    ("|" in prior or "&" in prior)
                    and "|" not in query[len(prior) :]
                    and any(part.strip() for part in last.split("&"))
                ):
                    continue
            elif len(prior) < 3 <= len(query):
                # 第三个字符开始允许模糊匹配，前两键没命中的文件可能重新出现。
                continue
            candidates = searches[prior].raw
            break

        if boolean:
            ranked = raw = yield from self._boolean_matches(candidates, query)
        else:
            ranked, raw = yield from self._rank_files(candidates, query)
        # 只留最近四次，并限制总条目数。只引用原文件，不复制文件元数据。
        searches[query] = _FileMatches(files, len(files), ranked, raw)
        while len(searches) > 1 and sum(len(entry.raw) for entry in searches.values()) > MAX_SCAN_ITEMS:
            searches.popitem(last=False)

    @staticmethod
    def _batches(candidates):
        if len(candidates) <= _SEARCH_BATCH:
            yield candidates
        else:
            for start in range(0, len(candidates), _SEARCH_BATCH):
                yield candidates[start : start + _SEARCH_BATCH]

    @staticmethod
    def _boolean_matches(candidates, query):
        groups = [tuple(p.strip() for p in term.split("&") if p.strip()) for term in query.split("|")]
        groups = [parts for parts in groups if parts]
        matches = []
        for i, batch in enumerate(FileMentionCard._batches(candidates)):
            if i:
                yield True
            for item in batch:
                text = (item["name"] + " " + item["relative_path"]).lower()
                for parts in groups:
                    for part in parts:
                        if part not in text:
                            break
                    else:
                        matches.append(item)
                        break
        return matches

    def _rank_files(self, candidates, query):
        # 每个字符只消费到第一次出现的位置，等价于逐字 find。转义查询并禁止回溯。
        match = None
        if len(candidates) >= 256 and 3 <= len(query) <= 64:
            chars = map(re.escape, query)
            match = re.compile("".join(f"[^{c}]*+{c}" for c in chars)).match
        buckets = {score: [] for score in (100, 80, 60, 55, 40)}
        score_item = self._score_item
        raw = []
        for i, batch in enumerate(self._batches(candidates)):
            if i:
                yield True
            for item in batch:
                score = score_item(item, query, match)
                if score:
                    buckets[score].append(item)
                    raw.append(item)
        # 继续输入时原先分属不同分数的文件可能同分，必须从文件清单顺序重新评分。
        result = []
        for items in buckets.values():
            if len(items) == len(raw):
                return raw, raw
            result.extend(items)
        return result, raw

    def _collect_mention_items(self) -> List[Dict[str, str]]:
        """从 UIPluginRegistry 拉取所有插件提及条目（@ 卡片顶部智能体区）

        provider list_func 均为内存回调（无 I/O），同步拉取无阻塞。
        条目补全 path（mention:// 唯一键，供 widget 复用映射）与
        relative_path（= name，兼容既有过滤/评分逻辑）。
        """
        items: List[Dict[str, str]] = []
        try:
            from ....ui_plugin_registry import UIPluginRegistry

            providers = UIPluginRegistry.get_instance().get_mention_providers()
        except Exception:
            return items
        for provider in providers:
            try:
                entries = provider.list_func() or []
            except Exception as e:
                logger.debug(f"[FileMentionCard] provider {provider.provider_id} 拉取失败: {e}")
                continue
            for entry in entries:
                key = str(entry.get("key", ""))
                name = str(entry.get("name", ""))
                if not key or not name:
                    continue
                items.append(
                    {
                        "type": "mention",
                        "provider_id": provider.provider_id,
                        "source": provider.plugin_name,
                        "key": key,
                        "name": name,
                        "description": str(entry.get("description", "")),
                        "icon_path": str(entry.get("icon_path", "")),
                        "color": str(entry.get("color", "")),
                        # 兼容字段：widget 复用映射与过滤评分都吃这两个键
                        "path": f"mention://{provider.provider_id}/{key}",
                        "relative_path": name,
                    }
                )
        return items

    # ================= 面包屑 / 目录浏览（DSH 式层级导航） =================

    def _update_breadcrumb(self):
        """进入子目录和逐层返回时复用前面的路径段，原位更新点击目标与主题。"""
        root_name = "工作区" if self._additional_roots else os.path.basename(self._root_dir) or "工作区"
        sig = (root_name, self._browse_rel)
        if sig == self._breadcrumb_sig:
            return
        self._breadcrumb_sig = sig
        names = [root_name]
        if self._browse_rel:
            names.extend(self._browse_rel.split("/"))
        labels = self._crumb_labels
        while len(labels) > 2 * len(names) - 1:
            old = labels.pop()
            self._crumb_layout.removeWidget(old)
            old.hide()
            old.deleteLater()

        font = f"{get_font_family_css()} {font_size_css(12)}"
        path = ""
        for i, name in enumerate(names):
            if i:
                path = f"{path}/{name}" if path else name
                if len(labels) == 2 * i - 1:
                    sep = QLabel("›")
                    sep.setAttribute(Qt.WA_TransparentForMouseEvents, True)
                    self._crumb_layout.addWidget(sep)
                    labels.append(sep)
                set_style_sheet_if_changed(
                    labels[2 * i - 1], f"QLabel {{ color: {Colors.TEXT_SECONDARY}; {font}; background: transparent; }}"
                )
            if len(labels) == 2 * i:
                crumb = _CrumbLabel()
                crumb.clicked.connect(self._enter_dir)
                self._crumb_layout.addWidget(crumb)
                labels.append(crumb)
            label = labels[2 * i]
            assert isinstance(label, _CrumbLabel)
            label.target = path
            label.setAccessibleName(name)
            label.setText(name)
            color = Colors.TEXT_PRIMARY if i == len(names) - 1 else Colors.REALTIME_TEXT_SECONDARY
            set_style_sheet_if_changed(label, f"QLabel {{ color: {color}; {font}; background: transparent; }}")

    def _resolve_browse_rel(self, rel_no_slash: str) -> str:
        """把输入框回填的浏览层路径解析到缓存中的真实目录 relative_path

        Windows 习惯：大小写不敏感匹配；未命中返回根层（空串）。
        """
        rel_no_slash = (rel_no_slash or "").strip("/")
        if not rel_no_slash:
            return ""
        return self._directories().paths.get(rel_no_slash.lower(), "")

    def _enter_dir(self, rel_dir: str):
        """进入（或返回）某一级目录：仅浏览模式下生效，重新加载本级列表"""
        rel_dir = rel_dir.strip("/")
        if rel_dir == self._browse_rel:
            # 同层 → 仅刷新
            self.load_items(self._current_query)
            return
        self._browse_rel = rel_dir
        if self._pending_refresh or self._async_pending:
            self._pending_query = rel_dir + "/" if rel_dir else ""
        self._selected_index = 0
        self._last_selected_index = -1
        self.load_items("")  # 进入目录即离开搜索模式，展示本级列表
        # 通知输入框同步 @ 后文本（如 "src/sub/"），用户所见与浏览层一致；
        # 文本变化经 atTriggered 闭环回 show_card（尾缀 / → 同层幂等），无死循环
        self.browseChanged.emit(self._browse_rel + "/" if self._browse_rel else "")

    def enter_selected_dir(self) -> bool:
        """Tab 触发：当前选中项为目录 → 进入其下一层列表

        返回 True 表示已进入（按键被消费）；False 表示当前项不是
        可进入目录（按键走原有 select_current 语义）。
        """
        self._flush_pending_filter()
        idx = self._selected_index
        if not (0 <= idx < len(self._filtered_items)):
            return False
        item = self._filtered_items[idx]
        if item.get("type") == "dir":
            self._enter_dir(item["relative_path"])
            return True
        return False

    @property
    def root_dir(self) -> str:
        """当前扫描根目录（输入框校验 @ 路径存在性时作相对路径基准）"""
        return self._root_dir

    def go_up(self) -> bool:
        """Esc 触发：浏览态返回上一层目录

        仅浏览态（无过滤词）且有父层时消费按键；搜索态与根层返回 False，
        由输入框走「关闭卡片」语义。
        """
        if self._current_query or not self._browse_rel:
            return False
        parent = self._browse_rel.rsplit("/", 1)[0] if "/" in self._browse_rel else ""
        self._enter_dir(parent)
        return True

    def _ensure_rendered(self, idx: int) -> bool:
        """远距离跳转只定位目标窗口。"""
        if self._windowed and not self._window_start <= idx < self._window_start + self._rendered_count:
            # 与 ensureWidgetVisible 的落点一致。向上时目标在首行，向下时在末行。
            # 若仅把目标放在中间，随后的滚动回调会立刻再绑定一次。
            first = idx
            if idx >= self._window_start:
                height = min(MAX_VISIBLE_ITEMS * ITEM_HEIGHT, self._scroll_area.viewport().height())
                first = max(0, ((idx + 1) * ITEM_HEIGHT - height) // ITEM_HEIGHT)
            self._bind_window(first)
        return 0 <= idx - self._window_start < len(self._item_widgets)

    def _commit_selection(self, idx: int) -> bool:
        """跳转到 idx 并刷新高亮（不可选行拒绝）"""
        if not (0 <= idx < len(self._filtered_items)) or self._is_section_index(idx):
            return False
        if not self._ensure_rendered(idx):
            return False
        self._selected_index = idx
        self._update_selection()
        return True

    def select_page(self, delta: int) -> bool:
        """PageUp/PageDown：按可视行数跨页移动（越过分组标题）"""
        self._flush_pending_filter()
        if not self._filtered_items:
            return False
        viewport_h = self._scroll_area.viewport().height()
        step = max(1, viewport_h // ITEM_HEIGHT)
        n = len(self._filtered_items)
        idx = min(max(self._selected_index + delta * step, 0), n - 1)
        if self._is_section_index(idx):
            rng = range(idx, n) if delta > 0 else range(idx, -1, -1)
            for cand in rng:
                if not self._is_section_index(cand):
                    idx = cand
                    break
        self._commit_selection(idx)
        # 列表非空即消费按键：到边界后继续按不应落到输入框滚动
        return True

    def select_edge(self, first: bool) -> bool:
        """Home/End：跳到第一个/最后一个可选条目（跳过分组标题）"""
        self._flush_pending_filter()
        n = len(self._filtered_items)
        if not n:
            return False
        idx = 0 if first else n - 1
        if self._is_section_index(idx):
            rng = range(0, n) if first else range(n - 1, -1, -1)
            for cand in rng:
                if not self._is_section_index(cand):
                    idx = cand
                    break
        self._commit_selection(idx)
        return True

    def select_group(self, delta: int) -> bool:
        """Ctrl+↑/↓ 与 PageUp/PageDown：跳到上/下一个分组首项

        组首 = section_title 之后第一个可选项。当前已在该组组首时，
        Ctrl+↑ 继续回上一组（与 IDE「上一个方法」惯例一致）。
        跳转后滚动到该分类顶部（分组标题行）对齐视口顶部。
        """
        self._flush_pending_filter()
        starts = getattr(self, "_group_starts", [])
        n = len(self._filtered_items)
        for i, item in enumerate(self._filtered_items if not starts else ()):
            if item.get("type") == "section_title" and i + 1 < n and not self._is_section_index(i + 1):
                starts.append(i + 1)
        if not starts:
            return False
        cur = self._selected_index
        if delta > 0:
            target = next((s for s in starts if s > cur), None)
        else:
            target = next((s for s in reversed(starts) if s < cur), None)
        if target is None:
            return False
        # 先让滚动条定位并绑定目标行，再高亮。先选中会先滚到视口末行，
        # 再滚到组头，跨组时会连续重绑两次可见行。
        self._scroll_group_to_top(target)
        return self._commit_selection(target)

    def _scroll_group_to_top(self, target_idx: int):
        """分组跳转后让该分类顶部（分组标题行）对齐视口顶部"""
        top_idx = target_idx
        if target_idx > 0 and self._is_section_index(target_idx - 1):
            top_idx = target_idx - 1
        if not (0 <= top_idx < len(self._filtered_items)):
            return
        self._scroll_area.verticalScrollBar().setValue(top_idx * ITEM_HEIGHT)

    def _collect_session_items(self) -> List[Dict[str, str]]:
        """拉取历史会话列表（@ 卡片「会话」分类）

        走 ChatBackend.get_session_storage() 门面；引擎不可用/加载失败
        返回空列表，不影响文件区展示。

        全局搜索：忽略当前项目，跨项目拉取全部会话（条目描述带项目名便于区分）。

        量级口径：拉取池 _SESSION_SEARCH_LIMIT 条（搜索需覆盖历史全量，
        曾用 limit=30 导致「只能搜到最近 30 条」）；浏览模式展示量由
        load_items 切 _SESSION_BROWSE_LIMIT，与旧体验一致。

        [PERF] 带 TTL 缓存：load_items 随每次按键触发，SQLite get_all 是
        磁盘 I/O，逐键同步查库会造成输入卡顿；TTL 内复用内存缓存。
        TTL 过期且已有旧缓存（曾拉过且数据源未失效）：首键返回旧数据即时
        响应，后台线程预取新数据落地缓存，下次取用生效（消除按键路径
        UI 线程同步重 IO，#A2 诊断点位 9）。仅首次无缓存或 _cache_dirty
        （切根目录/项目，show_card 置零 cache_at）时同步拉取。
        """
        import time as _time

        project = self._session_project
        now = _time.monotonic()
        if self._cache_at and not self._session_cache_at:
            # ensure_cache 可能已预热文件，首次显示时会话仍未读取。文件先显示，标题随后补入。
            if not self._cache_dirty:
                self._load_initial_sessions(project)
            return []
        if self._cache_at and (self._async_pending or self._pending_refresh):
            # 文件过期重扫期间，后台线程已负责同步更新过期的标题，按键只读内存。
            return self._session_items_cache
        if not self._cache_dirty and self._session_cache_at and now - self._session_cache_at < self._SESSION_CACHE_TTL:
            return self._session_items_cache
        # 自然过期（cache_at > 0 且非 dirty）：旧数据仍可用，后台预取不阻塞按键。
        # 强制失效（show_card 置零 cache_at / dirty）走同步，保「切换项目立即重拉」语义。
        if self._session_cache_at > 0 and not self._cache_dirty:
            if not self._session_refreshing:
                self._start_session_refresh(project)
            return self._session_items_cache
        items = self._fetch_session_items(project)
        self._session_items_cache = items
        self._session_cache_at = now
        return items

    def _fetch_session_items(self, project: str) -> List[Dict[str, str]]:
        """同步拉取会话轻量列表并映射为 @ 卡条目（同步路径与后台预取共用）

        走 ChatBackend.get_session_storage() 门面；引擎不可用/加载失败
        返回空列表，不影响文件区展示。
        """
        items: List[Dict[str, str]] = []
        try:
            from ....dependencies import session_hooks

            storage = session_hooks.get_session_storage()
            sessions = None
            # [PERF] 优先走轻量列表（不含 messages 大 JSON 反序列化，
            # 引擎能力用 isinstance 探测对齐仓库约定）；
            # 失败返回 None（≠ 空库），此时回落全量 get_all。
            light = getattr(storage, "get_sessions_lightweight", None)
            if callable(light):
                try:
                    # 全局搜索：忽略当前项目，拉取全部项目的会话
                    sessions = light(limit=self._SESSION_SEARCH_LIMIT, project=None)
                except Exception as e:  # noqa: BLE001
                    logger.debug(f"[FileMentionCard] 轻量会话列表失败，回落全量: {e}")
                    sessions = None
            if sessions is None:
                # [R1] 回落钳幅：light 失败（repo 未初始化 / 瞬时 SQL 错）时同因
                # 下 get_all 也多半失败；此处防的是「实现了 get_all 却无 light
                # 委托」的引擎形态——2000 会话库上全量 SELECT * 逐条 zstd 解压
                # = GB 级瞬时峰值（单会话解压峰值实测 26.9MB）。钳到 200 条：
                # 覆盖「最近会话参与搜索」核心体验，最坏降为百条元数据级解压。
                _fallback_limit = min(self._SESSION_SEARCH_LIMIT, 200)
                logger.warning(
                    f"[FileMentionCard] 轻量会话列表不可用，回落全量接口（钳幅 {_fallback_limit} 条）"
                )
                sessions = storage.get_all(limit=_fallback_limit) or []
            # 全局搜索：不再按项目过滤（跨项目会话都可 @ 引用）
            if len(sessions) >= self._SESSION_SEARCH_LIMIT:
                logger.warning(
                    f"[FileMentionCard] 会话拉取达到上限 {self._SESSION_SEARCH_LIMIT}，更早的会话不参与搜索"
                )
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[FileMentionCard] 历史会话拉取失败: {e}")
            sessions = []
        for s in sessions:
            if not isinstance(s, dict):
                continue
            sid = str(s.get("session_id", ""))
            if not sid:
                continue
            title = str(s.get("title", "") or "").strip() or "未命名会话"
            updated = str(s.get("updated_at", "") or s.get("timestamp", "") or "").strip()
            project_name = str(s.get("project", "") or "").strip()
            desc = f"{project_name} · {updated}" if project_name and updated else (project_name or updated)
            items.append(
                {
                    "type": "session",
                    "session_id": sid,
                    "name": title,
                    "description": desc,
                    # 兼容字段：widget 复用映射与过滤评分都吃这两个键
                    "path": f"session://{sid}",
                    "relative_path": title,
                }
            )
        return items

    def _load_initial_sessions(self, project: str):
        key = self._scan_generation, project
        if key == self._initial_session_key:
            return
        self._initial_session_key = key

        def fetch():
            try:
                items = self._fetch_session_items(project)
            except Exception as exc:
                logger.debug(f"[FileMention] 历史标题预取失败: {exc}")
                items = []
            try:
                self._initialSessionsReady.emit(key, items)
            except RuntimeError:
                pass  # 窗口已关闭。

        threading.Thread(target=fetch, daemon=True, name="mention-session-load").start()

    def _on_initial_sessions_ready(self, key, items):
        if key != self._initial_session_key:
            return
        self._initial_session_key = None
        if key != (self._scan_generation, self._session_project) or self._cache_dirty or self._session_cache_at:
            return
        self._session_items_cache = items
        self._session_cache_at = time.monotonic()
        # 分片搜索在合并结果时才取会话，进行中无需重启。
        waiting = self._filtered_items and self._filtered_items[0].get("type") == "empty_hint"
        if (items or waiting) and self._visible and self._filter_steps is None:
            self.load_items(self._current_query)
            QTimer.singleShot(0, self._deferred_container_expand)

    def _start_session_refresh(self, project: str) -> None:
        """后台线程预取会话列表（TTL 过期首键即时响应的配套）

        线程只做成员变量引用替换（GIL 下原子，不触 UI）；落地前校验项目
        归属与 _cache_dirty 未变，避免过期线程结果覆盖新数据源。
        """
        import time as _time

        def _refresh():
            try:
                items = self._fetch_session_items(project)
            except Exception:  # noqa: BLE001 — 预取失败保旧缓存，下次自然过期重试
                self._session_refreshing = False
                return
            if self._cache_dirty or self._session_project != project:
                self._session_refreshing = False
                return
            self._session_items_cache = items
            self._session_cache_at = _time.monotonic()
            self._session_refreshing = False

        self._session_refreshing = True
        self._session_refresh_thread = threading.Thread(
            target=_refresh, daemon=True, name="mention-session-refresh"
        )
        self._session_refresh_thread.start()

    def set_completion_budget(self, budget):
        if self._completion_budget == budget:
            return
        self._completion_budget = budget
        inset = 7 if budget is not None else 0
        self.layout().setContentsMargins(inset, inset, inset, inset)
        self._breadcrumb_bar.setVisible(self._indicator.isHidden() and (budget is None or bool(self._browse_rel)))
        if self._filtered_items:
            self.setFixedHeight(self._card_height(len(self._filtered_items)))

    def _card_height(self, rows: int) -> int:
        """按可见行数计算卡片总高（含面包屑条）"""
        if rows <= 0:
            return 0
        if self._completion_budget is not None:
            extra = 14 + (BREADCRUMB_HEIGHT if self._browse_rel else 0)
            fit = max(1, (self._completion_budget - extra) // ITEM_HEIGHT)
            return min(self._completion_budget, min(rows, fit, 8) * ITEM_HEIGHT + extra)
        return min(rows, MAX_VISIBLE_ITEMS) * ITEM_HEIGHT + BREADCRUMB_HEIGHT

    def _load_for_display(self, query):
        """第一片在当前事件内执行。保留已有结果，首次展开才显示等待提示。"""
        normalized = query.strip().lower()
        if normalized and len(self._file_cache) > _SEARCH_BATCH:
            self._filter_steps = self._search_file_steps(normalized)
            if next(self._filter_steps, False):
                self._current_query = normalized
                if not self._visible or not self._filtered_items:
                    self._show_scan_indicator(True)
                    self.setFixedHeight(self._card_height(1))
                    self._visible = True
                    self.show()
                self._filter_timer.start()
                return False
        self.load_items(query)
        return True

    def load_items(self, query: str = ""):
        """根据 query 即时筛选并防抖渲染（多关键字 + fuzzy）

        两种模式：
        - 浏览模式（query 为空）：只列出当前浏览层（_browse_rel）的直接子项，
          目录右侧带「进入目录 Tab」提示；根层顶部依次为「智能体 / 会话 / 文件」
          三个分组标题，子层只有「文件」分组。
        - 搜索模式（query 非空）：仍对全量文件缓存递归全局搜索（不局限于当前
          浏览层），同时匹配智能体与会话标题，按「智能体 / 会话 / 文件」分组。
        """
        self._filter_steps = None
        self._show_scan_indicator(False)
        query = query.strip().lower()
        self._current_query = query

        # 插件提及条目（智能体）：无 query 全量展示，有 query 按 name/description 匹配
        mention_items = self._collect_mention_items()
        if query:
            mention_items = [
                m for m in mention_items if query in m["name"].lower() or query in m.get("description", "").lower()
            ]

        # 历史会话条目：搜索按标题在近期全量池内匹配；浏览模式只展示最近 N 条
        session_items = self._collect_session_items()
        if query:
            session_items = [s for s in session_items if query in s["name"].lower()]
        else:
            session_items = session_items[: self._SESSION_BROWSE_LIMIT]

        if query:
            file_items = self._search_files(query)
        else:
            # ---- 浏览模式：只列当前浏览层的直接子项（不铺开递归）----
            file_items = self._directories().children.get(self._browse_rel, ())

        # ---- 组装分组（标题行 + 各组条目，空组不显示标题）----
        sections: List[tuple] = []
        if not query and self._browse_rel:
            # 子目录浏览层：只有文件分组
            sections = [("文件", file_items)]
        else:
            sections = [("助手", mention_items), ("文件", file_items), ("会话", session_items)]
        combined: List[Dict[str, str]] = []
        self._group_starts = []
        if self._completion_budget is not None:
            self._breadcrumb_bar.setVisible(bool(self._browse_rel))
        for title, entries in sections:
            if not entries:
                continue
            if self._completion_budget is not None:
                # 首页省去标题行，但保留按组跳转的键盘语义。
                self._group_starts.append(len(combined))
                combined.extend(entries)
                continue
            self._group_starts.append(len(combined) + 1)
            combined.append(
                {
                    "type": "section_title",
                    "name": title,
                    "count_text": str(len(entries)),
                    "path": f"section://{title}",
                    "relative_path": title,
                }
            )
            combined.extend(entries)
        # 空态提示行：浏览空目录/搜索无结果时不再隐藏整张卡片——
        # 否则用户困在空目录里连面包屑返回都点不到（无法退出）
        if not combined:
            hint = "此目录为空" if not query else "无匹配结果"
            waiting = self._initial_session_key == (self._scan_generation, self._session_project)
            if waiting and (query or not self._browse_rel):
                hint = "正在查找会话…"
            combined.append(
                {
                    "type": "empty_hint",
                    "name": hint,
                    "path": "empty://hint",
                    "relative_path": hint,
                }
            )
        self._filtered_items = combined

        # 面包屑随浏览层刷新
        self._update_breadcrumb()

        # 防抖调度渲染
        self._filter_timer.stop()
        self._filter_timer.start()

    def _flush_pending_filter(self):
        # 同一轮事件里的 Enter / 方向键必须作用于最新结果。
        if self._filter_timer.isActive():
            self._filter_timer.stop()
            self._do_filter_and_render(flush=True)

    def _do_filter_and_render(self, *, flush=False):
        """每个事件只处理一片。按键确认时只补完当前查询剩余的部分。"""
        if self._filter_steps is not None:
            while next(self._filter_steps, False):
                if not flush:
                    self._filter_timer.start()
                    return
            self.load_items(self._current_query)
            self._filter_timer.stop()
            QTimer.singleShot(0, self._deferred_container_expand)
        # 标题补入或目录刷新时，短列表和滚动窗口都应保留选择。
        # 逐行核对当前路径，避免排序变化后 Enter 指向另一个文件。
        if (
            self._window_query == (self._root_dir, self._browse_rel, self._current_query)
            and 0 <= self._selected_index < len(self._filtered_items)
            and self._filtered_items[self._selected_index].get("path") == self._selected_path
            and self._window_start + len(self._item_widgets) <= len(self._filtered_items)
            and all(
                row.item_data["path"] == self._filtered_items[i]["path"]
                for i, row in enumerate(self._item_widgets, self._window_start)
            )
        ):
            self._windowed = len(self._filtered_items) > INITIAL_RENDER_COUNT
            first = self._scroll_area.verticalScrollBar().value() // ITEM_HEIGHT
            self._bind_window(first, reset=True, preserve=True)
            return
        # 分组标题不可选。绑定行之前就给出首个目标，让连续输入时底色和键帽保持稳定。
        # 方向键和鼠标移动仍由 _update_selection 做过渡。
        self._selected_index = self._group_starts[0] if self._group_starts else 0
        self._render_incremental()
        self._update_selection(scroll_into_view=False)

    def _deferred_select_first(self):
        """延迟一帧选中第一个可选项（新 widget 创建后 style 可能延迟生效）"""
        try:
            if self._item_widgets and self._group_starts:
                self._commit_selection(self._group_starts[0])
        except RuntimeError:
            pass

    def _deferred_container_expand(self):
        """延迟一帧触父容器 _schedule_expand（等 LayoutRequest 传播完）"""
        try:
            parent = self.parentWidget()
            if parent and hasattr(parent, "_schedule_expand"):
                parent._schedule_expand()
        except RuntimeError:
            pass

    def _on_item_clicked(self):
        """item 被鼠标点击"""
        sender = self.sender()
        if not self._filter_timer.isActive() and sender in self._item_widgets:
            idx = self._window_start + self._item_widgets.index(sender)
            if self._is_section_index(idx):
                return  # 分组标题/空态提示行不可交互
            self._selected_index = idx
            self._update_selection()
            self.select_current()

    def _on_item_hovered(self, widget):
        """鼠标悬停到 item → 同步选中索引

        实现 hover 即选中：鼠标悬停到哪个 item，键盘导航的起始位置就跟随到哪。
        """
        # 滚动引发的程序性 hover（内容掠过静止鼠标）不同步选中：
        # 否则高亮逐行跳动 + ensureWidgetVisible 拉扯滚动位置形成循环
        if self._binding_window or self._filter_timer.isActive() or time.monotonic() < self._hover_suppress_until:
            return
        try:
            idx = self._window_start + self._item_widgets.index(widget)
        except ValueError:
            return
        # 索引相同则跳过，避免不必要的重绘
        if idx == self._selected_index:
            return
        self._selected_index = idx
        self._update_selection(scroll_into_view=False)

    def _update_selection(self, scroll_into_view: bool = True):
        """更新选中高亮

        scroll_into_view=False 用于 hover 同步：鼠标悬停不应拖动视口，
        只有键盘导航/初始化才需要 ensureWidgetVisible。
        """
        old_idx = self._last_selected_index - self._window_start
        new_idx = self._selected_index - self._window_start

        if old_idx != new_idx:
            if 0 <= old_idx < len(self._item_widgets):
                self._item_widgets[old_idx].set_selected(False)
            if 0 <= new_idx < len(self._item_widgets):
                self._item_widgets[new_idx].set_selected(True)

        self._last_selected_index = self._selected_index
        if 0 <= self._selected_index < len(self._filtered_items):
            self._selected_path = self._filtered_items[self._selected_index].get("path")

        # 滚动到可见（键盘导航/初始化；hover 同步不拖动视口）
        if scroll_into_view and 0 <= new_idx < len(self._item_widgets):
            self._scroll_area.ensureWidgetVisible(self._item_widgets[new_idx], 0, 0)

    def _is_section_index(self, idx: int) -> bool:
        """该索引是否为不可选中行（分组标题/空态提示）"""
        return (
            0 <= idx < len(self._filtered_items)
            and self._filtered_items[idx].get("type") in ("section_title", "empty_hint")
        )

    def select_next(self) -> bool:
        """选择下一项，跳过标题和空态。"""
        self._flush_pending_filter()
        for idx in range(self._selected_index + 1, len(self._filtered_items)):
            if not self._is_section_index(idx):
                return self._commit_selection(idx)
        return False

    def select_prev(self) -> bool:
        self._flush_pending_filter()
        for idx in range(self._selected_index - 1, -1, -1):
            if not self._is_section_index(idx):
                return self._commit_selection(idx)
        return False

    def select_current(self):
        """确认选中当前项（文件 → fileSelected；插件提及 → mentionSelected；
        历史会话 → sessionSelected）"""
        self._flush_pending_filter()
        idx = self._selected_index
        if 0 <= idx < len(self._filtered_items):
            item = self._filtered_items[idx]
            if item.get("type") in ("mention",):
                self.mentionSelected.emit(item)
            elif item.get("type") == "session":
                self.sessionSelected.emit(item)
            elif item.get("type") in ("section_title", "empty_hint"):
                return  # 分组标题/空态提示行不可确认
            else:
                self.fileSelected.emit(item["path"])
            self.dismiss()

    def show_card(self, root_dir: str = "", query: str = "", project: str = "", additional_roots=()):
        """加载并显示卡片（始终不阻塞 UI）

        无参调用（被 CardManager 调用）：仅使卡片可见，不做任何 I/O。
        带参调用则加载指定目录和查询。

        关键设计：
        - 缓存就绪 → 即时 O(n) 过滤 + O(k) widget 创建
        - 缓存未就绪 → 立即显示卡片（设占位高度），QTimer 延迟扫描，
          扫描完成后自动刷新显示。
        - 绝不阻塞 UI 线程。

        ⚠️ 修复：CardManager 无参调用 (root_dir="") 时，仅使卡片可见，
        不加载/过滤内容，防止脏 _current_query 泄露导致容器展开到错误高度。
        真正的加载由 main_widget 通过 show_card(workdir, query) 执行。

        ⚠️ 修复2：异步扫描路径在 delay 前设至少 ITEM_HEIGHT 占位高度，
        防止容器 _do_expand 读到 natural_h ≈ 0 导致卡片首次展开非常矮。
        """
        Colors.refresh()
        if not root_dir:
            # CardManager 纯可视性调用 → 仅显示，不刷新内容
            # 不做任何 I/O 或过滤，防止陈旧 _current_query 污染容器展开高度
            if not self._root_dir:
                # 尚无根目录 → 仅显示空白卡片
                self._visible = True
                self.setVisible(True)
                self.updateGeometry()
                return
            # 已有根目录 → 仅显示，保留当前内容状态
            self._visible = True
            self.setVisible(True)
            self.updateGeometry()
            return
        if root_dir:
            # 走 set_root_dir：归一化路径 + 根变化时递增扫描代次（使在途后台扫描作废）
            # + 重置文件系统监视器。此前直接赋值漏掉了这三者。
            self.set_root_dir(root_dir, additional_roots)
            # 项目切换 → 会话缓存立即失效（TTL 内也重拉，避免串项目）
            if project != self._session_project:
                self._session_project = project
                self._session_cache_at = 0.0
        # 尾缀 "/" 的 query = 目录浏览层路径（输入框联动写入，如 "src/sub/"）：
        # 解析到缓存真实目录（大小写不敏感，Windows 习惯），未命中回落根层。
        # 此后 query 置空 → 浏览模式该层。
        requested = query
        if query.endswith("/"):
            self._browse_rel = self._resolve_browse_rel(query[:-1])
            query = ""
        elif not query:
            # 新一轮 @ 触发（无 query）重置目录浏览层到根；带 query 的刷新保留浏览层
            self._browse_rel = ""

        self._current_query = query  # root_dir 有值时始终更新 query

        # 缓存过期 → 后台重扫（不阻塞 UI）。替代已移除的全目录 watcher：
        # 深层目录的新增/删除不再有即时事件，靠 TTL 兜底。
        if (
            not self._cache_dirty
            and self._cache_at
            and (time.monotonic() - self._cache_at) > self._CACHE_TTL_S
        ):
            self._cache_dirty = True
        if self._cache_dirty:
            self._filter_steps = None
            self._filter_timer.stop()
            # 🚀 立即显示卡片（占位高度），异步扫描
            # 设占位高度确保容器 _do_expand 不会读到 natural_h ≈ 0。
            # 已有可见内容（TTL 重扫的常态）时保持当前高度，否则每次重扫
            # 都会把卡片瞬间压成一行再弹回。
            # 新建目录不在旧索引里时，扫描结束前不能把根目录当作用户的目标。
            unknown_folder = requested.endswith("/") and bool(requested.strip("/")) and not self._browse_rel
            if not self._cache_at or unknown_folder:
                self._filtered_items = []
                self._group_starts = []
                self._show_scan_indicator(True)
            if not self._visible or not self._cache_at:
                self.setFixedHeight(self._card_height(1))
            self._visible = True
            self.setVisible(True)
            self.updateGeometry()
            self._pending_query = requested
            # 首次调度前连续输入只改查询，不能掉进同步读库路径。
            if self._scanning:
                self._pending_refresh = True
            elif not self._async_pending:
                self._async_pending = True
                QTimer.singleShot(0, self._async_scan_and_refresh)
            if self._cache_at and not unknown_folder:
                # 使用已有索引更新回车目标。扫描完成后再用最新清单复核同一次输入。
                self._load_for_display(query)
            return

        # 缓存就绪，按清单大小决定同步完成还是分片继续。
        if not self._load_for_display(self._current_query):
            return
        has_items = len(self._filtered_items) > 0
        # 🎯 立即设置高度，不等防抖定时器
        # 第一次打开时无旧 widget 残留，不立即 setFixedHeight 则高度为 0
        if has_items:
            self.setFixedHeight(self._card_height(len(self._filtered_items)))
        else:
            self.setFixedHeight(0)
        self._visible = has_items
        self.setVisible(has_items)
        self.updateGeometry()
        # 安全网：延迟一帧触发容器 _schedule_expand，防止极端时序下
        # setFixedHeight 的 Resize 事件被容器动画钳制而未触发重新展开
        if has_items:
            QTimer.singleShot(0, self._deferred_container_expand)

    def _async_scan_and_refresh(self):
        """触发后台扫描，扫描完成信号 _on_scan_finished 会刷新显示

        旧实现在此同步执行 _scan_files（主线程阻塞 50-200ms，大项目更久），
        新实现只设置 _pending_refresh 标志并启动后台扫描，UI 全程不卡；
        渲染/容器展开逻辑统一收敛到 _on_scan_finished。
        """
        self._async_pending = False
        if not self._visible:
            return
        self._pending_refresh = True
        self._scan_files()

    def dismiss(self):
        """关闭卡片"""
        self._filter_steps = None
        self._filter_timer.stop()
        self._pending_refresh = False
        self._visible = False
        self.setVisible(False)
        self._show_scan_indicator(False)
        self._window_query = None
        self._current_query = ""  # 重置陈旧 query，防止下次 @ 触发时泄漏
        self._browse_rel = ""  # 重置目录浏览层
        self.dismissed.emit()

    @property
    def is_card_visible(self) -> bool:
        return self._visible

    @property
    def filtered_count(self) -> int:
        return len(self._filtered_items)
