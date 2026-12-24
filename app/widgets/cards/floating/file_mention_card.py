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
from typing import TYPE_CHECKING, Dict, List, Optional, Set, Tuple

from loguru import logger
from PyQt5.QtCore import QFileSystemWatcher, QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QMouseEvent, QPixmap
from PyQt5.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

if TYPE_CHECKING:
    pass

from qfluentwidgets import ScrollArea
from app.utils.design_tokens import CardStyles, Colors, font_size_css, get_unified_scrollbar_style
from app.utils.scroll_tuning import install_fast_wheel
from app.utils.utils import get_font_family_css
from app.widgets.elided_label import _ElidedLabel

ITEM_HEIGHT = 36
MAX_VISIBLE_ITEMS = 14

# 面包屑路径条高度（顶部「工作区 > a > b」导航，可点击跳上级目录）
BREADCRUMB_HEIGHT = 32

# 初始渲染量：卡片一屏只可见 MAX_VISIBLE_ITEMS 行，首次弹出时渲染「可见行 × 3」
# 即可填满视口并留出一屏滚动缓冲。
# [PERF] 旧实现初始就渲染 RENDER_CHUNK(200) 个 QWidget，其中 192 个用户根本看不到，
#        却要付出 ~33ms 的构造成本（每个 widget 含 2 个 QLabel + 3 次 setStyleSheet）。
#        降到 24 后构造成本 ≈ 3.5ms，剩余项由滚动/键盘导航时 _extend_render 按需追加。
INITIAL_RENDER_COUNT = 24

# 滚动/键盘向下时每批追加的 widget 数（懒加载）。
# [PERF] 旧值 200 会在一次滚动事件里同步创建 200 个 widget（≈33ms 掉帧尖峰）。
# 60→20：单批创建（含 5 次 QSS 解析/widget ≈ 3~8ms）控制在一帧预算（16ms）内，
# 避免滚动初期第一批追加时出现可感知的短闪烁；触发阈值是滚动到底前 3 行，
# 多触发几次无感。
RENDER_CHUNK = 20

# 渲染软上限：最多创建的 widget 数。超过后不再追加，避免海量 QWidget 内存爆炸。
# 相比旧实现（硬截断 300 且永不追加），此值只限制「浏览到列表末端」的极端场景；
# 精确搜索不受影响——输入 query 后匹配集通常远小于此值。
MAX_RENDERED_ITEMS = 5000

# 文件缓存硬上限：递归扫描累计到该数量即停止（防呆，避免根目录指到 C:\ 等爆炸）。
# 扫描已改为后台线程执行（不阻塞 UI），故上限从 2000 大幅放宽到 100000；
# 命中上限时 _on_scan_finished 会记日志告警。
MAX_SCAN_ITEMS = 100000

# 增量扫描（主线程、目录变更事件触发）的软上限：保留旧 2000 量级，
# 避免新建超大目录时主线程递归扫描导致 tab 切换尖峰；全量由后台扫描兜底。
MAX_INCREMENTAL_SCAN_ITEMS = 2000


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


# ── 条目背景样式表缓存 ──────────────────────────────────────────
# key = (状态, 选中底色, 悬停底色)。颜色本身来自主题感知的 Colors 大写属性，
# 因此主题切换会让 key 自然变化 → 生成新样式，无需显式失效缓存。
_FILE_ITEM_BG_CSS_CACHE: Dict[tuple, str] = {}
_FILE_ITEM_BG_CSS_CACHE_MAX = 16  # 状态×主题组合极少，封顶防异常环境膨胀


def _file_item_bg_css(state: int, selected_bg: str, hover_bg: str) -> str:
    """按 (状态, 主题色) 缓存条目背景样式表字符串。

    [PERF] `load_items` 批量渲染时每个条目都要走一次 setStyleSheet。
    字符串拼接本身不贵，但要构造 3 个 f-string 片段并让 Qt 逐次解析同样的
    CSS 文本；缓存后同一状态的条目共用同一个 str 对象。
    """
    key = (state, selected_bg, hover_bg)
    css = _FILE_ITEM_BG_CSS_CACHE.get(key)
    if css is not None:
        return css
    bg = selected_bg if state == 1 else hover_bg if state == 2 else "transparent"
    css = (
        "FileMentionItemWidget {"
        f" background-color: {bg};"
        " border: none;"
        " border-radius: 4px;"
        " }"
    )
    if len(_FILE_ITEM_BG_CSS_CACHE) >= _FILE_ITEM_BG_CSS_CACHE_MAX:
        _FILE_ITEM_BG_CSS_CACHE.clear()
    _FILE_ITEM_BG_CSS_CACHE[key] = css
    return css


# 头像 pixmap 缓存：{icon_path: QPixmap}（mention 条目头像，尺寸固定 20×20）
_MENTION_ICON_CACHE: Dict[str, QPixmap] = {}
_MENTION_ICON_CACHE_MAX = 32  # 头像数量有限，封顶防异常环境膨胀（对齐 _FILE_ITEM_BG_CSS_CACHE 先例）
_MENTION_ICON_SIZE = 20


def _mention_icon_pixmap(icon_path: str) -> Optional[QPixmap]:
    """读 mention 条目头像为圆形 pixmap；失败返回 None（回退 emoji）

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


class _CrumbLabel(QLabel):
    """面包屑可点击路径段（点击跳转到该层级目录）"""

    clicked = pyqtSignal()

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        else:
            super().mousePressEvent(event)


class FileMentionItemWidget(QWidget):
    """文件列表单项"""

    clicked = pyqtSignal()
    hovered = pyqtSignal(object)  # 鼠标悬停时发射自身引用

    # 扩展名 → emoji 映射（复用 memory_card 的风格，比 IconWidget 轻量无数倍）
    _EMOJI_MAP = {
        # 代码
        ".py": "🐍",
        ".pyw": "🐍",
        ".pyx": "🐍",
        ".js": "🟨",
        ".jsx": "⚛️",
        ".mjs": "🟨",
        ".cjs": "🟨",
        ".ts": "🔷",
        ".tsx": "⚛️",
        ".html": "🌐",
        ".htm": "🌐",
        ".css": "🎨",
        ".scss": "🎨",
        ".less": "🎨",
        ".java": "☕",
        ".go": "🐹",
        ".rs": "🦀",
        ".rb": "💎",
        ".php": "🐘",
        ".swift": "🍎",
        ".kt": "🤖",
        ".c": "🔶",
        ".cpp": "🔶",
        ".h": "🔶",
        ".hpp": "🔶",
        ".cs": "🔷",
        ".sql": "🗃️",
        ".sh": "💻",
        ".bash": "💻",
        ".zsh": "💻",
        ".ps1": "💻",
        ".cmd": "💻",
        # 文档
        ".md": "📝",
        ".rst": "📝",
        ".txt": "📄",
        ".log": "📄",
        ".json": "🔧",
        ".xml": "🔧",
        ".yaml": "🔧",
        ".yml": "🔧",
        ".toml": "🔧",
        ".ini": "🔧",
        ".cfg": "🔧",
        ".conf": "🔧",
        ".csv": "📊",
        ".tsv": "📊",
        ".pdf": "📕",
        # 图片
        ".png": "🖼️",
        ".jpg": "🖼️",
        ".jpeg": "🖼️",
        ".gif": "🖼️",
        ".bmp": "🖼️",
        ".svg": "🖼️",
        ".webp": "🖼️",
        ".ico": "🖼️",
        # 视频
        ".mp4": "🎬",
        ".avi": "🎬",
        ".mov": "🎬",
        ".mkv": "🎬",
        ".webm": "🎬",
        ".flv": "🎬",
        ".m4v": "🎬",
        # 音频
        ".mp3": "🎵",
        ".wav": "🎵",
        ".flac": "🎵",
        ".aac": "🎵",
        ".ogg": "🎵",
        ".wma": "🎵",
        ".m4a": "🎵",
        # 压缩包
        ".zip": "📦",
        ".rar": "📦",
        ".7z": "📦",
        ".tar": "📦",
        ".gz": "📦",
        ".bz2": "📦",
        ".xz": "📦",
        ".zst": "📦",
    }

    def __init__(self, file_data: Dict[str, str], query: str, parent=None):
        super().__init__(parent)
        self._data = file_data
        self._query = query
        self._hovered = False
        self._selected = False
        # 背景样式的「上次状态」指纹，用于跳过无变化的重复 setStyleSheet
        self._bg_state = None
        self.setFixedHeight(ITEM_HEIGHT)
        self.setCursor(Qt.PointingHandCursor)
        self._setup_ui()

    @staticmethod
    def _get_file_emoji(filepath: str, item_type: str = "") -> str:
        """根据文件路径返回对应的 emoji 图标

        优先使用 item_type 判断目录（来自缓存的 type 字段，避免 os.path.isdir I/O）
        """
        if item_type == "dir":
            return "📁"
        ext = os.path.splitext(filepath)[1].lower()
        return FileMentionItemWidget._EMOJI_MAP.get(ext, "📄")

    def _setup_ui(self):
        self.setAttribute(Qt.WA_StyledBackground, True)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 0, 12, 0)
        layout.setSpacing(6)

        emoji = self._get_file_emoji(self._data["path"], self._data.get("type", ""))
        self._icon_label = QLabel(emoji)
        self._icon_label.setFixedWidth(20)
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
        self._path_label.setStyleSheet(f"""
            QLabel {{
                color: {Colors.TEXT_PRIMARY};
                {get_font_family_css()} {font_size_css(13)};
                background: transparent;
            }}
        """)
        layout.addWidget(self._path_label, 1)

        # mention 条目专属：右侧描述小字（文件项恒隐藏）
        self._desc_label = QLabel("")
        self._desc_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._desc_label.setStyleSheet(f"""
            QLabel {{
                color: {Colors.TEXT_SECONDARY};
                {get_font_family_css()} {font_size_css(12)};
                background: transparent;
            }}
        """)
        self._desc_label.hide()
        layout.addWidget(self._desc_label, 0, Qt.AlignRight)

        # 目录项专属：右侧「进入目录 Tab ›」提示（进入下级目录时显示）
        self._hint_label = QLabel("")
        self._hint_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._hint_label.setStyleSheet(f"""
            QLabel {{
                color: {Colors.REALTIME_TEXT_SECONDARY};
                {get_font_family_css()} {font_size_css(11)};
                background: transparent;
            }}
        """)
        self._hint_label.hide()
        layout.addWidget(self._hint_label, 0, Qt.AlignRight)

        self._apply_bg()
        self._update_display()

    @staticmethod
    def _is_special_type(item_type: str) -> bool:
        """非文件类条目（插件提及 / 历史会话 / 分组标题 / 空态提示）"""
        return item_type in ("mention", "session", "section_title", "empty_hint")

    def _apply_path_style(self, section: bool):
        """路径/标题标签样式：普通条目主色 13px；分组标题次色 12px"""
        color = Colors.TEXT_SECONDARY if section else Colors.TEXT_PRIMARY
        size = 12 if section else 13
        self._path_label.setStyleSheet(f"""
            QLabel {{
                color: {color};
                {get_font_family_css()} {font_size_css(size)};
                background: transparent;
            }}
        """)

    def _apply_mention_icon(self) -> None:
        """mention 条目图标：有头像用 pixmap，否则 🤖 emoji"""
        pm = _mention_icon_pixmap(self._data.get("icon_path", ""))
        if pm is not None:
            self._icon_label.setPixmap(pm)
            self._icon_label.setText("")
        else:
            self._icon_label.setPixmap(QPixmap())
            self._icon_label.setText("🤖")

    def _apply_bg(self):
        """只更新背景色——比完整的 _apply_style（4×setStyleSheet）轻量得多

        setStyleSheet 只设置自身背景，不触碰子 QLabel 样式。
        调用 unpolish/polish 强制 Qt 立即重新计算样式，防止新/复用 widget
        的 setStyleSheet 延迟到下一帧才生效导致选中高亮不可见。

        [PERF] 原实现每次调用都无条件执行「拼字符串 + setStyleSheet +
        unpolish + polish」四步。`load_items` 批量渲染 N 个条目就是 N×4，
        而其中绝大多数条目状态完全相同（未选中、未悬停）。
        改为：
        - 用 (状态, 当前主题色) 做指纹，无变化直接返回；
        - 变化时才生成样式，且样式字符串按 (状态, 颜色) 缓存（主题切换时
          颜色变化会让缓存键自然失效，无需手动清理）。
        """
        selected_bg = Colors.REALTIME_TAG_BG
        hover_bg = Colors.HOVER_BG
        state = (1 if self._selected else 2 if self._hovered else 0, selected_bg, hover_bg)
        if state == self._bg_state:
            return
        self._bg_state = state
        self.setStyleSheet(_file_item_bg_css(state[0], selected_bg, hover_bg))
        self.style().unpolish(self)
        self.style().polish(self)

    def refresh_theme(self):
        """响应主题切换：重烘焙文字色与搜索高亮色

        _path_label/_desc_label 的 QSS 在 _setup_ui 构造时烘焙 TEXT_PRIMARY/
        TEXT_SECONDARY（主题源色），主题切换后停留旧色；高亮色 SEARCH_HIGHLIGHT
        亦为主题源。背景走 _apply_bg 的指纹机制（指纹含颜色值）自动换新样式，
        无需在此重设。
        """
        self._path_label.setStyleSheet(f"""
            QLabel {{
                color: {Colors.TEXT_PRIMARY};
                {get_font_family_css()} {font_size_css(13)};
                background: transparent;
            }}
        """)
        self._desc_label.setStyleSheet(f"""
            QLabel {{
                color: {Colors.TEXT_SECONDARY};
                {get_font_family_css()} {font_size_css(12)};
                background: transparent;
            }}
        """)
        # 重跑显示更新：有 query 时按当前主题色重设搜索高亮
        self._update_display()
        self._apply_bg()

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

    def _update_display(self):
        """更新路径显示（_ElidedLabel 自动处理省略，含多关键字高亮）"""
        rel = self._data.get("relative_path", "")
        item_type = self._data.get("type", "")

        # 分组标题行（智能体 / 会话 / 文件）：次色小字，无图标无交互
        if item_type in ("section_title", "empty_hint"):
            self._icon_label.setText("")
            self._icon_label.setPixmap(QPixmap())
            self._apply_path_style(section=True)
            self._path_label.setText(self._data.get("name", ""))
            self._desc_label.setVisible(False)
            self._hint_label.setVisible(False)
            return

        # 历史会话条目：💬 + 会话标题（带搜索高亮），右侧显示更新时间
        if item_type == "session":
            self._icon_label.setPixmap(QPixmap())
            self._icon_label.setText("💬")
            self._apply_path_style(section=False)
            name = self._data.get("name", rel)
            self._path_label.setText(name)
            if self._query:
                hls = self._all_highlight_queries(name, self._query)
                if hls:
                    self._path_label.setHighlights(hls, Colors.SEARCH_HIGHLIGHT)
            desc = self._data.get("description", "").strip()
            self._desc_label.setText(desc)
            self._desc_label.setVisible(bool(desc))
            self._hint_label.setVisible(False)
            return

        self._apply_path_style(section=False)
        self._desc_label.setVisible(False)

        # 目录进入提示：仅浏览模式（enterable 由 load_items 对当前层目录标记）
        if item_type == "dir" and self._data.get("enterable"):
            self._hint_label.setText("进入目录 Tab ›")
            self._hint_label.setVisible(True)
        else:
            self._hint_label.setVisible(False)

        # 浏览模式下列表只显示本级名称（display_name），搜索模式显示完整相对路径
        display = self._data.get("display_name") or rel
        self._path_label.setText(display)
        if self._data.get("type") == "mention":
            # mention 条目：名称 + 右侧「描述 · 来源插件」，无路径高亮
            self._path_label.setText(self._data.get("name", rel))
            desc = self._data.get("description", "").strip()
            source = self._data.get("source", "").strip()
            # QLabel 富文本：描述继承主题灰，来源更淡并加「·」分隔
            if desc and source:
                rich = f"{desc}&nbsp;&nbsp;<span style='color:{Colors.REALTIME_TEXT_SECONDARY}'>· {source}</span>"
            elif source:
                rich = f"<span style='color:{Colors.REALTIME_TEXT_SECONDARY}'>{source}</span>"
            else:
                rich = desc
            self._desc_label.setText(rich)
            self._desc_label.setVisible(bool(rich))
            self._hint_label.setVisible(False)
            self._apply_mention_icon()
            return
        if self._query:
            hls = self._all_highlight_queries(display, self._query)
            if hls:
                self._path_label.setHighlights(hls, Colors.SEARCH_HIGHLIGHT)

    def update_data(self, file_data: Dict[str, str], query: str):
        """更新 widget 数据并刷新显示（用于回收复用）

        避免创建新 QWidget 的开销。
        """
        self._data = file_data
        self._query = query
        # 更新图标（类型可能变化；mention/session/section 由 _update_display 处理）
        if not self._is_special_type(file_data.get("type", "")):
            emoji = self._get_file_emoji(file_data["path"], file_data.get("type", ""))
            self._icon_label.setPixmap(QPixmap())
            self._icon_label.setText(emoji)
        # 更新路径显示
        self._update_display()

    def reuse(self, file_data: Dict[str, str], query: str):
        """复用 widget，重置状态并更新数据

        与 update_data 的区别：额外重置 _hovered 和 _selected，
        防止前一次鼠标悬停/选中的状态残留到新生命周期。
        """
        self._hovered = False
        self._selected = False
        self.update_data(file_data, query)
        self._apply_bg()

    def set_selected(self, selected: bool):
        """设置选中状态

        鼠标 hover 时 _selected 与 _hovered 同时为 True（hover 即选中）。
        leaveEvent 只清 _hovered，保持 _selected，确保鼠标离开后键盘仍可继续导航。
        """
        self._selected = selected
        if self._data.get("type") == "empty_hint":
            return  # 空态提示行无选中态
        # 不再在 selected 时清空 _hovered —— hover 即选中，两者共存
        self._apply_bg()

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
        # selected 仍可能为 True（hover 即选中），此时背景仍为 REALTIME_TAG_BG
        self._apply_bg()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.LeftButton:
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

    def __init__(self, parent=None):
        super().__init__(parent)
        self._all_items: List[Dict[str, str]] = []
        self._filtered_items: List[Dict[str, str]] = []
        self._selected_index = 0
        self._last_selected_index = -1
        self._item_widgets: List[FileMentionItemWidget] = []
        self._visible = False
        self._current_query = ""
        self._root_dir: str = ""
        self._additional_roots: tuple[str, ...] = ()
        self._file_cache: List[Dict[str, str]] = []
        self._cache_dirty = True
        self._gitignore_patterns: List[str] = []  # .gitignore 模式缓存
        self._ignore_rules: "IgnoreRules" = IgnoreRules([])  # 预编译的 gitignore 规则（扫描前更新）
        self._async_pending = False  # 异步扫描进行中标志，防重复调度
        self._scanning = False  # 扫描进行中标志，防止自身扫描触发目录变化信号
        self._pending_refresh = False  # 扫描完成后是否需要刷新显示
        self._pending_query = ""  # 扫描期间缓存的 query（完成后用于刷新）
        self._scan_thread: Optional[threading.Thread] = None  # 后台扫描线程引用
        self._last_query = ""  # 上次过滤的 query，用于增量剪枝
        self._scan_generation = 0  # 扫描代次：根目录切换时递增，用于丢弃过期后台扫描结果
        self._rendered_count = 0  # 当前已渲染的 widget 数量（懒加载，滚动/键盘向下时递增）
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
        # 会话搜索的项目归属：show_card 由 main_widget 传入当前项目名，
        # 非空时只列该项目的会话（SQL project 过滤 + 回落路径内存过滤）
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
        self._pending_filter_query = ""  # 待处理的筛选 query

        self.setVisible(False)
        self._setup_ui()
        # 后台扫描完成 → 回主线程应用结果（跨线程，Qt 自动使用队列连接）
        self._scanFinished.connect(self._on_scan_finished)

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
        self.setStyleSheet(CardStyles.floating("FileMentionCard"))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # ---- 面包屑路径条：工作区 > a > b，段可点击跳转到对应层级 ----
        self._breadcrumb_bar = QWidget(self)
        self._breadcrumb_bar.setAttribute(Qt.WA_StyledBackground, True)
        self._breadcrumb_bar.setFixedHeight(BREADCRUMB_HEIGHT)
        self._breadcrumb_bar.setStyleSheet("background: transparent; border: none;")
        crumb_layout = QHBoxLayout(self._breadcrumb_bar)
        crumb_layout.setContentsMargins(12, 0, 12, 0)
        crumb_layout.setSpacing(4)
        crumb_layout.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self._crumb_layout = crumb_layout
        self._crumb_labels: List[QWidget] = []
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
        # 懒加载：滚动接近底部时追加下一批 widget
        self._scroll_area.verticalScrollBar().valueChanged.connect(self._on_scroll)
        layout.addWidget(self._scroll_area)

    def refresh_style(self):
        """响应主题切换：重烘焙卡片表面 + 滚动区 QSS + 已渲染条目

        卡片表面走 CardStyles.floating（CARD_BG/BORDER 主题源色），只在
        __init__ 烘焙一次会停留构造时主题（浅色构建 → 切深色后白底停留）。
        滚动条色取自 Colors.SCROLLBAR_HANDLE_BG（主题源属性），随主题重建并
        强制 unpolish/polish 即时生效。已渲染条目的文字/高亮色同理，逐个
        refresh_theme（懒加载下通常仅几十个，成本可忽略）。
        """
        Colors.refresh()
        self.setStyleSheet(CardStyles.floating("FileMentionCard"))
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
        # 已渲染条目：文字色/高亮色随主题（背景由指纹机制自愈）
        for w in list(self._item_widgets):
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

        if self._additional_roots:
            # 多根的显示路径带工作区前缀，不能沿用单目录相对路径增量拼接。
            self.invalidate_cache()
            if self._visible:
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
                self.load_items(self._current_query)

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
        self._file_cache.sort(key=lambda x: (0 if x["type"] == "dir" else 1, x["name"].lower()))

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
        q_idx = 0
        q_len = len(query)
        for ch in text:
            if ch == query[q_idx]:
                q_idx += 1
                if q_idx == q_len:
                    return True
        return False

    @staticmethod
    def _score_item(item: Dict[str, str], query: str) -> int:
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
        rel_lower = item["relative_path"].lower()

        # 完全一致
        if query == name_lower:
            return 100
        # 前缀匹配
        if name_lower.startswith(query):
            return 80
        # 子串匹配（文件名优先于完整路径）
        if query in name_lower:
            return 60
        if query in rel_lower:
            return 55
        # fuzzy 匹配（收紧：仅文件名子序列，且 query ≥3 字符才启用。
        # 路径子序列几乎永不失手——任意 2 字符都能在数千路径中按序命中，
        # 曾致搜索结果过宽；文件名短 query 同理）
        if len(query) >= 3 and FileMentionCard._fuzzy_match(name_lower, query):
            return 40
        return 0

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
        """同名目录按绑定顺序编号，浏览和手动输入使用同一套路径。"""
        used_names = set()
        for root in roots:
            base = os.path.basename(root) or os.path.splitdrive(root)[0] or "工作区"
            name = base
            number = 2
            while name.casefold() in used_names:
                name = f"{base} ({number})"
                number += 1
            used_names.add(name.casefold())
            yield name, root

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
            return
        if self._scan_thread and self._scan_thread.is_alive():
            # 已有扫描进行中：其完成信号会应用结果；若届时缓存仍脏会重扫
            return

        gitignore_patterns = [] if self._additional_roots else self._parse_gitignore(Path(self._root_dir))
        self._gitignore_patterns = gitignore_patterns
        # 预编译 gitignore 规则：不可变纯 Python 对象，可安全跨线程共享
        self._ignore_rules = IgnoreRules.compile(gitignore_patterns)
        self._scanning = True
        root_dir = self._root_dir
        extras = self._additional_roots
        gen = self._scan_generation
        max_items = MAX_SCAN_ITEMS
        # 局部变量捕获规则对象：不可变、只读，主线程与扫描线程共享安全
        ignore_rules = self._ignore_rules

        def worker():
            try:
                if extras:
                    result = FileMentionCard._scan_workspaces((root_dir, *extras), max_items)
                else:
                    result = _scan_tree(root_dir, ignore_rules, max_items)
                self._scanFinished.emit((gen, *result))
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[FileMention] 后台扫描异常: {e}")
                self._scanFinished.emit((gen, None, None, None, False))

        self._scan_thread = threading.Thread(target=worker, name="file-mention-scan", daemon=True)
        self._scan_thread.start()

    def _on_scan_finished(self, result):
        """后台扫描完成（主线程）：应用缓存、注册监视器、按需刷新显示"""
        gen, items, snapshots, watched, truncated = result
        self._scan_thread = None
        self._scanning = False

        if items is None:
            # 扫描失败：保持缓存脏，不自动重试（避免异常导致死循环），
            # 下次 show / 切目录会重新扫描。
            return

        if gen != self._scan_generation:
            # 结果过期（扫描期间根目录已切换）→ 丢弃；若仍脏则重扫
            if self._cache_dirty and self._root_dir and os.path.isdir(self._root_dir):
                QTimer.singleShot(0, self._scan_files)
            return

        self._file_cache = items
        self._dir_snapshots = snapshots

        # ⚠️ 不再为每个子目录注册 QFileSystemWatcher。
        # macOS 上 addPath 实测 30ms/个（Qt 为每条路径建独立 FSEvents 流），
        # 本仓 1009 个非忽略目录 = 主线程冻结约 30 秒；MainThreadWatchdog
        # 抓到的 1022ms 只是其中一段（同一次阻塞只报一次，日志看不出全貌）。
        # 现在只监听根目录（_update_fs_watcher 已注册），深层新增/删除由
        # 缓存 TTL 重扫兜底（_CACHE_TTL_S，后台线程扫描本仓仅 32ms）。
        self._cache_at = time.monotonic()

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
            self._current_query = self._pending_query
            self.load_items(self._pending_query)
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
            # 延迟一帧重新应用选中状态（新 widget 的 setStyleSheet 可能延迟生效）
            if has_items and self._item_widgets:
                self._last_selected_index = -1
                QTimer.singleShot(0, self._deferred_select_first)

    def _render_incremental(self):
        """增量渲染——复用现有 widget，避免反复创建/销毁

        懒加载：初始只渲染前 RENDER_CHUNK 项（保持首屏流畅），滚动/键盘向下时
        由 _extend_render 逐批追加，最多到 MAX_RENDERED_ITEMS 软上限。
        精确搜索不受渲染上限影响——_filtered_items 始终保留全量匹配结果。

        快速路径：前 keep 项（keep=min(已渲染数, 全量数)）与已渲染 widget 逐一同
        path 时只 update_data，保留懒加载已渲染量——文件系统增量更新重入时
        不再销毁重建、不回顶。path 序列变化（query 变化等）才走全量重建。
        """
        # ---- 快速路径：前 keep 项与已渲染 widget 逐一同 path → 只 update_data ----
        # keep = min(已渲染数, 全量数)。懒加载渲染到深处（如 84 项）后，文件系统
        # 增量更新会触发 load_items 重入本函数：若把 _rendered_count 强制重置回
        # INITIAL_RENDER_COUNT，长度不等会跌入全量重建（84 个 widget 销毁重建 +
        # 滚动回顶）——用户浏览中表现为整卡闪烁、位置跳顶、明显卡顿。
        old_count = len(self._item_widgets)
        keep = min(old_count, len(self._filtered_items))
        if keep and all(
            self._item_widgets[i].item_data["path"] == self._filtered_items[i]["path"] for i in range(keep)
        ):
            for w, item in zip(self._item_widgets[:keep], self._filtered_items[:keep]):
                w.update_data(item, self._current_query)
            self._rendered_count = keep
            # 全量结果变短 → 删除多余 widget（hide 立即生效，deleteLater 下一拍才析构，
            # 不 hide 会与新布局重叠绘制造成闪现）
            if old_count > keep:
                for w in self._item_widgets[keep:]:
                    try:
                        self._scroll_layout.removeWidget(w)
                        w.hide()
                        w.deleteLater()
                    except RuntimeError:
                        pass
                del self._item_widgets[keep:]
            # 高度必须无条件同步：TTL 重扫的占位高度（BREADCRUMB+1 行）下
            # 进入目录后列表 path 未变，若只在前缀变短时设高度，卡片会卡在
            # 占位矮高度（实测 68px，只露出一行半）。同值 setFixedHeight 无副作用。
            self.setFixedHeight(self._card_height(len(self._item_widgets)))
            return

        # 懒加载：初始只渲染 INITIAL_RENDER_COUNT 项（可见行 + 缓冲），
        # 其余由 _extend_render 在滚动/键盘向下时按需追加。
        # [PERF] 这里曾是 RENDER_CHUNK(200)，首屏为此多创建近 190 个用户看不见的
        #        QWidget（≈33ms），而卡片一屏只显示 MAX_VISIBLE_ITEMS(8) 行。
        self._rendered_count = min(INITIAL_RENDER_COUNT, len(self._filtered_items))
        new_items = self._filtered_items[: self._rendered_count]

        old_widgets = list(self._item_widgets)  # 复制

        viewport = self._scroll_area.viewport()
        # 重建期间挂起重绘：批量销毁/复用/新建的中间帧（hide 后的重排、
        # 新 widget 未着色）会闪现，搜索逐键重建时尤为明显
        viewport.setUpdatesEnabled(False)
        try:
            self._rebuild_widgets(old_widgets, new_items)
        finally:
            viewport.setUpdatesEnabled(True)

        # 计算卡片高度（含面包屑路径条）
        self.setFixedHeight(self._card_height(len(self._item_widgets)))
        # 渲染重建后强制滚动回顶部，防止 Qt 在布局变化期间自动调整
        # 滚动位置导致 _update_selection 的 ensureWidgetVisible 滚动到中间
        self._scroll_area.verticalScrollBar().setValue(0)

    def _rebuild_widgets(self, old_widgets: List["FileMentionItemWidget"], new_items: List[Dict[str, str]]):
        """全量重建 widget 列表（复用同 path 旧项；调用方负责挂起重绘）"""
        # 构建旧 widget 的 path→widget 映射
        old_by_key = {}
        for w in old_widgets:
            try:
                _ = w.isVisible()
                old_by_key[w.item_data["path"]] = w
            except RuntimeError:
                continue

        # 按新顺序：复用匹配的旧 widget，多余的新建，多余的删除
        new_widgets: List[FileMentionItemWidget] = []
        leftover = dict(old_by_key)  # 消耗副本
        seen_paths = set()

        for item in new_items:
            path = item["path"]
            if path in leftover and path not in seen_paths:
                w = leftover.pop(path)
                seen_paths.add(path)
                w.reuse(item, self._current_query)
                new_widgets.append(w)
            else:
                w = FileMentionItemWidget(item, self._current_query, self._scroll_content)
                w.clicked.connect(self._on_item_clicked)
                w.hovered.connect(self._on_item_hovered)
                new_widgets.append(w)

        self._item_widgets = new_widgets

        # 删除不再需要的旧 widget（hide 立即生效：deleteLater 要到下一拍事件循环，
        # 期间 widget 仍挂在父级可见、保持旧几何，与新 widget 重叠绘制 → 闪现）
        for w in leftover.values():
            try:
                self._scroll_layout.removeWidget(w)
                w.hide()
                w.deleteLater()
            except RuntimeError:
                pass

        # 清空布局（确保顺序正确）
        for i, w in enumerate(self._item_widgets):
            idx = self._scroll_layout.indexOf(w)
            if idx != i:
                self._scroll_layout.insertWidget(i, w)

    def _extend_render(self):
        """懒加载：追加下一批 widget（仅新建，不复用/重排已有项）

        相比全量 _render_incremental，本方法只创建新 widget 并追加到布局尾部，
        O(chunk) 复杂度，滚动/键盘浏览到深列表时保持流畅。
        """
        total = len(self._filtered_items)
        if self._rendered_count >= total or self._rendered_count >= MAX_RENDERED_ITEMS:
            return
        end = min(self._rendered_count + RENDER_CHUNK, total, MAX_RENDERED_ITEMS)
        viewport = self._scroll_area.viewport()
        # 批量创建期间挂起重绘：新 widget 已挂布局但尚未布局/着色的半成品帧
        # 会以透明/错位形态闪现一帧，滚动初期第一批追加时最为明显
        viewport.setUpdatesEnabled(False)
        try:
            for item in self._filtered_items[self._rendered_count : end]:
                w = FileMentionItemWidget(item, self._current_query, self._scroll_content)
                w.clicked.connect(self._on_item_clicked)
                w.hovered.connect(self._on_item_hovered)
                self._item_widgets.append(w)
                self._scroll_layout.addWidget(w)
        finally:
            viewport.setUpdatesEnabled(True)
        self._rendered_count = end

    def _on_scroll(self, value: int):
        """滚动条接近底部时追加下一批 widget（懒加载）"""
        # 抑制窗口：滚动期间/刚结束 150ms 内忽略 hover 同步（见 __init__ 注释）
        self._hover_suppress_until = time.monotonic() + 0.15
        if self._rendered_count >= len(self._filtered_items):
            return
        sb = self._scroll_area.verticalScrollBar()
        if sb.maximum() - value < ITEM_HEIGHT * 3:
            self._extend_render()

    @staticmethod
    def _matches_multi(item: Dict[str, str], query: str) -> bool:
        """多关键字匹配：| = OR, & = AND

        例如 query="doc|config&json" 表示匹配文件名/路径包含 "doc"
        或同时包含 "config" 与 "json" 的项。
        尾部 &（如 "config&"）自动忽略空 AND 部分，不会导致全不匹配。
        """
        if not query:
            return True
        text = (item["name"] + " " + item["relative_path"]).lower()

        for or_term in query.split("|"):
            or_term = or_term.strip()
            if not or_term:
                continue
            # 过滤空 AND 部分：让 "config&" 等价于 "config"
            and_parts = [p.strip() for p in or_term.split("&") if p.strip()]
            if not and_parts:
                continue
            if all(part in text for part in and_parts):
                return True
        return False

    def _collect_mention_items(self) -> List[Dict[str, str]]:
        """从 UIPluginRegistry 拉取所有插件提及条目（@ 卡片顶部智能体区）

        provider list_func 均为内存回调（无 I/O），同步拉取无阻塞。
        条目补全 path（mention:// 唯一键，供 widget 复用映射）与
        relative_path（= name，兼容既有过滤/评分逻辑）。
        """
        items: List[Dict[str, str]] = []
        try:
            from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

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
        """重建面包屑路径条：根段「工作区」+ 当前浏览层各级段

        点击任一段跳转到该层级（根段回根目录）。每次 load_items 后调用。

        [PERF] 段签名未变化时直接跳过：load_items 随每次按键触发，
        全量 deleteLater + 新建 QLabel 是无谓的布局抖动。
        """
        root_name = "工作区" if self._additional_roots else os.path.basename(self._root_dir) or "工作区"
        sig = (root_name, self._browse_rel)
        if sig == self._breadcrumb_sig:
            return
        self._breadcrumb_sig = sig
        # 清空旧段
        while self._crumb_layout.count():
            item = self._crumb_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.deleteLater()
        self._crumb_labels.clear()

        segments: List[tuple] = [("", root_name)]
        if self._browse_rel:
            acc = ""
            for part in self._browse_rel.split("/"):
                acc = f"{acc}/{part}" if acc else part
                segments.append((acc, part))

        for i, (rel, name) in enumerate(segments):
            if i > 0:
                sep = QLabel("›")
                sep.setAttribute(Qt.WA_TransparentForMouseEvents, True)
                sep.setStyleSheet(
                    f"QLabel {{ color: {Colors.TEXT_SECONDARY}; {get_font_family_css()} {font_size_css(12)}; background: transparent; }}"
                )
                self._crumb_layout.addWidget(sep)
                self._crumb_labels.append(sep)
            is_last = i == len(segments) - 1
            lbl = _CrumbLabel(name)
            color = Colors.TEXT_PRIMARY if is_last else Colors.REALTIME_TEXT_SECONDARY
            lbl.setStyleSheet(
                f"QLabel {{ color: {color}; {get_font_family_css()} {font_size_css(12)}; background: transparent; }}"
            )
            lbl.setCursor(Qt.PointingHandCursor)
            try:
                lbl.clicked.connect(lambda rel=rel: self._enter_dir(rel))
            except RuntimeError:
                continue
            self._crumb_layout.addWidget(lbl)
            self._crumb_labels.append(lbl)

    def _resolve_browse_rel(self, rel_no_slash: str) -> str:
        """把输入框回填的浏览层路径解析到缓存中的真实目录 relative_path

        Windows 习惯：大小写不敏感匹配；未命中返回根层（空串）。
        """
        rel_no_slash = (rel_no_slash or "").strip("/")
        if not rel_no_slash:
            return ""
        low = rel_no_slash.lower()
        for item in self._file_cache:
            if item["type"] == "dir" and item["relative_path"].lower() == low:
                return item["relative_path"]
        return ""

    def _enter_dir(self, rel_dir: str):
        """进入（或返回）某一级目录：仅浏览模式下生效，重新加载本级列表"""
        rel_dir = rel_dir.strip("/")
        if rel_dir == self._browse_rel:
            # 同层 → 仅刷新
            self.load_items(self._current_query)
            return
        self._browse_rel = rel_dir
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
        """确保懒加载 widget 覆盖到 idx（跨页/首尾跳转前补渲染）

        返回 idx 是否已渲染。渲染上限 MAX_RENDERED_ITEMS 之外的位置
        不可达（_filtered_items 仍保留全量，选中不可视）。
        """
        while idx >= self._rendered_count and self._rendered_count < len(self._filtered_items):
            before = self._rendered_count
            self._extend_render()
            if self._rendered_count == before:
                break
        return idx < len(self._item_widgets)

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
        starts: List[int] = []
        n = len(self._filtered_items)
        for i, item in enumerate(self._filtered_items):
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
        if not self._commit_selection(target):
            return False
        self._scroll_group_to_top(target)
        return True

    def _scroll_group_to_top(self, target_idx: int):
        """分组跳转后让该分类顶部（分组标题行）对齐视口顶部"""
        top_idx = target_idx
        if target_idx > 0 and self._is_section_index(target_idx - 1):
            top_idx = target_idx - 1
        if not (0 <= top_idx < len(self._item_widgets)):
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
        if not self._cache_dirty and (now - self._session_cache_at) < self._SESSION_CACHE_TTL:
            return self._session_items_cache
        # 自然过期（cache_at > 0 且非 dirty）：旧数据仍可用，后台预取不阻塞按键。
        # 强制失效（show_card 置零 cache_at / dirty）走同步，保「切换项目立即重拉」语义。
        if self._session_cache_at > 0 and not self._cache_dirty and self._session_items_cache:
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
            from app.core.conversation.backend import get_session_storage

            storage = get_session_storage()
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

    def _card_height(self, rows: int) -> int:
        """按可见行数计算卡片总高（含面包屑条）"""
        if rows <= 0:
            return 0
        return min(rows, MAX_VISIBLE_ITEMS) * ITEM_HEIGHT + BREADCRUMB_HEIGHT

    def load_items(self, query: str = ""):
        """根据 query 即时筛选并防抖渲染（多关键字 + fuzzy）

        两种模式：
        - 浏览模式（query 为空）：只列出当前浏览层（_browse_rel）的直接子项，
          目录右侧带「进入目录 Tab」提示；根层顶部依次为「智能体 / 会话 / 文件」
          三个分组标题，子层只有「文件」分组。
        - 搜索模式（query 非空）：仍对全量文件缓存递归全局搜索（不局限于当前
          浏览层），同时匹配智能体与会话标题，按「智能体 / 会话 / 文件」分组。
        """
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
            # ---- 搜索模式：全局递归搜索（不局限于当前浏览层）----
            if "|" in query or "&" in query:
                # 多关键字模式：布尔匹配
                file_items = [item for item in self._file_cache if self._matches_multi(item, query)]
            else:
                # 单关键字模式：全量评分 + 全排序
                q_lower = query.lower()
                scored = [(self._score_item(item, q_lower), item) for item in self._file_cache]
                scored = [(s, item) for s, item in scored if s > 0]
                scored.sort(key=lambda x: -x[0])
                file_items = [item for _, item in scored]
        else:
            # ---- 浏览模式：只列当前浏览层的直接子项（不铺开递归）----
            prefix = f"{self._browse_rel}/" if self._browse_rel else ""
            file_items = [
                item
                for item in self._file_cache
                if item["relative_path"].startswith(prefix) and "/" not in item["relative_path"][len(prefix) :]
            ]
            file_items.sort(key=lambda x: (0 if x["type"] == "dir" else 1, x["name"].lower()))
            # 本级目录标记「可进入」→ 行右侧显示「进入目录 Tab ›」；浏览层显示本级名称
            file_items = [
                dict(item, display_name=item["name"], enterable=(item["type"] == "dir")) for item in file_items
            ]

        # ---- 组装分组（标题行 + 各组条目，空组不显示标题）----
        sections: List[tuple] = []
        if not query and self._browse_rel:
            # 子目录浏览层：只有文件分组
            sections = [("文件", file_items)]
        else:
            sections = [("助手", mention_items), ("文件", file_items), ("会话", session_items)]
        combined: List[Dict[str, str]] = []
        for title, entries in sections:
            if not entries:
                continue
            combined.append(
                {
                    "type": "section_title",
                    "name": title,
                    "path": f"section://{title}",
                    "relative_path": title,
                }
            )
            combined.extend(entries)
        # 空态提示行：浏览空目录/搜索无结果时不再隐藏整张卡片——
        # 否则用户困在空目录里连面包屑返回都点不到（无法退出）
        if not combined:
            hint = "此目录为空" if not query else "无匹配结果"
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

    def _do_filter_and_render(self):
        """防抖定时器超时后执行增量渲染"""
        self._render_incremental()
        if self._filtered_items:
            self._select_first_selectable()
        # 无匹配项时清除残留 widget
        elif self._item_widgets:
            self._render_incremental()

    def _select_first_selectable(self):
        """重置并选中第一个可选条目（跳过开头的分组标题/空态提示行）

        强制重置 _last_selected_index 为 -1，确保 _update_selection 总能生效：
        _render_incremental 可能创建了新 widget，而 _last_selected_index 若仍为 0
        （上次选中值），old_idx == new_idx 守卫会跳过，新 widget 的 index 0 得不到
        选中状态。首项为分组标题行时用 select_next 跳到第一个可选条目（顺带
        复用其懒加载渲染扩展）。
        """
        if not self._filtered_items:
            return
        self._last_selected_index = -1
        self._selected_index = 0
        self._update_selection()
        if self._is_section_index(0):
            self.select_next()

    def _deferred_select_first(self):
        """延迟一帧选中第一个可选项（新 widget 创建后 style 可能延迟生效）"""
        try:
            if self._item_widgets:
                self._select_first_selectable()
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
        if sender in self._item_widgets:
            idx = self._item_widgets.index(sender)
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
        if time.monotonic() < self._hover_suppress_until:
            return
        try:
            idx = self._item_widgets.index(widget)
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
        old_idx = self._last_selected_index
        new_idx = self._selected_index

        if old_idx != new_idx:
            if 0 <= old_idx < len(self._item_widgets):
                self._item_widgets[old_idx].set_selected(False)
            if 0 <= new_idx < len(self._item_widgets):
                self._item_widgets[new_idx].set_selected(True)

        self._last_selected_index = new_idx

        # 滚动到可见（键盘导航/初始化；hover 同步不拖动视口）
        if scroll_into_view and 0 <= self._selected_index < len(self._item_widgets):
            self._scroll_area.ensureWidgetVisible(self._item_widgets[self._selected_index], 0, 0)

    def _is_section_index(self, idx: int) -> bool:
        """该索引是否为不可选中行（分组标题/空态提示）"""
        return (
            0 <= idx < len(self._filtered_items)
            and self._filtered_items[idx].get("type") in ("section_title", "empty_hint")
        )

    def select_next(self) -> bool:
        """选择下一项（跳过分组标题行；懒加载：到已渲染末尾时先追加下一批）"""
        if not self._item_widgets:
            return False
        idx = self._selected_index
        while True:
            # 到已渲染末尾且还有更多 → 先追加，让键盘能继续向下
            if idx >= len(self._item_widgets) - 1 and len(self._item_widgets) < len(self._filtered_items):
                self._extend_render()
            if idx < len(self._item_widgets) - 1:
                idx += 1
                if self._is_section_index(idx):
                    continue
                self._selected_index = idx
                self._update_selection()
                return True
            return False

    def select_prev(self) -> bool:
        """选择上一项（跳过分组标题行）"""
        idx = self._selected_index
        while idx > 0:
            idx -= 1
            if self._is_section_index(idx):
                continue
            self._selected_index = idx
            self._update_selection()
            return True
        return False

    def select_current(self):
        """确认选中当前项（文件 → fileSelected；插件提及 → mentionSelected；
        历史会话 → sessionSelected）"""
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
        if self._cache_dirty and not self._async_pending:
            # 🚀 立即显示卡片（占位高度），异步扫描
            # 设占位高度确保容器 _do_expand 不会读到 natural_h ≈ 0。
            # 已有可见内容（TTL 重扫的常态）时保持当前高度，否则每次重扫
            # 都会把卡片瞬间压成一行再弹回。
            if not self._visible:
                self.setFixedHeight(BREADCRUMB_HEIGHT + ITEM_HEIGHT)
            self._visible = True
            self.setVisible(True)
            self.updateGeometry()
            self._pending_query = self._current_query
            self._async_pending = True
            QTimer.singleShot(0, self._async_scan_and_refresh)
            return

        # 缓存就绪 → 即时过滤，无 I/O
        self.load_items(self._current_query)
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
        self._pending_refresh = True
        self._scan_files()

    def dismiss(self):
        """关闭卡片"""
        self._filter_timer.stop()
        self._visible = False
        self.setVisible(False)
        self._current_query = ""  # 重置陈旧 query，防止下次 @ 触发时泄漏
        self._browse_rel = ""  # 重置目录浏览层
        self.dismissed.emit()

    @property
    def is_card_visible(self) -> bool:
        return self._visible

    @property
    def filtered_count(self) -> int:
        return len(self._filtered_items)
