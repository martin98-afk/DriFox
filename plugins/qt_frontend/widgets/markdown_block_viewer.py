# -*- coding: utf-8 -*-
"""纯 Qt 块级 Markdown 渲染器原型（P0/P1 预研）。

目标：验证用原生 Qt 控件替换 CodeWebViewer (QWebEngineView) 的视觉还原度。
覆盖块类型：标题/段落(行内格式/链接/行内code)/列表/表格/引用/分隔线/
代码块(Pygments 高亮+行号+复制)/think 折叠卡/<tool> 工具卡/
「⚙ 工具与思考」折叠分区。
不含：ECharts(P2)、图片异步加载(P2)、diff 内嵌高亮(P2)。

设计：
- 解析层：markdown 文本 → 有序块列表（think/tool/code/html），复用项目现有的
  python-markdown 实例与 Pygments formatter，保证高亮配色与 WebEngine 版一致。
- 控件层：每个块映射一个 QWidget。think/tool 归入「工具与思考」区（对齐
  WebEngine 版 reorganizeContent 行为）；正文块在下方按文档顺序排列。
- 高度由原生 layout 协商，无需 JS 上报（对应 pywebview_height 链路整体删除）。
"""

import hashlib
import json
import math
import os
import re
import sys
import time
from collections import OrderedDict
from collections.abc import MutableMapping
from typing import Any, Callable, Dict, List, Literal, NamedTuple, Optional, Tuple, overload

from PyQt5.QtCore import QEvent, QFile, QEasingCurve, QPoint, QPointF, QPropertyAnimation, QRectF, QSize, Qt, QTimer, QVariantAnimation, pyqtSignal

# [X1] 四级派发间隔：常量权威定义在 card_render_core（模块级导出）。
# 本模块由 message_card 懒导入，彼时 card_render_core 已在 sys.modules，零额外成本。
from ._bounded_caches import _BoundedToolMdCache, remember_tool_markdown
from .card_render_core import (
    ADAPTIVE_FAST_MS,
    ADAPTIVE_SAFETY_MS,
    ADAPTIVE_SLOW_MS,
    SOFT_BOUNDARY_MERGE_MS,
    _escape_bare_hash_headers,
    _get_lexer_cached,
    _format_tool_progress_badge,
    _think_snake_svg,
    tool_entry_timing,
    _tool_preview_is_placeholder,
    TOOL_SWEEP_CYAN,
    TOOL_SWEEP_DELAY_MS,
    TOOL_SWEEP_MS,
    TOOL_SWEEP_PERIOD_MS,
    TOOL_SWEEP_VIOLET,
    get_markdown_instance,
)
from PyQt5.QtGui import QBrush, QColor, QLinearGradient, QPainter, QPen, QPixmap, QTextCursor, QTextOption
from PyQt5.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from PyQt5.QtWidgets import QSizePolicy

try:  # QSvgRenderer：思考流式 spinner / qrc 图标渲染依赖
    from PyQt5.QtSvg import QSvgRenderer

    _HAS_QT_SVG = True
except Exception:  # pragma: no cover
    _HAS_QT_SVG = False

import html as _html_mod

from ..qt.icon import IconWidget
from ..qt.controls import ScrollArea
from ..utils.design_tokens import (
    Animations,
    Colors,
    get_unified_scrollbar_style,
    scale_font_size,
    set_style_sheet_if_changed,
    chat_font_css,
)
from ..utils.scroll_tuning import install_fast_wheel
from ..utils.appearance import get_font_family_css, get_icon

try:  # pygments 独立包，顶层安全导入
    from pygments import highlight

    _HAS_PYGMENTS = True
except Exception:  # pragma: no cover - demo 环境兜底
    _HAS_PYGMENTS = False
    highlight = None  # 保持名字绑定，调用方必须以 _HAS_PYGMENTS 守卫


def _tool_cn_name_safe(name: str) -> str:
    try:
        from .render_helpers import _get_tool_cn_name

        return _get_tool_cn_name(name)
    except Exception:
        return name


def _is_light_theme() -> bool:
    try:
        from ..utils.theme_manager import theme_manager

        return theme_manager.is_light_theme()
    except Exception:
        return False


# ── 主题令牌层（与 WebEngine 版 :root CSS 变量同源）────────────────
# 背景：本模块原先直接读 Colors.ASSISTANT_CARD_*，那是「卡片外壳」色（暗橙底/
# 亮橙字），而 WebEngine 版正文用的是 current_theme() 的面板色。两套色源导致
# 纯 Qt 渲染与 WebEngine 观感割裂。本层统一取 current_theme()，逐一对齐
# message_card._load_skeleton 里的 :root 变量，缺键回落 Colors。
def _qt_theme() -> Dict[str, str]:
    """返回本模块使用的扁平色表，键名对齐 WebEngine 版 CSS 变量名。"""
    try:
        from ..utils.design_tokens import current_theme

        t = current_theme()
    except Exception:
        t = {}
    light = _is_light_theme()
    # 语义派生量（WebEngine 版在 CSS 里现算，这里预先算好）
    row_alt = "rgba(15, 23, 42, 0.03)" if light else "rgba(255, 255, 255, 0.02)"
    row_hover = "rgba(15, 23, 42, 0.05)" if light else "rgba(255, 255, 255, 0.05)"
    row_header = "rgba(15, 23, 42, 0.06)" if light else "rgba(255, 255, 255, 0.04)"
    return {
        "border": t.get("border") or Colors.BORDER,
        "border_accent": t.get("border_accent") or Colors.BORDER_ACCENT,
        "text": t.get("text_primary") or Colors.TEXT_PRIMARY,
        "text_secondary": t.get("text_secondary") or Colors.TEXT_SECONDARY,
        "text_muted": t.get("text_muted") or Colors.TEXT_MUTED,
        "accent": t.get("accent") or Colors.TEXT_ACCENT,
        "accent_warm": t.get("accent_warm") or Colors.ACCENT_WARM,
        "content_bg": t.get("content_bg") or Colors.CONTENT_BG,
        "row_alt": row_alt,
        "row_hover": row_hover,
        "row_header": row_header,
        "light": light,
    }


def _accent_rgba(hex_color: str, alpha: float) -> str:
    """#rrggbb → rgba(r,g,b,alpha)（对齐 message_card._accent_rgba 语义）。"""
    h = (hex_color or "").lstrip("#")
    if len(h) != 6:
        return hex_color or "transparent"
    try:
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    except Exception:
        return hex_color or "transparent"
    return f"rgba({r}, {g}, {b}, {alpha})"


# ── 解析常量 ──────────────────────────────────────────────────────
_THINK_OPEN = "<think>"
_THINK_CLOSE = "</think>"
_TOOL_OPEN = "<tool>"
_TOOL_CLOSE = "</tool>"
_CODE_FONT_SIZE = scale_font_size(13)
_BODY_MAX_HEIGHT = 400  # 代码区内部滚动上限(px)

_FENCE_RE = re.compile(r"^([ \t]*)```([\w+#.-]*)[ \t]*\n", re.M)

# 顶层块元素切分（在 **已转 HTML** 的片段上跑）：blockquote / table / hr。
# 命名组即块类型名。table 非贪婪跨行匹配到 </table>。
_BLOCK_ELEMENT_RE = re.compile(
    r"(?P<quote><blockquote\b[^>]*>.*?</blockquote>)"
    r"|(?P<table><table\b[^>]*>.*?</table>)"
    r"|(?P<hr><hr\s*/?>)",
    re.S | re.I,
)

# ── 流式活动坞（Streaming Dock）常量（对齐 WebEngine 版 _STREAMING_DOCK_CSS）──
# 与 WebEngine 版 body.streaming-dock #tool-content 的 max-height 保持一致。
# 原值 110（≈3-4 行）视觉上与"折叠"难区分，用户反馈误以为工具区默认收起。
_DOCK_LOG_MAX = 264  # 工具卡区内滚限高 ≈9-10 行（web #tool-content max-height）

_QWIDGETSIZE_MAX = 16777215

try:  # qrc 编译资源注册（幂等）：main.py 仅注册深色 icons_rc，
    # 浅色主题 icons_light_rc 主程序链路从未 import → 必须在此补齐
    from ..utils import icons_light_rc as _icons_light_rc  # noqa: F401
    from ..utils import icons_rc as _icons_rc  # noqa: F401

    _HAS_QRC_ICONS = True
except Exception:
    _HAS_QRC_ICONS = False


# qrc svg → QPixmap 缓存：key=(prefix/icon_name, size)，含主题前缀故主题切换自动换图。
_ICON_PIXMAP_CACHE: Dict[Tuple[str, int], QPixmap] = {}
_ICON_PIXMAP_CACHE_MAX = 256


def _qrc_icon_pixmap(icon_name: str, size: int = 16) -> Optional[QPixmap]:
    """qrc svg 图标 → QPixmap（主题感知 prefix，QSvgRenderer 直渲）。

    不能用 QLabel 富文本 <img src="qrc:...">：该路径经 QImageReader/svg
    imageformat 插件 + style 缩放，含椭圆弧（A/a）的 SVG 小尺寸下渲染为空白
    （实测 思考过程/工具 全空白，无弧的 todo 正常）。QSvgRenderer 为 QtSvg 模块
    API，直渲矢量 path 不经插件，弧完整；渲染结果 setPixmap 到 QLabel。
    失败返回 None，调用方回退 emoji。
    """
    if not _HAS_QRC_ICONS or not _HAS_QT_SVG:
        return None
    try:
        from .render_helpers import get_tool_qrc_prefix, _qrc_icon_exists

        prefix = get_tool_qrc_prefix()
        if not _qrc_icon_exists(prefix, icon_name):
            return None
        key = (f"{prefix}/{icon_name}", size)
        cached = _ICON_PIXMAP_CACHE.get(key)
        if cached is not None:
            return cached
        qrc_path = ":" + prefix[len("qrc:") :] if prefix.startswith("qrc:") else prefix
        f = QFile(f"{qrc_path}/{icon_name}.svg")
        if not f.open(QFile.ReadOnly):
            return None
        data = bytes(f.readAll())
        f.close()
        renderer = QSvgRenderer(data)
        if not renderer.isValid():
            return None
        dpr = 2.0
        try:
            _screen = QApplication.primaryScreen()
            if _screen is not None:
                dpr = _screen.devicePixelRatio() or 2.0
        except Exception:
            dpr = 2.0
        pm = QPixmap(int(size * dpr), int(size * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.transparent)
        painter = QPainter(pm)
        renderer.render(painter, QRectF(0, 0, size, size))
        painter.end()
        if len(_ICON_PIXMAP_CACHE) >= _ICON_PIXMAP_CACHE_MAX:
            _ICON_PIXMAP_CACHE.clear()
        _ICON_PIXMAP_CACHE[key] = pm
        return pm
    except Exception:
        return None


def _measure_expanded_height(wrap: QWidget) -> int:
    """以当前实际宽度测量折叠容器展开后的真实高度。

    QLabel(wordWrap) 的 sizeHint 按"理想宽度"算行数，在窄布局里低估高度——
    直接拿 sizeHint 当动画终点会导致到位后放开限高的瞬间二次跳变。
    此函数对 hasHeightForWidth 的子项用 heightForWidth(可用宽) 精确测量。
    """
    lay = wrap.layout()
    if lay is None:
        return wrap.sizeHint().height()
    m = lay.contentsMargins()
    inner_w = wrap.width() - m.left() - m.right()
    if inner_w <= 40:  # 未布局/宽度未知 → 退回 sizeHint
        return max(wrap.sizeHint().height(), 24)
    total = m.top() + m.bottom()
    n = 0
    for i in range(lay.count()):
        it = lay.itemAt(i)
        wdg = it.widget() if it is not None else None
        if wdg is None or wdg.isHidden():
            continue
        if n:
            total += lay.spacing()
        h = wdg.heightForWidth(inner_w) if wdg.hasHeightForWidth() else 0
        if h <= 0:
            h = wdg.sizeHint().height()
        total += max(h, wdg.minimumSizeHint().height())
        n += 1
    return int(total)


# ── 思考 spinner：SVG 预渲染缓存 ──────────────────────────────────
# [PERF] 原实现在 paintEvent 里 `QSvgRenderer(svg.encode())` —— 每帧都重新构造
# 渲染器并重新解析一遍 SVG XML（含 4 个 circle + dasharray），40ms 定时器即 25fps，
# 每个可见思考块每秒 25 次解析，多思考块线性放大。
# 改为：模块级单例渲染器 + 按 devicePixelRatio 缓存位图，每帧只剩 drawPixmap。
# 旋转仍交给 painter 变换（省内存，无需缓存 30 个角度）。
_SPINNER_RENDERER: Any = None  # None=未初始化 / False=不可用 / QSvgRenderer=就绪
_SPINNER_PIXMAP_CACHE: Dict[float, QPixmap] = {}
_SPINNER_PIXMAP_CACHE_MAX = 8  # DPR 取值极少（1.0/1.25/1.5/2.0…），封顶防异常环境膨胀


def _get_spinner_renderer() -> Any:
    """惰性构造全局唯一的 QSvgRenderer（解析一次，终身复用）。"""
    global _SPINNER_RENDERER
    if _SPINNER_RENDERER is None:
        if not _HAS_QT_SVG:
            _SPINNER_RENDERER = False
        else:
            try:
                r = QSvgRenderer(_think_snake_svg().encode("utf-8"))
                _SPINNER_RENDERER = r if r.isValid() else False
            except Exception:
                _SPINNER_RENDERER = False
    return _SPINNER_RENDERER or None


def _get_spinner_pixmap(dpr: float) -> Optional[QPixmap]:
    """按 devicePixelRatio 返回预渲染好的 spinner 位图，失败返回 None。"""
    renderer = _get_spinner_renderer()
    if renderer is None:
        return None
    cached = _SPINNER_PIXMAP_CACHE.get(dpr)
    if cached is not None:
        return cached
    try:
        sz = renderer.defaultSize()
        w = int(sz.width()) if sz.width() > 0 else 18
        h = int(sz.height()) if sz.height() > 0 else 18
        pm = QPixmap(round(w * dpr), round(h * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.transparent)
        painter = QPainter(pm)
        painter.setRenderHint(QPainter.Antialiasing)
        renderer.render(painter, QRectF(0, 0, w, h))
        painter.end()
    except Exception:
        return None
    if len(_SPINNER_PIXMAP_CACHE) >= _SPINNER_PIXMAP_CACHE_MAX:
        _SPINNER_PIXMAP_CACHE.clear()
    _SPINNER_PIXMAP_CACHE[dpr] = pm
    return pm


class _ThinkingSpinner(QWidget):
    """原生思考预览的圆环。"""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._angle = 0
        renderer = _get_spinner_renderer()
        self.setFixedSize(renderer.defaultSize() if renderer else QSize(18, 18))
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._tick)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if Animations.motion_enabled():
            self._timer.start()

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def _tick(self) -> None:
        self._angle = 360 * ((time.monotonic() * 1000) % 1500) / 1500
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        drawn = False
        if _HAS_QT_SVG:
            try:
                pm = _get_spinner_pixmap(self.devicePixelRatioF())
                if pm is not None:
                    p.translate(self.width() / 2, self.height() / 2)
                    p.rotate(self._angle)
                    p.setRenderHint(QPainter.SmoothPixmapTransform)
                    dpr = pm.devicePixelRatioF()
                    p.drawPixmap(QPointF(-pm.width() / (2 * dpr), -pm.height() / (2 * dpr)), pm)
                    drawn = True
            except Exception:
                drawn = False
        if not drawn:
            # 兜底：无 SVG / 渲染失败时画简单圆弧
            rect = QRectF(3, 3, self.width() - 6, self.height() - 6)
            p.setPen(QPen(QColor(255, 200, 50), 2.5, Qt.SolidLine, Qt.RoundCap))
            p.drawArc(rect, -round(self._angle * 16), 100 * 16)
        p.end()


# ── 通用标记段切分 ────────────────────────────────────────────────
# [PERF] 增量 HTML 转换（_md_to_html_incremental）的缓存与合并判定。
# 普通短段保留原条数上限；流式长段的历史版本按实际对象大小提前淘汰。
def _render_payload_size(value) -> int:
    """统计缓存持有的字符串、块字典和表格行/单元格；共享子对象保守重复计费。"""
    size = sys.getsizeof(value)
    if isinstance(value, dict):
        return size + sum(_render_payload_size(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return size + sum(_render_payload_size(item) for item in value)
    return size


class _RenderCache(MutableMapping):
    def __init__(self, max_entries: int, max_bytes: int):
        self._entries = OrderedDict()
        self._max_entries = max_entries
        self._max_bytes = max_bytes
        self._used_bytes = 0

    def __len__(self):
        return len(self._entries)

    def __iter__(self):
        return iter(self._entries)

    def __getitem__(self, key):
        return self._entries[key][0]

    def get(self, key, default=None):
        entry = self._entries.get(key)
        if entry is None:
            return default
        self._entries.move_to_end(key)
        return entry[0]

    def __delitem__(self, key):
        _, size = self._entries.pop(key)
        self._used_bytes -= size

    def __setitem__(self, key, value):
        if key in self._entries:
            del self[key]
        size = _render_payload_size(key) + _render_payload_size(value)
        if size > self._max_bytes:
            return
        while len(self) >= self._max_entries or self._used_bytes + size > self._max_bytes:
            del self[next(iter(self._entries))]
        self._entries[key] = (value, size)
        self._used_bytes += size

    def clear(self):
        self._entries.clear()
        self._used_bytes = 0


_HTML_PREFIX_CACHE_MAX = 128
_HTML_PREFIX_CACHE = _RenderCache(_HTML_PREFIX_CACHE_MAX, 2 * 1024 * 1024)
_TEXT_BLOCK_CACHE_MAX = 512
_TEXT_BLOCK_CACHE = _RenderCache(_TEXT_BLOCK_CACHE_MAX, 4 * 1024 * 1024)
# [PERF] 代码块 Pygments 高亮结果缓存：key = (code, lang, style)，
# value = <pre> inner HTML。虚拟滚动把 CodeBlockWidget 卸载/重建当常态（批次
# 回收 → 滚动回看 → 原位重建），实例级缓存随实例死亡、重建路径命中率恒为 0，
# 必须模块级才能跨重建命中（#9 cProfile 实证 highlight 占导出耗时 46%）。
# 单条硬顶：超大 diff 高亮 HTML 膨胀 12.7 倍（见 test_tool_block_lazy_body 头注），
# 不设单条上限时少数巨块即可挤占全池；超限条目现算不缓存。
_CODE_HIGHLIGHT_CACHE_MAX = 64
_CODE_HIGHLIGHT_CACHE_MAX_ITEM_CHARS = 128 * 1024
# [T3-A/R6 同口径] 超长代码块高亮降级阈值（与 card_render_core._TAIL_CODE_WRAP_MAX_CHARS
# 同 4000 字口径，层级不同：那边是 WebEngine 渲染层产物管线，这边是 Qt 构造链）。
# 实测（T3-A 探针）：400 行块首次 pygments 36ms + setHtml 排版 ~18ms = 构造帧尾刺 54ms；
# 超阈值块改 escape 纯文本后语义不变（降级口径与 I1 一致，f0f14a76）。
_QT_CODE_HIGHLIGHT_MAX_CHARS = 4000
_CODE_HIGHLIGHT_CACHE = _RenderCache(_CODE_HIGHLIGHT_CACHE_MAX, 2 * 1024 * 1024)
_LIST_OR_QUOTE_CONT_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)]|>)\s?")


def _highlight_inner_cached(code: str, lang: str) -> Optional[str]:
    """缓存 QTextDocument 使用的内联 token 色，字号由外层 pre 控制。"""
    if len(code) > _QT_CODE_HIGHLIGHT_MAX_CHARS:
        return None
    style = "friendly" if _is_light_theme() else "dracula"
    key = (code, lang, style)
    cached = _CODE_HIGHLIGHT_CACHE.get(key)
    if cached is not None:
        return cached
    if not _HAS_PYGMENTS or highlight is None:
        return None
    try:
        from ..utils.inline_highlight import inline_formatter

        lexer = _get_lexer_cached(lang)
        # QTextDocument 没有网页的 Pygments 样式表。缓存带主题颜色的 token，
        # 才能让原生代码块显示与简洁模式相同的语法高亮。
        inner = highlight(code, lexer, inline_formatter(style)).removesuffix("\n")
    except Exception:
        inner = None
    if inner is not None and len(inner) <= _CODE_HIGHLIGHT_CACHE_MAX_ITEM_CHARS:
        _CODE_HIGHLIGHT_CACHE[key] = inner
    return inner


def _config_fingerprint() -> str:
    """影响 HTML 产出的配置指纹（主题 id + 字号档位 key）。

    ⚠️ 字号必须用 `get_ui_font_size_key()`（返回档位 key '-5'~'10'，能唯一区分
    16 个档位），不能用 `get_ui_font_size()`：后者返回的是**未缩放的 base**，
    而 `FONT_SIZE_OPTIONS` 里全部 16 个档位的 base 都是 14 → 指纹去重后只剩
    一个值，字号维度完全空转（进指纹无意义）。

    取不到时返回固定串（退化为纯文本寻址），不抛错。
    """
    try:
        from ..utils.design_tokens import get_ui_font_size_key

        theme_id = ""
        try:
            from ..utils.theme_manager import theme_manager

            theme_id = theme_manager.get_current_theme_id() or ""
        except Exception:
            pass
        return f"{theme_id}|{get_ui_font_size_key()}"
    except Exception:
        return "default"


def _text_block_cache_key(text: str) -> tuple[str, str]:
    """段级缓存的 key：配置指纹 + 段原文。

    ⚠️ 必须带配置指纹：`_md_to_html` 产出的 inline style 内嵌**当前主题色**与
    **当前字号**，而缓存只按文本寻址时不感知这些配置 → 切主题 / 改字号后会
    命中旧配置的 HTML（实测 b1==b2 stale 复现）。带上指纹即可根治任何漏掉的
    刷新入口（配置一变 key 就变）。
    """
    return _config_fingerprint(), text


def _last_top_block_opens_mergeable(prefix: str) -> bool:
    """prefix 的最后一个顶层块是否「仍在展开」的列表 / 引用。

    只在这为真、且 tail 首行也是列表/引用标记时，两者才真会合并 —— 此时
    切分必然破坏结构，才需要整段转换。

    细化前是「tail 首行是列表标记就整段转换」，把「prefix 收尾于普通段落、
    tail 开一个新列表」这种**完全安全**的情形也一并挡掉了。压测 payload 上
    该误判占 305/800（38%），是守卫收紧后收益退化的主因。

    ⚠️ 两处容易漏判的形态（review + fuzz 实测不等价）：
    1. 尾部纯空白块要向前跳过：`- x\\n\\n  \\n\\n- y` 里最后一个「顶层块」是
       只有空格的空白块，它不会截断上面的列表 —— 不跳过就会误判为「末块不是
       列表」而错误切分，把同一个列表拆成两个。
    2. 末块自身是缩进块（缩进代码 / 懒 continuation）时也要判可合并：后续
       列表标记行会被 python-markdown 归到同一次块解析里。
    """
    # 用下标跳过尾部空白段，避免每段都复制此前的整篇回复。
    end = len(prefix)
    while end and prefix[end - 1] == "\n":
        end -= 1
    while True:
        cut = prefix.rfind("\n\n", 0, end)
        last = prefix[cut + 2 if cut != -1 else 0 : end]
        if last and not last.isspace():
            break
        if cut == -1:
            return False
        end = cut
    for line in last.split("\n"):
        if not line.strip():
            continue
        if line[0] in " \t":
            # 末块本身是缩进块：后续列表标记会被归到同一次块解析
            return True
        return bool(_LIST_OR_QUOTE_CONT_RE.match(line))
    return False
# prefix 中的 ``` 计数：奇数 = 有未闭合围栏，此时 tail 处在围栏内部，切分会
# 把围栏内容割裂（prefix 侧围栏未闭 / tail 侧多出一个开标记）。
_FENCE_RE_CACHE = re.compile(r"^\s{0,3}```", re.M)
# 行首为 `<` 的行（裸 HTML 块）：python-markdown 的 htmlStash 会把这类内容
# 抽成占位符再回填，占位符可横跨多个 md 源行，**无法**按空行安全切分。
# 实测对比（各 800 组随机 fuzz）：
#   路线 A（行首任意 `<` → 整段转换）   纯 md 0/800，含 HTML 0/800
#   路线 B（块级标签白名单)            纯 md 0/800，含 HTML 19/800（2.4%）
# 白名单兜不住 `<span>` / `<br>` / `<b>` / `<!-- -->` 这类被 md 当作块处理的
# 形态，故取更宽的路线 A： correctness 优先，实现也更简（无需维护标签清单）。
_LEADING_HTML_LINE_RE = re.compile(r"^\s*<", re.M)


def _split_tag_segments(md_text: str, open_tag: str, close_tag: str, spans: Optional[List[Tuple[int, int]]] = None) -> List[Tuple[str, str, bool]]:
    """切分 <tag>...</tag> 段。返回 [("text"|"tag", 内容, 是否闭合)]。

    与 CodeWebViewer._inject_think_cards 同策略：open 到「下一个 open 前
    的最后一个 close」为一个块；未闭合标记 closed=False（流式态）。

    [P0] spans：传入 list 时同步收集每段的原文区间 (start, end)，供
    parse_blocks(with_spans=True) 顶层段缓存增量复用。注意：无 open 时
    rest 的 close_tag 剥除会缩短文本，但 span 始终标注原文区间。
    """
    segments: List[Tuple[str, str, bool]] = []
    i = 0
    while i < len(md_text):
        start = md_text.find(open_tag, i)
        if start == -1:
            rest = md_text[i:].replace(close_tag, "")
            if rest.strip():
                segments.append(("text", rest, True))
                if spans is not None:
                    spans.append((i, len(md_text)))
            break
        pre = md_text[i:start]
        if pre.strip():
            segments.append(("text", pre, True))
            if spans is not None:
                spans.append((i, start))
        t0 = start + len(open_tag)
        nxt = md_text.find(open_tag, t0)
        search_end = nxt if nxt != -1 else len(md_text)
        close = md_text.rfind(close_tag, t0, search_end)
        if close != -1:
            content = md_text[t0:close]
            if content.strip():
                segments.append(("tag", content, True))
                if spans is not None:
                    spans.append((start, close + len(close_tag)))
            i = close + len(close_tag)
        else:
            content = md_text[t0:search_end]
            if content.strip():
                segments.append(("tag", content, False))
                if spans is not None:
                    spans.append((start, search_end))
            i = search_end
    return segments


def _split_code_fences(text: str, spans: Optional[List[Tuple[int, int]]] = None) -> List[Tuple[str, str, str, bool]]:
    """在文本段内切分 fenced code。返回 [("text"|"code", 内容, lang, closed)]。

    [P0] spans：与 _split_tag_segments 同款，标注段内相对区间。
    """
    out: List[Tuple[str, str, str, bool]] = []
    pos = 0
    while pos < len(text):
        m = _FENCE_RE.search(text, pos)
        if not m:
            seg = text[pos:]
            if seg.strip():
                out.append(("text", seg, "", True))
                if spans is not None:
                    spans.append((pos, len(text)))
            break
        head = text[pos : m.start()]
        if head.strip():
            out.append(("text", head, "", True))
            if spans is not None:
                spans.append((pos, m.start()))
        lang = (m.group(2) or "").strip()
        body_start = m.end()
        indent = m.group(1) or ""
        closer = re.compile(r"^" + re.escape(indent) + r"```[ \t]*$", re.M)
        cm = closer.search(text, body_start)
        if cm is not None:
            code_body = text[body_start : cm.start()]
            out.append(("code", code_body, lang, True))
            if spans is not None:
                spans.append((m.start(), cm.end()))
            pos = cm.end()
        else:  # 未闭合（流式中）
            code_body = text[body_start:]
            out.append(("code", code_body, lang, False))
            if spans is not None:
                spans.append((m.start(), len(text)))
            pos = len(text)
    return out


# ── <tool> 字段解析（简化版，对齐 message_card 规则） ─────────────
_TOOL_NAME_RE = re.compile(r"\nname:\s*(.+)$", re.M)
_TOOL_SUCCESS_RE = re.compile(r"\nsuccess:\s*(true|false)\s*$", re.M | re.I)
_TOOL_RESULT_END_RE = re.compile(r"\n(?:diff|success|tool_call_id|echarts):")
_TOOL_DIFF_END_RE = re.compile(r"\n(?:success|tool_call_id|echarts):")
_TOOL_CALL_ID_RE = re.compile(r"\ntool_call_id: (.+)$", re.M)


def _last_field_start(content: str, marker: str) -> int:
    pos = content.rfind(marker)
    if pos < 0:
        return -1
    pos += len(marker)
    # 与原来的 \s? 一样，只跳过一个空白字符（含换行）。
    return pos + 1 if content[pos : pos + 1].isspace() else pos


def _extract_balanced_braces(text: str, start: int) -> Optional[str]:
    """从 start 处的 { 提取平衡 JSON 对象（跳过字符串内括号）。"""
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        c = text[i]
        if esc:
            esc = False
            continue
        if c == "\\":
            esc = True
            continue
        if in_str:
            if c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None


def _tool_title_color(name: str) -> str:
    """工具卡标题色（MCP / 子智能体 / 普通工具三态），走主题 token。
    对齐 WebEngine 版 render_tool_block 的 title_color 分流。
    """
    if name and name.startswith("mcp__"):
        return Colors.TOOL_TITLE_MCP
    if name:
        try:
            from ..dependencies import tools_registry
            from ..dependencies import tool_names

            reg = tools_registry().get(tool_names.ToolNameMapper.to_native(name))
            if reg and reg.metadata and reg.metadata.get("subagent_task"):
                return Colors.TOOL_TITLE_SUBAGENT
        except Exception:
            pass
    return Colors.TOOL_TITLE


def _is_edit_tool_name(name: str) -> bool:
    """延迟判断编辑类工具（结果展示在正文而非工具折叠区，对齐 WebEngine 版规则）。"""
    if not name:
        return False
    try:
        from .message_card import _edit_tools

        return name in _edit_tools()
    except Exception:
        return False


def _tool_path_from_block(block: Dict[str, Any], max_len: int = 56) -> str:
    return _tool_path_from_args(_tool_args_from_block(block), max_len)


def _tool_path_from_args(args: Dict[str, Any], max_len: int = 56) -> str:
    """超长路径保留开头目录与末尾文件名。"""
    if not args:
        return ""
    path = str(args.get("path") or args.get("file_path") or "").strip()
    if len(path) <= max_len:
        return path
    half = (max_len - 1) // 2
    return f"{path[:half]}…{path[-half:]}"


def _tool_args_from_block(block: Dict[str, Any]) -> Dict[str, Any]:
    """解析 block 的 args_raw 为 dict；无/非法 JSON 返回空 dict"""
    raw = block.get("args_raw") or ""
    if not raw:
        return {}
    try:
        args = json.loads(raw)
    except Exception:
        return {}
    return args if isinstance(args, dict) else {}


def _parse_tool_block(content: str) -> Dict[str, Any]:
    """解析 <tool> 内部字段 → {name, cn_name, args_json, args_raw, result, success}"""
    # 补一个换行使首行和中间行规则一致，正则可按固定前缀跳过长正文。
    content = "\n" + content.strip()
    name_m = _TOOL_NAME_RE.search(content)
    name = name_m.group(1).strip() if name_m else ""
    success_m = None
    for success_m in _TOOL_SUCCESS_RE.finditer(content):  # 取最后一个行首匹配
        pass
    success = (success_m.group(1).lower() == "true") if success_m else True

    # args：name 行之后的第一个平衡 {}
    args_raw = ""
    if name_m:
        brace = content.find("{", name_m.end())
        if brace != -1:
            extracted = _extract_balanced_braces(content, brace)
            if extracted:
                args_raw = extracted

    # 取最后一个字段。result 的结束标记必须严格晚于可选空白之后的位置。
    result = ""
    if (start := _last_field_start(content, "\nresult:")) >= 0:
        meta = _TOOL_RESULT_END_RE.search(content, start)
        result = content[start : meta.start() if meta else None].strip()

    diff_content = ""
    if (start := _last_field_start(content, "\ndiff:")) >= 0:
        # 原规则在截取后的 diff 首位也识别元字段，即使它紧贴冒号。
        if not content.startswith(("success:", "tool_call_id:", "echarts:"), start):
            meta = _TOOL_DIFF_END_RE.search(content, start)
            diff_content = content[start : meta.start() if meta else None].strip()

    call_id = _TOOL_CALL_ID_RE.search(content)
    cn_name = name
    try:
        cn_name = _tool_cn_name_safe(name) if name else name
    except Exception:
        pass
    return {
        "name": name,
        "cn_name": cn_name or name,
        "tool_call_id": call_id.group(1).strip() if call_id else "",
        "args_raw": args_raw,
        "result": result,
        "diff": diff_content,
        "success": success,
        "is_edit": _is_edit_tool_name(name),
    }


def _split_block_elements(text: str) -> List[Tuple[str, str]]:
    """已转 HTML 的片段 → [("text"|"quote"|"table"|"hr", 内容)]。

    顶层块元素（blockquote / table / hr）必须拆成独立块：Qt 富文本对它们的
    渲染能力残缺（实测 blockquote 丢边框与底色、table 无圆角、hr 只是默认
    灰线），靠内联 style 救不回来。拆开后由 QuoteCard / TableBlockWidget /
    HRSeparator 用真实 QWidget 渲染。

    注意：输入必须是 **已转 HTML** 的片段（正则匹配的是 HTML 标签，不是
    markdown 源码），调用方负责先 md_to_html。
    """
    out: List[Tuple[str, str]] = []
    pos = 0
    for m in _BLOCK_ELEMENT_RE.finditer(text):
        head = text[pos : m.start()]
        if head.strip():
            out.append(("text", head))
        out.append((m.lastgroup or "hr", m.group(0)))
        pos = m.end()
    tail = text[pos:]
    if tail.strip():
        out.append(("text", tail))
    return out


@overload
def parse_blocks(md_text: str, with_spans: Literal[False] = False) -> List[Dict[str, Any]]: ...


@overload
def parse_blocks(md_text: str, with_spans: Literal[True]) -> tuple[List[Dict[str, Any]], list[tuple]]: ...


def parse_blocks(md_text: str, with_spans: bool = False):
    """markdown 全文 → 块列表。type ∈ think/tool/code/html/tag/quote/table/hr。

    [P0] with_spans=True 时返回 (blocks, top_segs)：top_segs 为顶层段元数据
    [(kind, closed, seg_start, seg_end, seg_blocks)]（绝对坐标），供
    _parse_blocks_incremental 流式增量复用。默认 False 返回纯 list，既有
    调用方零影响。
    """
    # 没有标签和代码围栏时只会产生一个顶层文本段。保留独立列表，后加的进度块不进段缓存。
    if "<" not in md_text and "```" not in md_text:
        plain = _plain_text_blocks(md_text)
        if not with_spans:
            return plain
        return (plain, [("text", True, 0, len(md_text), plain.copy())]) if md_text.strip() else ([], [])

    blocks: List[Dict[str, Any]] = []
    think_spans: List[Tuple[int, int]] | None = [] if with_spans else None
    top_segs: List[tuple] | None = [] if with_spans else None
    for kind, content, closed in _split_tag_segments(md_text, _THINK_OPEN, _THINK_CLOSE, spans=think_spans):
        seg_blocks: List[Dict[str, Any]] = []
        if kind == "tag":
            seg_blocks.append({"type": "think", "content": content, "completed": closed})
        else:
            for tkind, tbody, tclosed in _split_tag_segments(content, _TOOL_OPEN, _TOOL_CLOSE):
                if tkind == "tag":
                    fields = _parse_tool_block(tbody)
                    seg_blocks.append({"type": "tool", **fields, "closed": tclosed})
                    continue
                for ckind, cbody, lang, fence_closed in _split_code_fences(tbody):
                    if ckind == "code":
                        seg_blocks.append({"type": "code", "lang": lang, "code": cbody, "closed": fence_closed})
                    else:
                        seg_blocks.extend(_split_plugin_tags(cbody))
        blocks.extend(seg_blocks)
        if think_spans is not None and top_segs is not None:
            ts, te = think_spans[len(top_segs)]
            top_segs.append((kind, closed, ts, te, seg_blocks))
    if top_segs is not None:
        return blocks, top_segs
    return blocks


# [P0] 顶层段缓存增量的等价性论证（供审查，勿删）：
# 前提：流式追加满足 md.startswith(prev_md)（单调追加；内容替换/懒回调重设
# 自动退回全量）。顶层段切分（_split_tag_segments）无后效：每个段的区间与
# closed 判定只由「段起点到下一个 open（或文末）」的原文决定，已产出段的
# 后追加不改变其切分结果；suffix 只可能：①并入末段（末段开放/未闭合）
# ②另起新段（末段已闭合）③填入末段之后被 strip 丢弃的空白 rest。
# 三种情形都等价于「复用全部闭合段 + 从切点 parse_blocks(md[cut:])」。
# 嵌套层（tool/fence/tag）随所属顶层段整体复用或整体重解析，不跨段混合。
# 已知漂移窗口：插件注册表热插拔发生在两次 reconcile 之间时，复用段的
# tag 切分不重算（流式毫秒级窗口内注册表变化可忽略；与段级缓存同口径）。
def _parse_blocks_incremental(md, prev_md, prev_top_segs):
    """单调追加时的增量解析：复用已闭合顶层段，仅重解析尾部。

    返回 (blocks, top_segs)，与 parse_blocks(md, with_spans=True) 同构。
    """
    if not prev_top_segs:
        return parse_blocks(md, with_spans=True)
    kind, closed, s, e, _blocks = prev_top_segs[-1]
    if e < len(prev_md):
        # 闭合段后原文还有被 strip 丢弃的空白 rest：suffix 填入该空白区
        cut, reuse = e, prev_top_segs
    elif kind == "text" or not closed:
        # 末段开放（text 段 / 未闭合 think/tool/fence）：suffix 并入该段
        cut, reuse = s, prev_top_segs[:-1]
    else:
        # 闭合段恰在文末：suffix 另起新段
        cut, reuse = e, prev_top_segs
    blocks, top_segs = parse_blocks(md[cut:], with_spans=True)
    if cut:
        top_segs = [(k2, c2, s2 + cut, e2 + cut, bs2) for (k2, c2, s2, e2, bs2) in top_segs]
    merged = list(reuse) + top_segs
    out: List[Dict[str, Any]] = []
    for _k, _c, _s, _e, bs in merged:
        out.extend(bs)
    return out, merged


class _FencePrefix(NamedTuple):
    end: int
    style: str
    blocks: list[dict]


def _parse_viewer_blocks(md, prev_md, state):
    """复用已换行的闭栏。代码中的 HTML、泛型和比较运算符不影响之前的代码块。"""
    if prev_md is None or not md.startswith(prev_md):
        state = None
    # 前缀切点必在闭栏和换行之间，标签不会横跨切点。外层解析会剥离孤立的结束标签，
    # 因此即使代码中只出现 </tool> 或 </think> 也必须回原路径。
    offset = state.end if isinstance(state, _FencePrefix) else 0
    if (not offset and "```" not in md) or (
        md.find("<", offset) >= 0
        and any(md.find(tag, offset) >= 0 for tag in (_THINK_OPEN, _THINK_CLOSE, _TOOL_OPEN, _TOOL_CLOSE))
    ):
        if state and not isinstance(state, _FencePrefix):
            return _parse_blocks_incremental(md, prev_md, state)
        return parse_blocks(md, with_spans=True)

    style = _config_fingerprint()
    # 保留闭栏后的换行作为下一段开头，与整段切分时传给 Markdown 的原文一致。
    if not isinstance(state, _FencePrefix) or state.style != style:
        state = _FencePrefix(0, style, [])
    start = state.end
    blocks = state.blocks.copy()
    spans = []
    stable = end = 0
    cacheable = True
    for i, (kind, body, lang, closed) in enumerate(_split_code_fences(md[start:], spans)):
        if kind == "text":
            if "<" in body:
                # 插件可以随时更换内联标签渲染器，含潜在标签的正文每轮重新解析。
                cacheable = False
                blocks.extend(_split_plugin_tags(body))
            else:
                blocks.extend(_plain_text_blocks(body))
        else:
            blocks.append({"type": "code", "lang": lang, "code": body, "closed": closed})
            # 文末的三反引号还可能收到非空白字符，导致闭栏失效。
            if cacheable and closed and start + spans[i][1] < len(md):
                end = start + spans[i][1]
                stable = len(blocks)
    if stable:
        state = _FencePrefix(end, style, blocks[:stable])
    return blocks, state


def _split_plugin_tags(text: str) -> List[Dict[str, Any]]:
    """文本段按插件注册的内联标签切分（如 assistant_hub 的 <mood>）。

    无注册标签时零开销直通（单个 html 块）；命中时已注册标签段转
    {type:"tag", tag, content, completed, html} 块，剩余文本保持
    html 块不变。渲染失败/空内容的 tag 块丢弃（不原文泄漏）。
    """
    try:
        from ..ui_plugin_registry import UIPluginRegistry

        tag_names = UIPluginRegistry.get_instance().get_registered_tag_names()
    except Exception:
        tag_names = []
    if not tag_names:
        return _plain_text_blocks(text)

    # 逐标签切分：tag 段标记为 f"tag:{name}"，普通段继续下一层
    queue: List[Tuple[str, str, bool]] = [("plain", text, True)]
    for tag in tag_names:
        open_tag, close_tag = f"<{tag}>", f"</{tag}>"
        if not any(kind == "plain" and open_tag in body for kind, body, _c in queue):
            continue
        nxt: List[Tuple[str, str, bool]] = []
        for kind, body, closed in queue:
            if kind != "plain":
                nxt.append((kind, body, closed))
                continue
            for skind, sbody, sclosed in _split_tag_segments(body, open_tag, close_tag):
                if skind == "tag":
                    nxt.append((f"tag:{tag}", sbody, sclosed))
                else:
                    nxt.append(("plain", sbody, True))
        queue = nxt

    out: List[Dict[str, Any]] = []
    for kind, body, closed in queue:
        if kind.startswith("tag:"):
            tag = kind[4:]
            html = _render_plugin_tag_html(tag, body, closed)
            if html:
                out.append({"type": "tag", "tag": tag, "content": body, "completed": closed, "html": html})
        elif body.strip():
            out.extend(_plain_text_blocks(body))
    return out


def _md_to_html_incremental(text: str) -> str:
    """[PERF] 流式增量 HTML 转换：已闭合前缀走缓存，只重转变动的尾部。

    背景：`_reconcile` 每次对**全量文本**调 `_md_to_html`，剖析显示它占
    `_reconcile` 87%（占整链路 44.5%）。而流式中每 chunk 只追加尾部几十字符，
    前缀是已闭合的顶层块，转换结果恒定不变。

    做法：按最后一个空行边界切成 prefix（已闭合）+ tail（变动中），prefix 的
    HTML 由 `_HTML_PREFIX_CACHE` 按文本寻址复用，tail 单独转换。

    等价性（600 组 prefix × sep × tail 组合实测 byte 级全等，含标题/列表/
    表格/引用/围栏/缩进代码/分隔线/多空行/行内格式）：
    1. 拼接处补一个 `\n`：python-markdown 序列化时在顶层块之间恒插 `\n`,
       分转后该字符丢失。tail 为空或以 `\n\n` 结尾时不补（整段转换不会再加）。
    2. tail 首行以列表标记（- * + / 1.）或 `>` 开头时**不切分**：这两类会与
       prefix 末块合并（列表延续 / 相邻 blockquote 合并），分转会改变结构。
    3. 无空行边界时退化为整段转换。

    缓存按条数和字节数淘汰最久未用前缀。
    只缓存「以空行结尾的已闭合前缀」，不含变动中的尾部，故命中率随会话
    长度单调上升。
    """
    cut = text.rfind("\n\n")
    if cut == -1:
        return _md_to_html(text)
    prefix = text[: cut + 2]
    tail = text[cut + 2 :]
    # ── 等价性守卫：任一命中即整段转换（正确性优先于耗时收益）───────────
    try:
        # c. 空 tail：尾部无内容，直接整段转换（也免了补 \n 的边界判断）
        if not tail.strip():
            return _md_to_html(text)
        # 只有通过围栏、裸 HTML 和空白检查的前缀才会入缓存。新尾部仍逐次检查。
        pkey = _text_block_cache_key(prefix)
        pre_html = _HTML_PREFIX_CACHE.get(pkey)
        if pre_html is None and (
            prefix.isspace() or len(_FENCE_RE_CACHE.findall(prefix)) % 2 or _LEADING_HTML_LINE_RE.search(prefix)
        ):
            return _md_to_html(text)
        if _LEADING_HTML_LINE_RE.search(tail):
            return _md_to_html(text)
        for line in tail.split("\n"):
            if not line.strip():
                continue
            # b. 首个非空行以空白开头 → 缩进延续（缩进代码 / 懒 continuation）
            if line[0] in " \t":
                return _md_to_html(text)
            if _LIST_OR_QUOTE_CONT_RE.match(line) and _last_top_block_opens_mergeable(prefix):
                return _md_to_html(text)  # 与 prefix 末块合并，不能切
            break
    except Exception:
        # 守卫生疑一律回退全量：宁可多花一次转换，也不能产出不等价的 HTML
        return _md_to_html(text)

    try:
        if pre_html is None:
            pre_html = _md_to_html(prefix)
            _HTML_PREFIX_CACHE[pkey] = pre_html
        if tail.endswith("\n\n"):
            return pre_html + _md_to_html(tail)
        return "".join((pre_html, "\n", _md_to_html(tail)))
    except Exception:
        return _md_to_html(text)


def _plain_text_blocks(text: str) -> List[Dict[str, Any]]:
    """普通 markdown 文本 → 块列表（quote/table/hr 独立成块，其余转 html 块）。

    先整段转 HTML 再切：块元素正则匹配的是 HTML 标签。切出的 quote/table
    片段本身已是 HTML（无需二次转换），text 片段原样回传。

    [PERF] 段级结果缓存：`parse_blocks` 会把全文按 think/tool/fence 切成 N 个
    文本段，每段各调本函数一次。流式推进时**只有最后一个段在变**，前 N-1 个
    段文本恒定 —— 按段文本寻址缓存即可命中（实测 payload 上 69 段 → 命中 68 段）。
    这是纯函数结果缓存（同输入必同输出），**天然等价、无需任何等价性守卫**。

    ⚠️ 缓存必须落在本层而非段内再切 prefix/tail：段内切分会被调用 69 次、
    每次的 prefix 都是新文本 → 缓存 0 命中、每段做两次转换，比不优化还慢
    （实测 32000 字符：段内切分 17.0ms vs 不优化 17.2ms，几乎无差）。
    """
    if not text.strip():
        return []
    key = _text_block_cache_key(text)
    cached = _TEXT_BLOCK_CACHE.get(key)
    if cached is not None:
        return [dict(b) for b in cached]
    blocks = _plain_text_blocks_uncached(text)
    _TEXT_BLOCK_CACHE[key] = [dict(b) for b in blocks]
    return blocks


def _plain_text_blocks_uncached(text: str) -> List[Dict[str, Any]]:
    """_plain_text_blocks 的无缓存实现（缓存逻辑见上）。"""
    if not text.strip():
        return []
    html = _md_to_html_incremental(text)
    segs = _split_block_elements(html)
    # 无块元素（最常见）：零额外开销，单个 html 块
    if len(segs) == 1 and segs[0][0] == "text":
        return [{"type": "html", "html": html}]
    out: List[Dict[str, Any]] = []
    for kind, body in segs:
        if kind == "quote":
            out.append({"type": "quote", "html": _unwrap_quote(body)})
        elif kind == "table":
            parsed = _parse_table_html(body)
            if parsed:
                out.append({"type": "table", **parsed})
            else:  # 解析失败：退回普通 html 块，不丢内容
                out.append({"type": "html", "html": body})
        elif kind == "hr":
            out.append({"type": "hr"})
        elif body.strip():
            out.append({"type": "html", "html": body})
    return out


_QUOTE_INNER_RE = re.compile(r"<blockquote\b[^>]*>(.*?)</blockquote>", re.S | re.I)


def _unwrap_quote(html: str) -> str:
    """<blockquote>...</blockquote> → 内部 HTML（外层由 QuoteCard 承载样式）。"""
    m = _QUOTE_INNER_RE.search(html)
    return m.group(1).strip() if m else html


_TD_RE = re.compile(r"<t[dh]\b([^>]*)>(.*?)</t[dh]>", re.S | re.I)
_TR_RE = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.S | re.I)
_THEAD_RE = re.compile(r"<thead\b[^>]*>(.*?)</thead>", re.S | re.I)
_TBODY_RE = re.compile(r"<tbody\b[^>]*>(.*?)</tbody>", re.S | re.I)


def _parse_table_html(html: str) -> Optional[Dict[str, Any]]:
    """markdown 生成的 <table> HTML → 结构化 {header, rows}。

    失败返回 None（调用方退回 html 块）。单元格内容保留富文本（加粗/行内 code），
    只剥掉最外层标签——Qt 富文本无法渲染带圆角/斑马纹的表格，改由
    TableBlockWidget 用 QGridLayout 真实控件渲染。
    """
    try:
        header: List[str] = []
        rows: List[List[str]] = []
        th = _THEAD_RE.search(html)
        body_html = html
        if th is not None:
            for tr in _TR_RE.findall(th.group(1)):
                header = [c.strip() for _, c in _TD_RE.findall(tr)]
            body_html = html[: th.start()] + html[th.end() :]
        tb = _TBODY_RE.search(body_html)
        scan = tb.group(1) if tb is not None else body_html
        for tr in _TR_RE.findall(scan):
            cells = [c.strip() for _, c in _TD_RE.findall(tr)]
            if cells:
                rows.append(cells)
        if not header and rows:  # 无 thead：首行当表头（markdown 扩展不总生成 thead）
            header = rows.pop(0)
        if not header and not rows:
            return None
        return {"header": header, "rows": rows}
    except Exception:
        return None


def _render_plugin_tag_html(tag: str, content: str, completed: bool) -> str:
    """已注册内联标签 → 插件渲染器 HTML（Qt 路径）。失败/空内容返回空串（丢弃，不泄漏原文）。"""
    if not content.strip():
        return ""
    try:
        from ..ui_plugin_registry import UIPluginRegistry

        info = UIPluginRegistry.get_instance().get_tag_renderer(tag)
        if info is None:
            return ""
        return info.render_func(content, {"tag": tag, "completed": completed, "compact": False})
    except Exception:
        return ""


def _block_key(b: Dict[str, Any]) -> str:
    """块内容指纹：reconcile 时跳过未变化的块。

    [P0] 指纹驻留：增量路径复用的块 dict 引用跨帧稳定，首次计算后写入
    "_fp" 键直读，避免已闭合长块每帧重算 sha1。复用前提是块内容不变，
    缓存值恒正确；新解析块无 "_fp" 走原逻辑。
    """
    fp = b.get("_fp")
    if fp:
        return fp
    if b["type"] == "context_activity":
        raw = repr(b.get("event"))
    elif b["type"] == "tool":
        raw = repr((b.get("name"), b.get("args_raw"), b.get("result"), b.get("diff"), b.get("success")))
    elif b["type"] == "tool_streaming":
        raw = repr((b["tool_call_id"], b["name"], b["preview"], b["char_count"], b["add_lines"], b["del_lines"]))
    elif b["type"] == "table":
        # [FIX] table 块 dict 只含 header/rows（无 html/code/content），旧实现
        # raw 恒为空串 → 全部表格恒定同一指纹（#16 实测 table:3eb416223e9e）：
        # 不同表格互撞、流式行增长永不触发原位 update。repr(header)+repr(rows)
        # 作指纹源：markdown 只为闭合 <tr> 产出行，变化粒度 = 整行（无半成品
        # 行逐字符波动），行定格后 fp 稳定无假阳性；稳定表格经 _fp 驻留零重算
        # （2026-11-19 #17）。
        raw = "table:" + repr(b.get("header", [])) + "|" + repr(b.get("rows", []))
    else:
        raw = b.get("html") or b.get("code") or b.get("content") or ""
    tail = f"{b.get('lang', '')}|{b.get('completed', b.get('closed', ''))}"
    return b["type"] + ":" + hashlib.sha1((raw + str(tail)).encode("utf-8")).hexdigest()[:12]


def _md_to_html(md_fragment: str) -> str:
    """markdown 片段 → 注入行内样式的 HTML（Qt 富文本兼容）。"""
    try:
        md = get_markdown_instance()
        md.reset()
        # 裸井号编号（`#56 …`）会被 Python-Markdown 当成 ATX 标题：字号暴涨、
        # `#` 消失。WebEngine 通道由 _sanitize_incomplete_markdown 统一处理，
        # 本通道不走那套预处理，需在此单独转义（判据与实现同源）。
        html = md.convert(_escape_bare_hash_headers(md_fragment))
    except Exception:
        html = "<p>" + _html_mod.escape(md_fragment) + "</p>"
    return _inject_qt_rich_styles(html)


def _rich_styles() -> Dict[str, str]:
    """正文富文本的块级样式表（键=HTML 标签，值=style 内容）。

    对齐 message_card._load_skeleton 的 :root + 块级 CSS，逐条搬到 Qt 富文本：
    - 标题：字号阶梯 + 上边距 > 下边距（格式塔接近原则）+ 行高 1.3
    - 段落：margin 8px 0、行高 1.75、主文字色
    - 列表：上下 margin 8px，行高 1.75
    - 链接：accent 色无下划线
    - 行内 code：accent-glow 底 + accent-text 字 + 圆角 + padding
    """
    t = _qt_theme()
    body = scale_font_size(14)
    code = scale_font_size(13)
    return {
        "h1": f"font-size:{int(body * 1.45)}px; font-weight:700; color:{t['text']};"
        f" margin:14px 0 6px; line-height:1.3;",
        "h2": f"font-size:{int(body * 1.25)}px; font-weight:700; color:{t['text']};"
        f" margin:12px 0 5px; line-height:1.3;",
        "h3": f"font-size:{int(body * 1.1)}px; font-weight:700; color:{t['text']}; margin:10px 0 4px; line-height:1.3;",
        "h4": f"font-size:{body}px; font-weight:700; color:{t['text']}; margin:9px 0 4px; line-height:1.3;",
        "h5": f"font-size:{max(8, body - 1)}px; font-weight:700; color:{t['text']}; margin:8px 0 3px; line-height:1.3;",
        "h6": f"font-size:{max(8, body - 2)}px; font-weight:700; color:{t['text_muted']};"
        f" margin:8px 0 3px; line-height:1.3;",
        "p": f"margin:8px 0; line-height:{round(body * 1.7)}px; color:{t['text']};",
        "ul": "margin:8px 0; line-height:1.75; margin-left:-16px;",
        "ol": "margin:8px 0; line-height:1.75; margin-left:-16px;",
        "li": f"margin:4px 0; line-height:{round(body * 1.7)}px; color:{t['text']};",
        "a": f"color:{t['accent']}; text-decoration:none;",
        "strong": f"color:{t['text']}; font-weight:600;",
        "em": f"color:{t['text_secondary']}; font-style:italic;",
        "code": (
            f"background:{_accent_rgba(t['accent'], 0.10)}; color:{t['accent']};"
            f" font-family:'Consolas',monospace; font-size:{code}px;"
            " padding:1px 5px; border-radius:4px;"
        ),
        "pre": f"font-family:'Consolas',monospace; font-size:{code}px; margin:8px 0;",
        "th": f"background:{t['row_header']}; padding:6px 10px; font-weight:600; color:{t['text']};"
        f" border-bottom:1px solid {t['border_accent']};",
        "td": f"padding:6px 10px; color:{t['text_secondary']}; border-bottom:1px solid {t['border']};",
    }


_STYLE_TAG_RE = re.compile(r"<(h1|h2|h3|h4|h5|h6|p|ul|ol|li|a|strong|em|code|pre|th|td)\b([^>]*)>", re.I)


def _inject_qt_rich_styles(html: str) -> str:
    """为 Qt 富文本补齐浏览器默认样式（对齐 WebEngine 版块级 CSS）。

    Qt 富文本不支持 <style> 与外部样式表，只能内联。逐标签注入 style：
    标题/段落/列表/链接/行内 code/表格单元格。已有 style 的标签不覆盖
    （插件渲染器输出的 HTML 自带样式，避免被冲掉）。
    """
    styles = _rich_styles()

    def _sub(m: "re.Match[str]") -> str:
        tag = m.group(1).lower()
        attrs = m.group(2)
        if "style=" in attrs.lower():
            return m.group(0)
        return f'<{tag}{attrs} style="{styles[tag]}">'

    return _STYLE_TAG_RE.sub(_sub, html)


# ── 控件层：正文块 ────────────────────────────────────────────────
class RichTextLabel(QLabel):
    """段落/标题/列表：QLabel 富文本。"""

    def __init__(self, html: str, parent: Optional[QWidget] = None):
        super().__init__(parent)
        # 布局引擎一次重排会对同一块重复查 heightForWidth，而 QLabel 的每次
        # 查询都重排整篇 QTextDocument（同宽重复也一样，见 heightForWidth）。
        self._hfw_cache: Dict[int, int] = {}
        self.setWordWrap(True)
        self.setTextFormat(Qt.RichText)
        self.setOpenExternalLinks(True)
        self.setTextInteractionFlags(Qt.TextBrowserInteraction | Qt.TextSelectableByMouse)
        self.setProperty("chatBody", True)
        self.set_html(html)

    def set_html(self, html: str) -> None:
        t = _qt_theme()
        # perf: (#5b) 同串跳过：流式每批每段重复 setStyleSheet 会触发
        # QStyleSheetStyle 重建 + 子树 repolish（同串也重建），是每批固定税
        set_style_sheet_if_changed(
            self,
            f"QLabel {{ font-size:{scale_font_size(14)}px;"
            f" color:{t['text_secondary']}; background:transparent; }}",
        )
        self._hfw_cache.clear()
        self.setText(html)

    def heightForWidth(self, w: int) -> int:  # noqa: N802
        """[PERF] 按宽度缓存高度。

        QLabel 的 C++ 实现不按宽度缓存：heightForWidth 每次都
        doc->setTextWidth + documentSize 全量排版（实测 84µs/次，同宽重复
        同样重排），而布局链在一次重排里会对同一块查询 2~3 次。否定实验见
        docs/perf/perf-ledger.md。失效点：内容（set_html）/字体/样式变更。
        """
        key = int(w)
        cache = self._hfw_cache
        cached = cache.get(key)
        if cached is not None:
            return cached
        height = super().heightForWidth(w)
        if len(cache) > 16:  # 窗口拖宽会产生很多宽度；超限整体清空即可
            cache.clear()
        cache[key] = height
        return height

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() in (QEvent.FontChange, QEvent.StyleChange):
            self._hfw_cache.clear()

    def update_content(self, b: Dict[str, Any]) -> None:
        """流式原地更新（reconcile slot 复用约定）。"""
        self.set_html(b.get("html") or "")


class QuoteCard(QFrame):
    """引用块：左侧 accent-warm 竖条 + 暖色底 + 圆角（对齐 WebEngine 版 blockquote）。

    为什么不用富文本 <blockquote>：Qt 富文本对它的 border-left / background
    全部忽略（像素采样验证：加了 border-left:3px 与底色后渲染结果与不加完全
    一致，左侧竖条区域恒为白）。必须上真实 QFrame + 左竖条子控件。
    """

    def __init__(self, html: str, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("quoteCard")
        t = _qt_theme()
        self.setStyleSheet(
            f"QFrame#quoteCard {{ background:{_accent_rgba(t['accent_warm'], 0.08)};"
            f" border:none; border-radius:0 10px 10px 0; }}"
        )
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        bar = QFrame(self)
        bar.setFixedWidth(3)
        bar.setStyleSheet(f"QFrame {{ background:{t['accent_warm']}; border:none; }}")
        lay.addWidget(bar)
        self._label = QLabel(self)
        self._label.setProperty("chatBody", True)
        self._label.setWordWrap(True)
        self._label.setTextFormat(Qt.RichText)
        self._label.setOpenExternalLinks(True)
        self._label.setTextInteractionFlags(Qt.TextBrowserInteraction | Qt.TextSelectableByMouse)
        self._label.setStyleSheet(
            f"QLabel {{ font-size:{scale_font_size(14)}px;"
            f" color:{t['text_secondary']}; background:transparent; padding:8px 12px; }}"
        )
        self._label.setText(html)
        lay.addWidget(self._label, 1)

    def update_content(self, b: Dict[str, Any]) -> None:
        self._label.setText(b.get("html") or "")


class TableBlockWidget(QFrame):
    """表格：真实网格控件（表头底色 / 斑马纹 / 圆角容器 / 行 hover）。

    为什么不用富文本 <table>：Qt 富文本表格只能画 border，做不到
    border-radius、tr:hover、表头与表体分界色（tr 上的 background 会被
    单元格覆盖，且圆角在 QTextTable 上无效）。改成 QGridLayout 后
    斑马纹/表头底/hover 全部可用，且单元格宽度按内容自适应。
    """

    def __init__(self, header: List[str], rows: List[List[str]], parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("tableBlock")
        self._header = list(header or [])
        self._rows = [list(r) for r in (rows or [])]
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(1, 1, 1, 1)
        self._grid.setSpacing(0)
        self._grid.setHorizontalSpacing(0)
        self._grid.setVerticalSpacing(0)
        self._build()

    def _cell_label(self, html: str, is_header: bool) -> QLabel:
        lb = QLabel(html)
        lb.setProperty("chatBody", True)
        lb.setWordWrap(True)
        lb.setTextFormat(Qt.TextFormat.RichText)
        lb.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lb.setContentsMargins(10, 6, 10, 6)
        lb.setStyleSheet(self._header_style if is_header else self._body_style)
        return lb

    def _build(self, keep: int = 0) -> None:
        # 一次更新只解析一次主题。列数、字号或配色改变时旧单元格不能复用。
        theme = _qt_theme()
        size = scale_font_size(14)
        cols = max(len(self._header), max(map(len, self._rows), default=0))
        if (cols, theme, size) != getattr(self, "_style_key", None):
            keep = 0
            self._style_key = (cols, theme, size)
            self._header_style = (
                f"QLabel {{ font-size:{size}px; color:{theme['text']}; font-weight:600;"
                " background:transparent; padding:2px 4px; }"
            )
            self._body_style = (
                f"QLabel {{ font-size:{size}px; color:{theme['text_secondary']}; font-weight:400;"
                " background:transparent; padding:2px 4px; }"
            )
            self.setStyleSheet(
                f"QFrame#tableBlock {{ background:transparent; border:1px solid {theme['border']}; border-radius:10px; }}"
            )
        # 网格按行插入，从末尾移除，避免逐次搬移剩余布局项。
        while self._grid.count() > keep * cols:
            item = self._grid.takeAt(self._grid.count() - 1)
            cell = item.widget() if item is not None else None
            if cell is not None:
                cell.hide()
                cell.deleteLater()
        if not cols:
            return

        offset = int(bool(self._header))
        if self._header and not keep:
            self._add_row(0, self._header, theme["row_header"], header=True)
        for r in range(max(0, keep - offset), len(self._rows)):
            bg = theme["row_alt"] if r % 2 else "transparent"
            self._add_row(r + offset, self._rows[r], bg, last=r == len(self._rows) - 1)

    def _add_row(self, index: int, values: List[str], bg: str, *, header: bool = False, last: bool = False) -> None:
        cols, theme, _ = self._style_key
        bottom = "" if last else f" border-bottom:1px solid {theme['border']};"
        style = f"QWidget {{ background:{bg}; border-right:1px solid {theme['border']};{bottom} }}"
        for c in range(cols):
            cell = QWidget(self)
            # 透明末行也要由单元格自身绘制分隔线，不能依赖子标签的样式继承。
            cell.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            cell.setStyleSheet(style)
            lay = QVBoxLayout(cell)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.addWidget(self._cell_label(values[c] if c < len(values) else "", header))
            self._grid.addWidget(cell, index, c)

    def update_content(self, b: Dict[str, Any]) -> None:
        header = b.get("header") or []
        rows = b.get("rows") or []
        if header == self._header and rows == self._rows:
            if self._style_key[1:] != (_qt_theme(), scale_font_size(14)):
                self._build()
            return
        keep = 0
        same_header = header == self._header
        if same_header:
            # 末行没有下边框，增减行时旧表和新表的末行均不参与前缀复用。
            limit = min(len(rows), len(self._rows))
            if len(rows) != len(self._rows):
                limit -= 1
            while keep < limit and self._rows[keep] == rows[keep]:
                keep += 1
        self._rows[keep:] = [list(row) for row in rows[keep:]]
        self._header = list(header)
        self._build(keep + int(same_header and bool(header)))


class HRSeparator(QFrame):
    """分隔线：1px 主题色横线（对齐 WebEngine 版 hr 的 border-top:1px solid var(--border)）。

    Qt 富文本 <hr> 渲染为默认灰线且忽略 height/background（像素采样验证：
    加与不加渲染结果完全相同），必须用真实控件。
    """

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        t = _qt_theme()
        self.setFixedHeight(1)
        self.setStyleSheet(f"QFrame {{ background:{t['border']}; border:none; }}")

    def update_content(self, b: Dict[str, Any]) -> None:  # noqa: ARG002
        """分隔线无内容，reconcile 复用时无需动作。"""


class _CodeLineNumbers(QFrame):
    """按正文里可见行的实际位置绘制行号，包括长代码块内部滚动后的行号。"""

    def __init__(self, editor: QTextEdit, parent: QWidget):
        super().__init__(parent)
        self._editor = editor
        editor.verticalScrollBar().valueChanged.connect(self.update)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setPen(self.palette().windowText().color())
        block = self._editor.cursorForPosition(QPoint(0, 0)).block()
        while block.isValid():
            rect = self._editor.cursorRect(QTextCursor(block))
            if rect.top() >= self._editor.viewport().height():
                break
            rect.setLeft(0)
            rect.setRight(self.width() - 14)
            painter.drawText(rect, Qt.AlignRight | Qt.AlignVCenter, str(block.blockNumber() + 1))
            block = block.next()


class CodeBlockWidget(QFrame):
    """代码块：语言标签栏 + 行号列(主题色) + Pygments 高亮正文 + 复制按钮。"""

    saveFileRequested = pyqtSignal(str, str)  # (code, lang)

    @staticmethod
    def _code_bg() -> str:
        """代码区实色背景：QTextEdit 透明背景 + 富文本 HTML 在 Qt 下会产生重绘残影，
        必须用不透明底色（实验验证，见 tests/debug/_ab_matrix.py）。"""
        return "#f6f6f7" if _is_light_theme() else "#26272e"

    def __init__(self, code: str, lang: str, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._raw_code = code
        self._lang = lang
        self._highlight_style = None
        self.setObjectName("codeBlock")
        self._height_timer = QTimer(self)
        self._height_timer.setSingleShot(True)
        self._height_timer.setInterval(0)
        self._height_timer.timeout.connect(self._update_height)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ── 顶部工具栏 ──
        self._bar = QFrame(self)
        self._bar.setFixedHeight(43)
        bl = QHBoxLayout(self._bar)
        bl.setContentsMargins(10, 0, 14, 0)
        bl.setSpacing(12)
        self._lang_label = QLabel(lang or "Plain Text", self._bar)
        bl.addWidget(self._lang_label)
        bl.addStretch()
        self._save = QToolButton(self._bar)
        self._save.setToolTip("保存本地文件")
        self._save.clicked.connect(lambda: self.saveFileRequested.emit(self._raw_code, self._lang))
        self._copy = QToolButton(self._bar)
        self._copy.setToolTip("复制代码")
        self._copy.clicked.connect(self._copy_code)
        for button in (self._save, self._copy):
            button.setAutoRaise(True)
            button.setCursor(Qt.PointingHandCursor)
            button.setFixedSize(30, 30)
            button.setIconSize(QSize(22, 22))
            bl.addWidget(button)
        root.addWidget(self._bar)

        body = QHBoxLayout()
        body.setContentsMargins(0, 8, 10, 8)
        body.setSpacing(12)
        self.text_edit = QTextEdit(self)
        self.text_edit.setReadOnly(True)
        self.text_edit.setUndoRedoEnabled(False)
        self.text_edit.setFrameShape(QTextEdit.NoFrame)
        self.text_edit.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.text_edit.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.text_edit.setLineWrapMode(QTextEdit.NoWrap)
        self.text_edit.document().setDocumentMargin(0)
        self._line_numbers = _CodeLineNumbers(self.text_edit, self)
        body.addWidget(self._line_numbers)
        body.addWidget(self.text_edit, 1)
        root.addLayout(body)
        self.text_edit.horizontalScrollBar().rangeChanged.connect(lambda: self._height_timer.start())
        self.refresh_theme()

    def refresh_theme(self) -> None:
        theme = _qt_theme()
        border = theme["border"] if theme["light"] else "#2a3447"
        toolbar = "rgba(0,0,0,0.03)" if theme["light"] else "rgba(255,255,255,0.03)"
        size = scale_font_size(13)
        mono = f"font-family:'Consolas',monospace; font-size:{size}px;"
        bg = self._code_bg()
        set_style_sheet_if_changed(
            self, f"QFrame#codeBlock {{ background:{bg}; border:1px solid {border}; border-radius:10px; }}"
        )
        set_style_sheet_if_changed(
            self._bar,
            f"QFrame {{ background:{toolbar}; border:none; border-bottom:1px solid {border};"
            " border-top-left-radius:10px; border-top-right-radius:10px; }",
        )
        color = theme["accent_warm"] if self._lang else theme["text_muted"]
        set_style_sheet_if_changed(
            self._lang_label,
            f"{get_font_family_css()} color:{color}; font-size:{size}px;"
            " font-weight:bold; background:transparent; border:none;",
        )
        set_style_sheet_if_changed(
            self._line_numbers,
            f"QFrame {{ {mono} color:{theme['text_muted']}; background:transparent;"
            f" border:none; border-right:1px solid {border}; }}",
        )
        scroll_style = "" if os.environ.get("AB_NOSCROLLBAR") else get_unified_scrollbar_style(6)
        set_style_sheet_if_changed(
            self.text_edit, f"QTextEdit {{ {mono} color:{theme['text']}; background:{bg}; border:none; }}\n" + scroll_style
        )
        self._save.setIcon(get_icon("导入"))
        self._copy.setIcon(get_icon("复制"))
        highlight_style = (theme["light"], size)
        if self._highlight_style != highlight_style:
            self._highlight_style = highlight_style
            cursor = self.text_edit.textCursor()
            anchor, position = cursor.anchor(), cursor.position()
            horizontal = self.text_edit.horizontalScrollBar()
            vertical = self.text_edit.verticalScrollBar()
            x, y = horizontal.value(), vertical.value()
            self._apply_highlight(self._raw_code)
            cursor = self.text_edit.textCursor()
            cursor.setPosition(anchor)
            cursor.setPosition(position, QTextCursor.KeepAnchor)
            self.text_edit.setTextCursor(cursor)
            horizontal.setValue(x)
            vertical.setValue(y)

    def _apply_highlight(self, code: str) -> None:
        # [PERF] 高亮结果 memo（_highlight_inner_cached）：虚拟滚动反复重建时
        # 同 (code, lang, style) 直接命中缓存，跳过全量 Pygments highlight。
        inner = _highlight_inner_cached(code, self._lang)
        if inner is None:
            # [T3-A] 降级路径（pygments 不可用/失败/超长块）：setPlainText 替代
            # setHtml——纯文本语义下 HTML 解析层纯开销，字体/底色由 styleSheet
            # 继承，视觉与 escape 后 <pre> 一致。
            self.text_edit.setPlainText(code)
        else:
            size = scale_font_size(13)
            self.text_edit.setHtml(
                f'<pre style="margin:0; white-space:pre; font-family:Consolas;'
                f' font-size:{size}px; line-height:{size * 1.5}px;">'
                f"{inner}</pre>"
            )
        self._sync_code_size()

    def _sync_code_size(self) -> None:
        doc = self.text_edit.document()
        if doc is None:
            self._code_revision = None
            return
        self._code_revision = doc.revision()
        # 首帧也以样式表指定的等宽字体测量，避免首次追加时行号栏突然变宽或变窄。
        self._line_numbers.ensurePolished()
        width = self._line_numbers.fontMetrics().horizontalAdvance(str(doc.blockCount())) + 13
        self._line_numbers.setFixedWidth(max(45, width))
        self._line_numbers.update()
        self._height_timer.start()

    def update_content(self, b: Dict[str, Any]) -> None:
        """流式原地更新（不重建控件）。签名统一接收 block dict。"""
        code = b.get("code") or ""
        lang = b.get("lang") or ""
        previous = self._raw_code
        # 已走纯文本路径的长代码只排版新增段。跨高亮阈值、替换、外部编辑或 CRLF
        # 恰好被拆到两批时按整段重建，保留原来的换行归一化和高亮结果。
        if (
            len(previous) > _QT_CODE_HIGHLIGHT_MAX_CHARS
            and lang == self._lang
            and code.startswith(previous)
            and not (previous.endswith("\r") and code.startswith("\n", len(previous)))
            and (doc := self.text_edit.document()) is not None
            and doc.revision() == self._code_revision
        ):
            if len(code) > len(previous):
                self._raw_code = code
                cursor = QTextCursor(doc)
                cursor.movePosition(QTextCursor.End)
                cursor.insertText(code[len(previous) :])
                doc.setModified(False)
                self._sync_code_size()
            return
        self._raw_code = code
        self._lang = lang
        self._lang_label.setText(self._lang or "Plain Text")
        self._apply_highlight(code)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        # 正文不自动折行。仅外层高度变化时，重复测量会在分片布局中反复排队。
        if event.oldSize().width() != event.size().width():
            self._height_timer.start()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._height_timer.start()

    def _update_height(self) -> None:
        bar = self.text_edit.horizontalScrollBar()
        scrollbar_height = bar.sizeHint().height() if bar.maximum() > 0 else 0
        height = min(math.ceil(self.text_edit.document().size().height()) + scrollbar_height, _BODY_MAX_HEIGHT)
        if self.text_edit.minimumHeight() != height:
            self.text_edit.setFixedHeight(height)

    def _copy_code(self) -> None:
        QApplication.clipboard().setText(self._raw_code)


class _CollapsibleHeightAnimMixin:
    """折叠卡高度展开/收起动画共用逻辑（ThinkCard / ToolCardWidget）。

    约定宿主已具备：_expanded/_anim 状态与 _body_wrap/_chevron 控件。
    """

    def _toggle_expanded(self) -> None:
        # 两头都从"当前实际渲染高度"起步：展开完成时限高已放开(16777215)，
        # 直接拿 maximumHeight 当起点会导致大半动画时长无视觉变化、末尾骤缩；
        # 展开侧硬编 0 则会在「收起动画中途再点展开」时先跳回 0 再长出来。
        if not self._expanded:
            target = max(_measure_expanded_height(self._body_wrap), 1)
            start = max(self._body_wrap.height(), 0)
            self._expanded = True
        else:
            start = max(self._body_wrap.height(), 1)
            self._body_wrap.setMaximumHeight(start)  # 先钳到实际高度再动画
            target = 0
            self._expanded = False
        self._chevron.setIcon(get_icon("展开" if self._expanded else "chevron-right"))
        if self._anim is not None:
            self._anim.stop()
        if not Animations.motion_enabled():
            # reduced-motion：跳过补间，直接落终值（收尾回调幂等）
            self._body_wrap.setMaximumHeight(_QWIDGETSIZE_MAX if self._expanded else 0)
            self._on_anim_done()
            return
        if self._anim is None:
            self._anim = QPropertyAnimation(self._body_wrap, b"maximumHeight", self)
            self._anim.finished.connect(self._on_anim_done)
        # 时长/曲线按方向分离（走全局 token）：展开 ENTER_MS + EASE_ENTER，
        # 收起 EXIT_MS + EASE_EXIT（OutCubic 在收起的尾段拖尾明显）
        self._anim.setDuration(Animations.ENTER_MS if self._expanded else Animations.EXIT_MS)
        self._anim.setEasingCurve(QEasingCurve(Animations.EASE_ENTER if self._expanded else Animations.EASE_EXIT))
        self._anim.setStartValue(start)
        self._anim.setEndValue(target)
        self._anim.start()

    def _on_anim_done(self) -> None:
        if self._expanded:
            # 展开终点经 heightForWidth 精确测量，放开限高不会二次跳变
            self._body_wrap.setMaximumHeight(_QWIDGETSIZE_MAX)


class ThinkCard(_CollapsibleHeightAnimMixin, QFrame):
    """思考折叠卡：头部(图标+标签+预览+chevron) + 可动画展开的正文区。"""

    def __init__(self, content: str, completed: bool = True, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._expanded = False
        self._anim: Optional[QPropertyAnimation] = None
        self._content = content or ""
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 2, 0, 2)
        root.setSpacing(0)

        header = QPushButton(self)
        header.setCursor(Qt.PointingHandCursor)
        header.setStyleSheet(
            f"QPushButton {{ text-align:left; background:rgba(127,127,127,0.06);"
            f" border:1px solid rgba(127,127,127,0.15); border-radius:8px;"
            f" padding:5px 10px; {get_font_family_css()} }}"
            f"QPushButton:hover {{ background:rgba(127,127,127,0.12); }}"
        )
        hl = QHBoxLayout(header)
        hl.setContentsMargins(2, 0, 6, 0)
        hl.setSpacing(6)
        # 思考过程 qrc svg 图标（QSvgRenderer 直渲，富文本 img 对含弧 SVG 空白），流式态切为 spinner
        self._icon_label = QLabel(header)
        icon_pm = _qrc_icon_pixmap("思考过程", 16)
        self._icon_is_img = icon_pm is not None
        if icon_pm is not None:
            self._icon_label.setPixmap(icon_pm)
        else:
            self._icon_label.setText("💡")
        self._icon_label.setFixedSize(18, 18)
        self._icon_label.setAlignment(Qt.AlignCenter)
        self._spinner: Optional[_ThinkingSpinner] = None
        self._header_layout = hl
        self._title_label = QLabel("深度思考", header)
        self._title_label.setStyleSheet(
            f"{get_font_family_css()} color:{Colors.ASSISTANT_CARD_MUTED};"
            f" font-size:{scale_font_size(13)}px; font-weight:600; background:transparent;"
        )
        self._preview_label = QLabel("", header)
        self._preview_label.setTextFormat(Qt.PlainText)
        self._preview_label.setStyleSheet(
            f"{get_font_family_css()} color:{Colors.ASSISTANT_CARD_MUTED};"
            f" font-size:{scale_font_size(11)}px; background:transparent;"
        )
        self._chevron = IconWidget(get_icon("chevron-right"), header)
        self._chevron.setFixedSize(14, 14)
        for w in (self._icon_label, self._title_label, self._preview_label):
            hl.addWidget(w)
        hl.addStretch()
        hl.addWidget(self._chevron)
        header.clicked.connect(self.toggle)
        root.addWidget(header)

        # 正文包裹层：maximumHeight 动画目标
        self._body_wrap = QFrame(self)
        self._body_wrap.setMaximumHeight(0)
        bw = QVBoxLayout(self._body_wrap)
        bw.setContentsMargins(12, 8, 8, 4)
        self._body_label = QLabel(self._body_wrap)
        self._body_label.setWordWrap(True)
        self._body_label.setTextFormat(Qt.PlainText)
        self._body_label.setStyleSheet(
            f"{get_font_family_css()} color:{Colors.ASSISTANT_CARD_MUTED};"
            f" font-size:{scale_font_size(13)}px; background:transparent;"
        )
        bw.addWidget(self._body_label)
        root.addWidget(self._body_wrap)
        self.apply_streaming(not completed)

    def set_streaming(self) -> None:
        """流式态：单行提示，无折叠。"""
        self.apply_streaming(True)

    def apply_streaming(self, active: bool) -> None:
        """校正流式态标记（reconcile 复用控件时内容指纹不变但状态可能翻转）。"""
        # perf: (#5b) 状态未翻转直接短路：reconcile 流式分支每批重复调用，
        # 跳过重复的 spinner/徽章/标题更新开销；翻转入口（set_streaming /
        # update_content completed 转态）键变化照常执行，视觉零变化
        prev = getattr(self, "_streaming_active", None)
        if prev is active:
            return
        self._streaming_active = active
        if active:
            self._title_label.hide()
            self._refresh_live_preview()
            self._chevron.hide()
            self._icon_label.hide()
            if self._spinner is None:
                self._spinner = _ThinkingSpinner(self._header_layout.parentWidget())
                self._header_layout.insertWidget(0, self._spinner)
            self._spinner.show()
        else:
            self._title_label.show()
            if self._spinner is not None:
                self._spinner.hide()
            self._icon_label.show()
            self._chevron.show()
            self._refresh_title()

    def _refresh_live_preview(self) -> None:
        from .card_render_core import _think_display_text

        text = _think_display_text(self._content, streaming=True)
        self._preview_label.setText(" ".join(text[-160:].split()))

    def _refresh_title(self) -> None:
        """完成态标题/预览：图标标题 + 结论优先预览（与 WebEngine 版一致）。"""
        self._title_label.setText("深度思考")
        try:
            from .card_render_core import _get_think_preview, _think_sections

            sections = _think_sections(self._content)
            self._preview_label.setText(sections[-1][0] if sections else _get_think_preview(self._content))
        except Exception:
            self._preview_label.setText("")

    def _refresh_body(self) -> None:
        from .card_render_core import _think_display_text

        text = _think_display_text(self._content, streaming=self._streaming_active)
        self._body_label.setText(text.replace("```", "").strip())

    def update_content(self, b: Dict[str, Any]) -> None:
        """流式原位更新（不重建控件）：正文文本 + 完成态标题/预览。"""
        self._content = b.get("content") or ""
        if self._expanded:
            self._refresh_body()
        if not b.get("completed", True) and self._streaming_active:
            self._refresh_live_preview()
        else:
            self.apply_streaming(not b.get("completed", True))

    def toggle(self) -> None:
        if not self._expanded:
            self._refresh_body()
        self._toggle_expanded()


class DiffViewWidget(QTextEdit):
    """内嵌 diff 视图：行级 +/- 着色 + hunk/文件头样式（对齐 WebEngine 版 tool-diff-inline）。"""

    _ADD_BG, _ADD_FG = "rgba(63,185,80,0.15)", ("#22863a", "#3fb950")
    _DEL_BG, _DEL_FG = "rgba(248,81,73,0.15)", ("#b31d28", "#f85149")
    AUTO_COLLAPSE_LINES = 10
    MAX_HEIGHT = 320

    def __init__(self, diff_text: str, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setFrameShape(QTextEdit.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setWordWrapMode(QTextOption.NoWrap)
        self.setStyleSheet(
            "QTextEdit { background:rgba(127,127,127,0.06); border:none; border-radius:6px;"
            " font-family:'Consolas',monospace; font-size:"
            f"{scale_font_size(12)}px; }}\n{get_unified_scrollbar_style(6)}"
        )
        self.update_diff(diff_text)

    def update_diff(self, diff_text: str) -> None:
        """原位刷新 diff 内容（流式增量注入复用，不重建控件）。

        共享工具块已有的不可变字符串，重复刷新无需编码或计算摘要。
        等长替换仍逐字比较，主题切换由整卡重建刷新。
        """
        if diff_text == getattr(self, "_diff_sig", None):
            return
        self._diff_sig = diff_text
        light = _is_light_theme()
        rows = []
        for line in diff_text.splitlines():
            esc = _html_mod.escape(line)
            if line.startswith(("+++", "---")):
                rows.append(f'<div style="font-weight:700; color:{Colors.ASSISTANT_CARD_MUTED};">{esc}</div>')
            elif line.startswith("@@"):
                rows.append(f'<div style="color:#539bf5;">{esc}</div>')
            elif line.startswith("+"):
                fg = self._ADD_FG[0] if light else self._ADD_FG[1]
                rows.append(f'<div style="background:{self._ADD_BG}; color:{fg};">{esc}</div>')
            elif line.startswith("-"):
                fg = self._DEL_FG[0] if light else self._DEL_FG[1]
                rows.append(f'<div style="background:{self._DEL_BG}; color:{fg};">{esc}</div>')
            else:
                rows.append(f"<div>{esc or '&nbsp;'}</div>")
        self.setHtml(
            f"<div style=\"white-space:pre-wrap; font-family:'Consolas',monospace; line-height:1.5;\">{''.join(rows)}</div>"
        )
        line_count = len(rows)
        if line_count > self.AUTO_COLLAPSE_LINES:
            self.setFixedHeight(self.MAX_HEIGHT)
        else:
            # 行数估算高度：setHtml 后立即取 document().size() 会得到未完成布局的偏小值
            line_h = scale_font_size(12) * 1.55
            self.setFixedHeight(min(int(line_count * line_h) + 16, self.MAX_HEIGHT))


def _unified_table_html(block: Dict[str, Any]) -> str:
    """参数+结果合并两列表格（对齐 WebEngine 版 _format_unified_table 语义）。"""
    muted = Colors.ASSISTANT_CARD_MUTED
    text = Colors.ASSISTANT_CARD_TEXT
    rows = []
    try:
        args = json.loads(block.get("args_raw") or "{}")
        if not isinstance(args, dict):
            args = {}
    except Exception:
        args = {}
    for k, v in args.items():
        v_str = _html_mod.escape(_truncate_val(v))
        rows.append(
            f'<tr><td style="color:{muted}; padding-right:10px; vertical-align:top;">{_html_mod.escape(str(k))}</td>'
            f'<td style="color:{text};">{v_str}</td></tr>'
        )
    result_text = (block.get("result") or "").strip()
    if result_text:
        rows.append(
            f'<tr><td style="color:{muted}; padding-right:10px; vertical-align:top;">result</td>'
            f'<td style="color:{text};">{_html_mod.escape(result_text[:400])}</td></tr>'
        )
    if not rows:
        return ""
    return '<table border="1" cellspacing="0" cellpadding="4" width="100%">' + "".join(rows) + "</table>"


def _truncate_val(v: Any, max_len: int = 80) -> str:
    if isinstance(v, (dict, list)):
        s = json.dumps(v, ensure_ascii=False)
    else:
        s = str(v)
    s = s.replace("\n", "\\n")
    return s[:max_len] + "..." if len(s) > max_len else s


def _tool_icon_pixmap(tool_name: str, args_raw: str, size: int = 16) -> Optional[QPixmap]:
    """工具自定义图标 pixmap（对齐 WebEngine 版 _get_tool_icon_name + qrc 机制）。

    返回 QPixmap；查不到时返回 None（调用方回退 ⚙ emoji）。
    """
    if not _HAS_QRC_ICONS or not _HAS_QT_SVG:
        return None
    try:
        from ..dependencies import tools_tool_metadata
        from .render_helpers import _get_tool_icon_name, _qrc_icon_exists, get_tool_qrc_prefix

        args: Dict[str, Any] = {}
        try:
            parsed = json.loads(args_raw or "{}")
            if isinstance(parsed, dict):
                args = parsed
        except Exception:
            pass
        icon_name = _get_tool_icon_name(tool_name, args)
        prefix = get_tool_qrc_prefix()
        if not _qrc_icon_exists(prefix, icon_name):
            icon_name = tools_tool_metadata.DEFAULT_FALLBACK_ICON
        return _qrc_icon_pixmap(icon_name, size)
    except Exception:
        return None


def _format_args_preview_safe(args_raw: str, max_len: int = 80) -> str:
    """参数单行预览 `k=v; k2=v2`（复用 render_helpers._format_args_preview）。"""
    try:
        from .render_helpers import _format_args_preview

        args = json.loads(args_raw or "{}")
        if not isinstance(args, dict):
            return ""
        return _format_args_preview(args, max_len)
    except Exception:
        return ""


class _ToolSweepLabel(QLabel):
    """扫光仅改变预览字形，用一次性定时器跳过两轮之间的静止期。"""

    def __init__(self, parent, *, sweep=True, after=None):
        super().__init__(parent)
        self._active = False
        self._sweep_enabled = sweep
        self._after = after
        if after is not None:
            after._entry.finished.connect(lambda: self.set_active(self._active))
        self._entered = False
        self._entry = QVariantAnimation(self)
        self._entry.setStartValue(0.0)
        self._entry.setEndValue(1.0)
        self._entry.valueChanged.connect(lambda _: self.update())
        self._sweep = QVariantAnimation(self)
        self._sweep.setDuration(TOOL_SWEEP_MS)
        self._sweep.setStartValue(0.0)
        self._sweep.setEndValue(1.0)
        self._sweep.valueChanged.connect(lambda _phase: self.update())
        self._pause = QTimer(self)
        self._pause.setSingleShot(True)
        self._pause.timeout.connect(self._start_sweep)
        self._sweep.finished.connect(self._after_sweep)

    def _start_sweep(self):
        if self._active and self.isVisible() and Animations.motion_enabled():
            self._sweep.start()

    def _after_sweep(self):
        self.update()
        self._pause.start(TOOL_SWEEP_PERIOD_MS - TOOL_SWEEP_MS)

    def _waiting_for_predecessor(self):
        return self._after is not None and (not self._after._entered or self._after._entry.state())

    def set_active(self, active):
        self._active = active
        if active and self.isVisible() and Animations.motion_enabled():
            if self._waiting_for_predecessor():
                self.update()
                return
            if not self._entered and self.text():
                self._entered = True
                self._steps, duration = tool_entry_timing(self.text())
                self._entry.setDuration(duration)
                self._entry.start()
            if self._sweep_enabled and not self._sweep.state() and not self._pause.isActive():
                self._pause.start(TOOL_SWEEP_DELAY_MS)
        else:
            self._entry.stop()
            self._pause.stop()
            self._sweep.stop()
            self.update()

    def restart_entry(self):
        self._entry.stop()
        self._entered = False
        self.set_active(self._active)

    def showEvent(self, event):
        super().showEvent(event)
        self.set_active(self._active)

    def hideEvent(self, event):
        self._entry.stop()
        self._pause.stop()
        self._sweep.stop()
        super().hideEvent(event)

    def paintEvent(self, event):
        # 富文本（含点击链接）交给 QLabel 原生绘制：自绘路径会用 self.text()
        # 当纯文本 drawText，把 <a href="preview"> 源码画到脸上。
        if self.textFormat() == Qt.RichText:
            super().paintEvent(event)
            return
        if self._active and self._waiting_for_predecessor() and Animations.motion_enabled():
            return
        if not self._entry.state() and not self._pause.isActive() and not self._sweep.state():
            super().paintEvent(event)
            return
        rect = self.contentsRect()
        width = min(rect.width(), self.fontMetrics().horizontalAdvance(self.text()))
        if width <= 0:
            return
        base = self.palette().color(self.foregroundRole())
        if self._sweep_enabled:
            base.setAlphaF(base.alphaF() * 0.65)
        painter = QPainter(self)
        if self._entry.state():
            visible = int(self._entry.currentValue() * self._steps) / self._steps
            painter.setClipRect(rect.left(), rect.top(), round(width * visible), rect.height())
        painter.setPen(base)
        if self._sweep.state():
            left = rect.left() + width * (-0.5 + 1.75 * self._sweep.currentValue())
            gradient = QLinearGradient(left, 0, left + width / 2, 0)
            ink = QColor(Colors.TEXT_PRIMARY)
            if not ink.isValid():
                ink = self.palette().color(self.foregroundRole())

            def tint(accent, weight):
                rgb = QColor(accent).getRgbF()[:3]
                return QColor.fromRgbF(*(a * weight + b * (1 - weight) for a, b in zip(rgb, ink.getRgbF()[:3])))

            violet = tint(TOOL_SWEEP_VIOLET, 0.72)
            cyan = tint(TOOL_SWEEP_CYAN, 0.72)
            core = tint(TOOL_SWEEP_CYAN, 0.14)
            for stop, color in ((0, base), (0.22, violet), (0.48, cyan), (0.60, core), (0.68, cyan), (0.85, base)):
                gradient.setColorAt(stop, color)
            gradient.setColorAt(1, base)
            painter.setPen(QPen(QBrush(gradient), 1))
        painter.drawText(rect, int(self.alignment()) | int(Qt.TextSingleLine), self.text())


class ToolProgressRow(QFrame):
    """与网页共用工具名称、文件预览和进度徽标，参数流期间原位更新。"""

    def __init__(self, block: Dict[str, Any], parent: Optional[QWidget] = None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 4, 10, 4)
        layout.setSpacing(6)
        self._icon = QLabel(self)
        self._icon.setFixedSize(18, 18)
        self._name = _ToolSweepLabel(self, sweep=False)
        self._name.setTextFormat(Qt.PlainText)
        self._preview = _ToolSweepLabel(self, after=self._name)
        self._preview.setTextFormat(Qt.PlainText)
        self._preview.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._count = _ToolSweepLabel(self, sweep=False, after=self._preview)
        self._badge = QLabel(self)
        layout.addWidget(self._icon)
        layout.addWidget(self._name)
        layout.addWidget(self._preview, 1)
        layout.addWidget(self._count)
        layout.addWidget(self._badge)
        self.elapsed = QLabel(self)
        self.elapsed.hide()
        layout.addWidget(self.elapsed)
        self._awaiting_args = False
        self.update_content(block)
        self.set_active(True)

    def set_active(self, active):
        self._name.set_active(active)
        self._preview.set_active(active)
        self._count.set_active(active)

    def update_content(self, block: Dict[str, Any]) -> None:
        if getattr(self, "call_id", None) != block.get("tool_call_id"):
            self.elapsed.hide()
        self.call_id = block.get("tool_call_id")
        name = block["name"]
        icon = _tool_icon_pixmap(name, "")
        if icon is not None:
            self._icon.setPixmap(icon)
        else:
            self._icon.setPixmap(get_icon("工具").pixmap(16, 16))
        self._name.setText(_tool_cn_name_safe(name) or name)
        font = get_font_family_css()
        set_style_sheet_if_changed(
            self._name, f"{font} color:{_tool_title_color(name)}; font-size:{scale_font_size(13)}px; font-weight:500;"
        )
        set_style_sheet_if_changed(
            self._preview, f"{font} color:{_qt_theme()['text_secondary']}; font-size:{scale_font_size(11)}px;"
        )
        preview = block["preview"] or "准备中..."
        awaiting_args = _tool_preview_is_placeholder(name, preview, block["char_count"])
        changed = preview != self._preview.text()
        self._preview.setText(preview)
        if self._awaiting_args and not awaiting_args and changed:
            self._preview.restart_entry()
            self._count.restart_entry()
        self._awaiting_args = awaiting_args
        self._preview.setToolTip(f"<qt>{_html_mod.escape(preview)}</qt>")
        count = block["char_count"] if not block["completed"] and not (block["add_lines"] or block["del_lines"]) else 0
        set_style_sheet_if_changed(self._count, f"{font} color:{Colors.TEXT_PRIMARY}; font-size:{scale_font_size(10)}px;")
        self._count.setText(f"({count}字符)" if count else "")
        self._count.setVisible(bool(count))
        badge = "" if block["completed"] else _format_tool_progress_badge(0, block["add_lines"], block["del_lines"])
        self._badge.setText(badge)
        self._badge.setVisible(bool(badge))



def _view_block(block, view):
    if not view or block["type"] != "tool":
        return block
    return dict(block, view=view, _fp=(_block_key(block), view))


class ToolResultWidget(QFrame):
    def __init__(self, block):
        super().__init__()
        from ..contracts.tool_result_view import Image

        view = block["view"]
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 4, 8, 4)
        layout.setSpacing(5)
        if view.header:
            row = QHBoxLayout()
            icon = QLabel()
            pm = _tool_icon_pixmap(block["name"], block["args_raw"])
            if pm is not None:
                icon.setPixmap(pm)
            row.addWidget(icon)
            title = QLabel()
            title.setTextFormat(Qt.PlainText)
            title.setText(block["cn_name"] + ("  ✓  " if block["success"] else "  ✗  ") + _tool_path_from_block(block))
            title.setWordWrap(True)
            row.addWidget(title, 1)
            layout.addLayout(row)
        for item in view.items:
            if isinstance(item, Image):
                self._add_image(layout, item)
            else:
                label = QLabel()
                label.setTextFormat(Qt.PlainText)
                label.setText(item.text)
                label.setWordWrap(True)
                if item.muted:
                    label.setStyleSheet(f"font-size:{scale_font_size(11)}px;color:{Colors.ASSISTANT_CARD_MUTED};")
                layout.addWidget(label)

    def _add_image(self, layout, item):
        from PyQt5.QtGui import QIcon, QImageReader
        from PyQt5.QtWidgets import QShortcut

        path = item.path
        reader = QImageReader(path)
        size = reader.size()
        if size.isEmpty():
            return
        reader.setScaledSize(size.scaled(size.boundedTo(QSize(item.width, item.height)), Qt.KeepAspectRatio))
        pixmap = QPixmap.fromImage(reader.read())
        if pixmap.isNull():
            return
        button = QPushButton(self)
        button.setToolTip("预览原图")
        button.setAccessibleName("预览原图")
        button.setCursor(Qt.PointingHandCursor)
        button.setIcon(QIcon(pixmap))
        button.setIconSize(pixmap.size())
        button.setFixedSize(pixmap.size() + QSize(4, 4))
        button.setStyleSheet("QPushButton {border:1px solid transparent; padding:0; border-radius:6px;}"
                             "QPushButton:hover,QPushButton:focus {border-color:palette(highlight);}")
        button.clicked.connect(lambda: self._preview(path))
        QShortcut(Qt.Key_Return, button, button.click, context=Qt.WidgetShortcut)
        layout.addWidget(button, 0, Qt.AlignLeft)

    def _preview(self, path):
        from .card_viewers import _show_image_preview

        pixmap = QPixmap(path)
        if not pixmap.isNull():
            _show_image_preview(pixmap, parent=self.window(), gallery_source=path)


class ToolCardWidget(_CollapsibleHeightAnimMixin, QFrame):
    """工具调用卡：头部(名称+状态徽章+chevron)，展开显示 args/result。"""

    def __init__(self, block: Dict[str, Any], parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._expanded = False
        self._anim: Optional[QPropertyAnimation] = None
        self._block = block
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 2, 0, 2)
        root.setSpacing(0)

        header = QPushButton(self)
        header.setCursor(Qt.PointingHandCursor)
        header.setStyleSheet(
            f"QPushButton {{ text-align:left; background:rgba(127,127,127,0.05);"
            f" border:none; border-radius:6px; padding:5px 10px; {get_font_family_css()} }}"
            f"QPushButton:hover {{ background:rgba(127,127,127,0.10); }}"
        )
        hl = QHBoxLayout(header)
        hl.setContentsMargins(2, 0, 6, 0)
        # 工具自定义图标（registry/qrc 驱动，QSvgRenderer 直渲，对齐 WebEngine 版），失败回退系统工具图标
        gear = QLabel(header)
        self._icon_pm = _tool_icon_pixmap(block.get("name") or "", block.get("args_raw") or "")
        if self._icon_pm is not None:
            gear.setPixmap(self._icon_pm)
        else:
            gear.setPixmap(get_icon("工具").pixmap(16, 16))
        self._icon_is_pixmap = self._icon_pm is not None  # 兼容 update_content 判断（语义：img 可用）
        gear.setFixedSize(18, 18)
        gear.setAlignment(Qt.AlignCenter)
        self._gear_label = gear
        self._name_label = QLabel(block.get("cn_name") or block.get("name") or "工具调用", header)
        # 标题色走主题 token（MCP 蓝 / 子智能体紫 / 普通工具黄）
        self._name_label.setStyleSheet(
            f"{get_font_family_css()} color:{_tool_title_color(block.get('name') or '')};"
            f" font-size:{_CODE_FONT_SIZE}px; font-weight:600; background:transparent;"
        )
        # 参数单行预览（对齐 WebEngine 版 _format_args_preview：k=v; k2=v2 截断）
        self._preview_label = _ToolSweepLabel(header)
        self._preview_label.setTextFormat(Qt.PlainText)
        self._preview_label.setStyleSheet(
            f"{get_font_family_css()} color:{Colors.ASSISTANT_CARD_MUTED};"
            f" font-size:{scale_font_size(11)}px; background:transparent;"
        )
        self._status_label = QLabel(header)
        self._status_label.setStyleSheet(f"font-size:{scale_font_size(11)}px; background:transparent;")
        # 差异统计胶囊（+N/-N，对齐 WebEngine 版 tool-diff-stats）
        self._diff_stats_label = QLabel("", header)
        self._diff_stats_label.setStyleSheet(
            f"QLabel {{ font-size:{scale_font_size(11)}px; font-weight:600;"
            f" background:rgba(127,127,127,0.10); border-radius:8px; padding:1px 7px; }}"
        )
        self._name_label.setTextFormat(Qt.PlainText)
        self._name_label.linkActivated.connect(self._open_preview)
        self._preview_label.linkActivated.connect(self._open_preview)
        self._chevron = IconWidget(get_icon("chevron-right"), header)
        self._chevron.setFixedSize(14, 14)
        self._name_label.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Preferred)
        self._preview_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        hl.addWidget(gear)
        hl.addWidget(self._name_label)
        hl.addWidget(self._preview_label, 1)
        hl.addWidget(self._status_label)
        self._apply_title(block)
        self._update_diff_stats()
        # 参数预览占余宽，徽章保持可见。
        hl.addWidget(self._diff_stats_label)
        hl.addWidget(self._chevron)
        header.clicked.connect(self.toggle)
        root.addWidget(header)

        # 展开区：diff 优先 → 参数+结果表格 → args JSON → 纯 result 文本（对齐 WebEngine 版分支）
        self._body_wrap = QFrame(self)
        self._body_wrap.setMaximumHeight(0)
        self._body_lay = QVBoxLayout(self._body_wrap)
        self._body_lay.setContentsMargins(20, 4, 8, 6)
        self._body_lay.setSpacing(6)
        self._body_kind = None  # 首次展开时再构建表格或差异视图。
        root.addWidget(self._body_wrap)

        self._apply_status()

    def _build_body(self, block: Dict[str, Any], table_html: Optional[str] = None) -> None:
        """构建展开区内容（__init__ 与 update_content 共用）。"""
        bw = self._body_lay
        while bw.count():
            item = bw.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.deleteLater()
        self._body_kind = ""
        self._body_label_ref: Optional[QLabel] = None
        muted = Colors.ASSISTANT_CARD_MUTED
        diff_text = block.get("diff") or ""
        result_text = (block.get("result") or "").strip()
        if table_html is None:
            table_html = "" if diff_text else _unified_table_html(block)
        if diff_text:
            diff_view = DiffViewWidget(diff_text, self._body_wrap)
            bw.addWidget(diff_view)
            self._body_kind, self._body_label_ref = "diff", diff_view
        elif table_html:
            table_label = QLabel(table_html, self._body_wrap)
            table_label.setWordWrap(True)
            table_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
            table_label.setStyleSheet(
                f"QLabel {{ {get_font_family_css()} font-size:{scale_font_size(12)}px;"
                f" background:rgba(127,127,127,0.05); border-radius:6px; padding:4px 6px; }}"
            )
            table_label.setMaximumHeight(240)
            bw.addWidget(table_label)
            self._body_kind, self._body_label_ref = "table", table_label
        else:
            args_raw = block.get("args_raw") or ""
            if args_raw:
                args_label = QLabel(self._pretty_args(args_raw), self._body_wrap)
                args_label.setWordWrap(True)
                args_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
                args_label.setStyleSheet(
                    f"QLabel {{ font-family:'Consolas',monospace; font-size:{scale_font_size(12)}px;"
                    f" color:{muted}; background:rgba(127,127,127,0.07); border-radius:6px; padding:6px 8px; }}"
                )
                args_label.setMaximumHeight(160)
                bw.addWidget(args_label)
                self._body_kind, self._body_label_ref = "args", args_label
        # 纯 result 文本：仅当未被表格/diff 覆盖时显示（避免重复）
        if result_text and not diff_text and not table_html:
            result_label = QLabel(_html_mod.escape(result_text), self._body_wrap)
            result_label.setWordWrap(True)
            result_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
            result_label.setStyleSheet(
                f"QLabel {{ {get_font_family_css()} font-size:{scale_font_size(12)}px;"
                f" color:{muted}; background:transparent; }}"
            )
            result_label.setMaximumHeight(220)
            bw.addWidget(result_label)
            if self._body_kind == "":
                self._body_kind, self._body_label_ref = "result", result_label

    def _apply_title(self, block: Dict[str, Any]) -> None:
        """标题位：有 description 就显它（不截断，宁可右侧路径让位），右侧继续显文件路径；
        无 description 维持「工具名 + 参数预览」。对齐 WebEngine 版 render_tool_block。

        插件声明 metadata["preview_target"] 时点击标记打在右侧**预览文字**上：
        标题说的是「做了什么」，预览才是目标对象本身（URL / 文件 / 任务号）。
        """
        from ..dependencies import tools_registry

        name = block.get("name") or ""
        # 预览插件可修改嵌套参数，单独解析它的入参，标题与路径共享另一份。
        target = tools_registry().preview_target(name, _tool_args_from_block(block), block.get("result")) or ""
        self._preview_target = target
        args = _tool_args_from_block(block)
        desc = str(args.get("description") or "").strip()
        title = desc or block.get("cn_name") or name or "工具调用"
        self._name_label.setTextFormat(Qt.PlainText)
        self._name_label.setText(title)
        if desc:
            # 不截断：宁可右侧路径被挤掉，也要把左侧意图说明完整摆出来
            self._preview_label.setVisible(True)
            self._set_preview(_tool_path_from_args(args), target)
            return
        self._preview_label.setVisible(True)
        from .render_helpers import _format_natural_preview

        natural = _format_natural_preview(name, args)
        preview = natural.removeprefix(title).lstrip() if natural else ""
        self._set_preview(
            preview or _format_args_preview_safe(block.get("args_raw") or ""), target
        )

    def _set_preview(self, text: str, target: str = "") -> None:
        """右侧预览文字：插件给了点击目标就整段包成链接（点击 → open_preview）。
        无目标时退回纯文本交互态，与改动前完全一致。
        """
        if target:
            # 与网页卡片一致，说明占据标题时也能打开无路径的插件目标。
            if not text.strip():
                text = "查看详情"
            self._preview_label.setTextFormat(Qt.RichText)
            self._preview_label.setTextInteractionFlags(Qt.LinksAccessibleByMouse)
            self._preview_label.setText(
                f'<a href="preview" style="color:{Colors.ASSISTANT_CARD_MUTED};'
                f'text-decoration:none;">{_html_mod.escape(text)}</a>'
            )
            return
        self._preview_label.setTextFormat(Qt.PlainText)
        self._preview_label.setText(text)

    def _open_preview(self, _link):
        from ..dependencies import tools_registry

        if self._preview_target:
            tools_registry().open_preview(self._block["name"], self._preview_target)

    def update_content(self, b: Dict[str, Any]) -> None:
        """流式原位更新：头部预览/徽章/diff 统计 + body 分支原位或重建（不重建卡片，
        保留用户展开态与动画）。"""
        old = self._block
        self._block = b
        self._apply_title(b)
        new_icon_pm = _tool_icon_pixmap(b.get("name") or "", b.get("args_raw") or "")
        if self._icon_is_pixmap and new_icon_pm is not None:
            self._gear_label.setPixmap(new_icon_pm)
        self._update_diff_stats()
        if self._body_kind is None:
            self._apply_status()
            return
        new_kind = "diff" if (b.get("diff") or "") else ""
        table_html = ""
        if not new_kind:
            has_result = bool((b.get("result") or "").strip())
            table_html = _unified_table_html(b)
            if table_html:
                new_kind = "table"
            elif (b.get("args_raw") or "") and not has_result:
                new_kind = "args"
            elif has_result:
                new_kind = "result"
            else:
                new_kind = "args"
        if old is b or new_kind == getattr(self, "_body_kind", ""):
            # 同分支：原位刷新文本
            ref = self._body_label_ref
            if ref is None:
                pass
            elif new_kind == "diff":
                ref.update_diff(b.get("diff") or "")
            elif new_kind == "table":
                ref.setText(table_html)
            elif new_kind == "result":
                ref.setText(_html_mod.escape((b.get("result") or "").strip()))
            else:
                ref.setText(self._pretty_args(b.get("args_raw") or ""))
        else:
            # 分支迁移（如 args → table/result）：重建 body 子树
            self._build_body(b, table_html)
        self._apply_status()

    def _update_diff_stats(self) -> None:
        """从 diff 文本统计 +/- 行数（排除 +++/--- 文件头），更新头部胶囊。"""
        diff_text = self._block.get("diff") or ""
        if not diff_text:
            self._diff_stats_label.hide()
            return
        from .render_helpers import _diff_counts, _normalize_diff_lines

        added, deleted = _diff_counts(_normalize_diff_lines(diff_text, counts_only=True))
        if not added and not deleted:
            self._diff_stats_label.hide()
            return
        self._diff_stats_label.setText(
            f"<span style='color:#39d353;'>+{added}</span>"
            "<span style='color:rgba(127,127,127,0.6);'>/</span>"
            f"<span style='color:#f85149;'>-{deleted}</span>"
        )
        self._diff_stats_label.show()

    @staticmethod
    def _pretty_args(raw: str) -> str:
        try:
            return json.dumps(json.loads(raw), ensure_ascii=False, indent=2)
        except Exception:
            return raw

    def _apply_status(self) -> None:
        b = self._block
        self._preview_label.set_active(not b.get("closed"))
        if not b.get("closed"):
            self._status_label.setText("<span style='color:#f59e0b;font-weight:600;'>运行中</span>")
            if not self._expanded:
                self.toggle()
        elif b.get("success"):
            self._status_label.setText("<span style='color:#3fb950;font-weight:700;'>✓</span>")
        else:
            self._status_label.setText("<span style='color:#ff7b72;font-weight:700;'>✗ 失败</span>")

    def set_streaming(self) -> None:
        self.apply_streaming(True)

    def apply_streaming(self, active: bool) -> None:
        """校正运行态：未闭合→运行中；闭合→按 success 显示徽章（幂等）。"""
        b = self._block
        # perf: (#5b) 状态键未翻转直接短路：reconcile 流式分支（:2217/:2219）
        # 每批重复调用，跳过重复徽章/spinner 开销；键含 _expanded——用户手动
        # 折叠/展开后强制恢复原行为（运行中自动展开），视觉零变化
        state = (active, bool(b.get("closed")), bool(b.get("success")), self._expanded)
        prev = getattr(self, "_stream_state", None)
        if prev == state:
            return
        self._stream_state = state
        self._preview_label.set_active(active and not b.get("closed"))
        if active and not b.get("closed"):
            self._status_label.setText("<span style='color:#f59e0b;font-weight:600;'>运行中</span>")
            if not self._expanded:
                self.toggle()
        else:
            self._status_label.setText(
                "<span style='color:#3fb950;font-weight:700;'>✓</span>"
                if b.get("success")
                else "<span style='color:#ff7b72;font-weight:700;'>✗ 失败</span>"
            )

    def toggle(self) -> None:
        if not self._expanded and self._body_kind is None:
            self._build_body(self._block)
        self._toggle_expanded()


# ── 「工具与思考」分区 + 任务列表面板 ─────────────────────────────
class _SeparatorRow(QFrame):
    """可点击折叠的分隔条（对照 WebEngine 版 #tool-separator：左对齐进程条）。

    形态与 web 版一致：chevron + 图标 + 标题左对齐 + 计数药丸，无两侧横线；
    分区感由下方内容的左侧竖线承担（见 ToolSectionWidget）。
    """

    clicked = pyqtSignal()

    def __init__(self, text: str, parent: Optional[QWidget] = None, icon_name: Optional[str] = None):
        super().__init__(parent)
        self.setCursor(Qt.PointingHandCursor)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(2, 4, 8, 4)
        lay.setSpacing(6)

        self._chevron = IconWidget(get_icon("展开"), self)
        self._chevron.setFixedSize(14, 14)
        label = QLabel(text, self)
        label.setStyleSheet(
            f"{get_font_family_css()} color:{Colors.ASSISTANT_CARD_MUTED};"
            f" font-size:{scale_font_size(12)}px; font-weight:600; background:transparent;"
        )
        self._icon_label = QLabel(self)
        icon_pm = _qrc_icon_pixmap(icon_name, 14) if icon_name else None
        if icon_pm is not None:
            self._icon_label.setPixmap(icon_pm)
        else:
            self._icon_label.setText("•" if icon_name else "")
        self._icon_label.setFixedSize(16, 16)
        self._icon_label.setAlignment(Qt.AlignCenter)
        self._icon_label.setStyleSheet("background:transparent;")
        self._extra = QLabel("", self)  # 计数药丸（对齐 web 版 .ts-count）
        self._extra.setStyleSheet(
            f"{get_font_family_css()} color:{Colors.ASSISTANT_CARD_MUTED};"
            f" font-size:{scale_font_size(10)}px; font-weight:600;"
            " background:rgba(127,127,127,0.11); border-radius:7px; padding:0 6px;"
        )
        for w in (self._chevron, self._icon_label, label, self._extra):
            lay.addWidget(w)
        lay.addStretch(1)
        self.setStyleSheet(
            "_SeparatorRow { background:transparent; border-radius:7px; }"
            "_SeparatorRow:hover { background:rgba(127,127,127,0.10); }"
        )

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self.clicked.emit()
        super().mousePressEvent(event)

    def set_collapsed(self, collapsed: bool) -> None:
        self._chevron.setIcon(get_icon("chevron-right" if collapsed else "展开"))

    def set_extra(self, text: str) -> None:
        self._extra.setText(text)


def _slot_items(blocks: List[Dict[str, Any]]) -> List[Tuple[str, Dict[str, Any]]]:
    """块列表 → [(slot, block)]。slot = 类型#同类序号：跨 reconcile 稳定的位置标识。"""
    counters: Dict[str, int] = {}
    out: List[Tuple[str, Dict[str, Any]]] = []
    for b in blocks:
        t = b["type"]
        if t == "tool_streaming":
            out.append((f"progress#{b['tool_call_id']}", b))
            continue
        seq = counters.get(t, 0)
        counters[t] = seq + 1
        out.append((f"{t}#{seq}", b))
    return out


def reconcile_widgets(
    layout: QVBoxLayout,
    widgets: List[QWidget],
    keys: List[Tuple[str, str]],
    items: List[Tuple[str, Dict[str, Any]]],
    builder,
    streaming: bool,
    waiting_for_tools: bool = False,
) -> Tuple[List[QWidget], List[Tuple[str, str]]]:
    """差量对齐（slot 双轨版）。返回新的 (widgets, keys)。

    keys 元素 = (slot, 内容指纹)：
    - slot（类型+序号）相同 → 复用控件；指纹变了走 widget.update_content 原位更新，
      不重建——流式期间 think/tool 每 chunk 变内容，旧版按纯指纹比较会整卡重建，
      导致展开态复位、折叠动画中断、视觉闪烁。
    - slot 序列分歧 → 只重建分歧点之后的控件。
    """
    common = 0
    while common < len(items) and common < len(keys):
        old_slot, old_fp = keys[common]
        new_slot, b_new = items[common]
        new_fp = b_new.get("_fp") or _block_key(b_new)
        if old_slot != new_slot:
            break  # 结构分歧：从此处开始重建
        if old_fp != new_fp:
            w = widgets[common] if common < len(widgets) else None
            upd = getattr(w, "update_content", None)
            if upd is None or (b_new.get("view") and isinstance(w, ToolCardWidget)):
                break  # 无原位更新能力：退回重建路径
            try:
                upd(b_new)
            except Exception:
                break
            # 原位更新后必须把新指纹写回 keys：控件内容已同步到 b_new，
            # keys 里仍留 old_fp 会让下一帧同内容比较再次假阳性 → 同一块
            # 每帧重复 update_content（实测 code 块重复 pygments+setHtml
            # 占流式 CPU 大头，2026-11-19 #9 cProfile 实证）。
            keys[common] = (new_slot, new_fp)
        common += 1
    progress = {}
    tail = items[common:]
    surviving = {slot for slot, b in tail if b["type"] == "tool_streaming"}
    while len(widgets) > common:
        slot = keys[len(widgets) - 1][0]
        w = widgets.pop()
        layout.removeWidget(w)
        if isinstance(w, ToolProgressRow) and slot in surviving:
            progress[slot] = w
        else:
            w.hide()
            w.deleteLater()
    del keys[common:]
    for slot, b in tail:
        fp = b.get("_fp") or _block_key(b)
        w = progress.pop(slot, None)
        if w is None:
            w = builder(b)
        else:
            w.update_content(b)
        # 布局末尾可能已有弹性空白。正文插在它前面，避免卡片顶部多出留白。
        layout.insertWidget(len(widgets), w)
        widgets.append(w)
        keys.append((slot, fp))
    # 统一校正流式态标记：复用控件的内容指纹不变但闭合状态可能已翻转
    # （think/tool 在流式期间闭合且内容不再变化时，需原地恢复正常态）
    for i, (_, b) in enumerate(items):
        if b["type"] not in ("think", "tool_streaming", "tool"):
            continue
        w = widgets[i]
        if isinstance(w, ThinkCard):
            w.apply_streaming(streaming and not b.get("completed", True))
        elif isinstance(w, ToolProgressRow):
            w.set_active(streaming or waiting_for_tools)
        elif streaming and isinstance(w, ToolCardWidget):
            w.apply_streaming(not b.get("closed", True))
    return widgets, keys


class _ToolActivityScroll(ScrollArea):
    """内容增高时同步更新外层布局所见的自然高度。"""

    def sizeHint(self) -> QSize:  # noqa: N802
        hint = super().sizeHint()
        host = self.widget()
        if host is not None and host.layout() is not None:
            hint.setHeight(host.sizeHint().height() + 2 * self.frameWidth())
        return hint

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        handled = super().eventFilter(obj, event)
        if event.type() == QEvent.LayoutRequest and obj is self.widget():
            self.updateGeometry()
        return handled


class ToolSectionWidget(QWidget):
    """「工具与思考」折叠分区：think/tool 卡统一收纳，分隔条可整体折叠。

    卡片区常驻 QScrollArea：非坞态无限高（不出滚动条），坞态限高 _DOCK_LOG_MAX
    内滚并自动跟随最新条目——复刻 WebEngine 版 #tool-content max-height:264px。
    """

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        # 默认展开（与 WebEngine 版对齐：流式结束后工具区保持展开）
        # 旧值为 True —— 加载即收起，用户每次都要手动点开才能看到工具/思考内容，
        # 与研究 AI 执行过程的场景相悖。改为展开，需要收起时点分隔条即可。
        self._collapsed = False
        self._manual_toggle = False
        self._follow_tail = True
        self._streaming = False
        self._anim: Optional[QPropertyAnimation] = None
        self._keys: List[Tuple[str, str]] = []
        self._widgets: List[QWidget] = []

        root = QVBoxLayout(self)
        # 无外框（对齐 WebEngine 版 #tool-section border:none）：分区感由标题行 +
        # 内容区左侧竖线承担，避免与外层卡片再叠一层圆角边框
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(2)
        self._separator = _SeparatorRow("工具与思考", self, icon_name="工具")
        self._separator.clicked.connect(self.toggle)
        self._separator.set_collapsed(False)  # 默认展开：箭头 ▾，与 _collapsed=False 一致
        root.addWidget(self._separator)

        self._content_wrap = QFrame(self)
        # 默认展开：不限高（0 会让内容区完全不可见）
        self._content_wrap.setMaximumHeight(_QWIDGETSIZE_MAX)
        cv = QVBoxLayout(self._content_wrap)
        cv.setContentsMargins(7, 0, 0, 0)  # 左侧留出竖线位置（对齐 web #tool-content margin-left）
        cv.setSpacing(2)
        # ── 卡片内滚容器：坞态限高的载体 ──
        self._cards_scroll = _ToolActivityScroll(self)
        self._cards_scroll.setWidgetResizable(True)
        install_fast_wheel(self._cards_scroll)
        self._cards_scroll.setFocusPolicy(Qt.NoFocus)
        self._cards_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._cards_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._cards_scroll.setStyleSheet(
            "QScrollArea { background:transparent; border:none;"
            " border-left:2px solid rgba(127,127,127,0.22); }\n" + get_unified_scrollbar_style(6)
        )
        self._cards_host = QWidget()
        self._cards_host.setStyleSheet("background:transparent;")
        self._cards_scroll.setWidget(self._cards_host)
        bar = self._cards_scroll.verticalScrollBar()
        bar.valueChanged.connect(self._track_scroll)
        bar.rangeChanged.connect(self._follow_scroll_range)
        cv.addWidget(self._cards_scroll)
        # cards_layout 挂到 scroll 内部 host 上
        ch = QVBoxLayout(self._cards_host)
        ch.setContentsMargins(11, 1, 4, 1)
        ch.setSpacing(2)
        self._cards_layout = QVBoxLayout()
        self._cards_layout.setContentsMargins(0, 0, 0, 0)
        self._cards_layout.setSpacing(2)
        ch.addLayout(self._cards_layout)
        ch.addStretch(1)
        root.addWidget(self._content_wrap)
        self.hide()

    def reconcile(
        self, items: List[Tuple[str, Dict[str, Any]]], streaming: bool, waiting_for_tools: bool = False
    ) -> None:
        # [T3-A] 空态短路：纯正文流（无 think/tool）每帧 items 与 widgets 双空，
        # 全流程（对齐+计数+可见性）恒等价于空操作，直接跳过——每帧 reconcile
        # 调用 2 次→1 次（触发次数减半口径）。有块后删除到全空不命中本守卫
        #（widgets 非空），删除路径照常清理。
        if not items and not self._widgets:
            return
        self._streaming = streaming
        self._widgets, self._keys = reconcile_widgets(
            self._cards_layout, self._widgets, self._keys, items, self._build, streaming, waiting_for_tools
        )
        # 分项计数（对齐 WebEngine 版 .ts-count）：思考 / 操作 / 失败操作
        think_n = sum(1 for _, b in items if b.get("type") == "think")
        tool_items = [b for _, b in items if b["type"] in ("tool", "tool_streaming")]
        fail_n = sum(1 for b in tool_items if b.get("success") is False)
        parts = []
        if think_n:
            parts.append(f"{think_n} 次思考")
        if tool_items:
            parts.append(f"{len(tool_items)} 次操作")
        if fail_n:
            parts.append(f"{fail_n} 次失败操作")
        self._separator.set_extra(" · ".join(parts))
        if not self._collapsed and not self._content_wrap.isVisible():
            self._apply_expand_state()
        self.setVisible(bool(items))

    def _track_scroll(self, value: int) -> None:
        self._follow_tail = self._cards_scroll.verticalScrollBar().maximum() - value <= 2

    def _follow_scroll_range(self, _low: int, high: int) -> None:
        if self._streaming and self._follow_tail:
            self._cards_scroll.verticalScrollBar().setValue(high)

    @staticmethod
    def _build(b: Dict[str, Any]) -> QWidget:
        if b["type"] == "think":
            return ThinkCard(b["content"], b["completed"])
        if b["type"] == "tool_streaming":
            return ToolProgressRow(b)
        return ToolResultWidget(b) if b.get("view") else ToolCardWidget(b)

    # ── 坞态接口（对齐 WebEngine 版 body.streaming-dock） ──
    def set_dock_active(self, active: bool) -> None:
        """生成时展开并限制内滚高度，退出时收起整个分区。"""
        self._cards_scroll.setMaximumHeight(_DOCK_LOG_MAX if active else _QWIDGETSIZE_MAX)
        if active:
            self._manual_toggle = False
            self._follow_tail = True
        if not self._manual_toggle and self._collapsed == active:
            self._set_collapsed_instant(not active)

    def _set_collapsed_instant(self, collapsed: bool) -> None:
        """无动画切换折叠态（坞态进出用，避免与限高变化叠加抖动）。"""
        if self._anim is not None:
            self._anim.stop()
        self._collapsed = collapsed
        self._separator.set_collapsed(collapsed)
        self._content_wrap.setMaximumHeight(0 if collapsed else _QWIDGETSIZE_MAX)
        self._apply_expand_state()

    def _apply_expand_state(self) -> None:
        """按折叠状态显隐内容区（收起时隐藏，展开时显示）。"""
        self._content_wrap.setVisible(not self._collapsed)

    def toggle(self) -> None:
        self._manual_toggle = True
        if self._anim is not None:
            self._anim.stop()
        if not self._collapsed:
            start = max(self._content_wrap.height(), 1)
            self._content_wrap.setMaximumHeight(start)
            target = 0
            self._collapsed = True
        else:
            self._content_wrap.setVisible(True)
            target = max(_measure_expanded_height(self._content_wrap), 1)
            # 展开也从当前高度续接：收起动画中途再点展开时不会先跳回 0
            start = max(self._content_wrap.height(), 0)
            self._collapsed = False
        self._separator.set_collapsed(self._collapsed)
        if not Animations.motion_enabled():
            # reduced-motion：跳过补间，直接落终值（收尾回调幂等）
            self._content_wrap.setMaximumHeight(0 if self._collapsed else _QWIDGETSIZE_MAX)
            self._on_done()
            return
        if self._anim is None:
            self._anim = QPropertyAnimation(self._content_wrap, b"maximumHeight", self)
            self._anim.finished.connect(self._on_done)
        # 时长/曲线按方向分离（走全局 token）
        self._anim.setDuration(Animations.EXIT_MS if self._collapsed else Animations.ENTER_MS)
        self._anim.setEasingCurve(QEasingCurve(Animations.EASE_EXIT if self._collapsed else Animations.EASE_ENTER))
        self._anim.setStartValue(start)
        self._anim.setEndValue(target)
        self._anim.start()

    def _on_done(self) -> None:
        if not self._collapsed:
            self._content_wrap.setMaximumHeight(_QWIDGETSIZE_MAX)
        else:
            self._content_wrap.setVisible(False)


class CompactActivityGroup(QWidget):
    """简洁排版中的独立活动组。首次展开才创建子卡，正文追加时保留手动选择。"""

    def __init__(self, block):
        super().__init__()
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(2)
        self.header = QPushButton(self)
        self.header.setCursor(Qt.PointingHandCursor)
        self.header.setStyleSheet(
            f"QPushButton {{ text-align:left; border:0; background:transparent; padding:4px 0;"
            f" {get_font_family_css()} color:{Colors.ASSISTANT_CARD_MUTED}; font-size:{scale_font_size(13)}px; }}"
            "QPushButton:focus { text-decoration:underline; }"
        )
        self.header.clicked.connect(self._toggle)
        self._layout.addWidget(self.header)
        self.panel = None
        self._manual = None
        self._follow = True
        self._widgets = []
        self._keys = []
        self._anim = None
        self.update_content(block)

    def _make_panel(self):
        self.panel = _ToolActivityScroll(self)
        self.panel.setWidgetResizable(True)
        self.panel.setFocusPolicy(Qt.NoFocus)
        self.panel.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.panel.setFrameShape(QFrame.NoFrame)
        self.panel.setStyleSheet("QScrollArea { background:transparent; border:none; }" + get_unified_scrollbar_style(6))
        install_fast_wheel(self.panel)
        host = QWidget()
        self._cards = QVBoxLayout(host)
        self._cards.setContentsMargins(0, 0, 0, 0)
        self._cards.setSpacing(2)
        self._cards.addStretch(1)
        self.panel.setWidget(host)
        bar = self.panel.verticalScrollBar()
        bar.rangeChanged.connect(self._range_changed)
        bar.valueChanged.connect(self._scrolled)
        self._layout.addWidget(self.panel)

    def _scrolled(self, value):
        self._follow = self.panel.verticalScrollBar().maximum() - value <= 24

    def _range_changed(self, _low, high):
        if self._block["streaming"] and self._follow:
            self.panel.verticalScrollBar().setValue(high)

    def _toggle(self):
        self._manual = not self.opened
        self._apply(animate=self._manual)

    def update_content(self, block):
        self._block = block
        self._apply(animate=False)

    def _apply(self, *, animate):
        b = self._block
        self.opened = b["opened"] if self._manual is None else self._manual
        arrow = "⌄" if self.opened else "›"
        text = b["label"] + b["suffix"]
        self.header.setAccessibleName(text)
        self.header.setText(f"{arrow}  {text}" if b["opened"] else f"{text}  {arrow}")
        if not self.opened:
            if self.panel is not None:
                if self._anim is not None:
                    self._anim.stop()
                self.panel.hide()
            return
        if self.panel is None:
            self._make_panel()
        self._widgets, self._keys = reconcile_widgets(
            self._cards, self._widgets, self._keys, _slot_items(b["members"]),
            MarkdownBlockViewer._build_block_widget, b["streaming"], b.get("waiting_for_tools", False),
        )
        limit = _DOCK_LOG_MAX if b["streaming"] else _QWIDGETSIZE_MAX
        if animate and Animations.motion_enabled():
            if self._anim is None:
                self._anim = QPropertyAnimation(self.panel, b"maximumHeight", self)
                self._anim.setDuration(180)
                self._anim.setEasingCurve(QEasingCurve.OutCubic)
                self._anim.finished.connect(self._finish_open)
            self.panel.setMaximumHeight(0)
            self.panel.show()
            self._anim.setStartValue(0)
            self._anim.setEndValue(min(limit, self.panel.sizeHint().height()))
            self._anim.start()
        elif self._anim is None or self._anim.state() != QPropertyAnimation.Running:
            self.panel.setMaximumHeight(limit)
            self.panel.show()

    def _finish_open(self):
        self.panel.setMaximumHeight(_DOCK_LOG_MAX if self._block["streaming"] else _QWIDGETSIZE_MAX)


# ── 主渲染器 ──────────────────────────────────────────────────────
class _NullPage:
    """CodeWebViewer.page() 的 no-op 替身：吞掉所有 JS 调用（灰度兼容层）。"""

    def runJavaScript(self, *args, **kwargs):  # noqa: N802
        pass

    def toHtml(self, *args, **kwargs):  # noqa: N802
        return ""


# ===== 图表 fence 在灰度渲染器下的降级说明 =====
# 纯 Qt 组件没有 JS 引擎，渲染不了 echarts / mermaid / 插件 fence。设计稿
# （docs/superpowers/specs/2026-09-04-plugin-fence-renderer-design.md:102）
# 明确"灰度渲染器不接插件 fence，降级代码块，留 TODO"。这里只把静默降级
# 变成体面降级：补一张说明卡片，源码照常保留。
_CHART_FENCE_LANGS = ("echarts", "mermaid", "html", "svg")


def _chart_fence_notice(lang: str):
    """图表类 fence 的说明卡片；非图表 fence 返回 None。

    覆盖宿主内置的 echarts / mermaid / svg / html，以及插件注册的任意
    fence lang（查 UIPluginRegistry，与 WebEngine 侧同一张表）。
    """
    key = (lang or "").strip().lower()
    if key.endswith("-streaming"):
        key = key[: -len("-streaming")]
    if not key:
        return None
    if key not in _CHART_FENCE_LANGS:
        try:
            from .message_card import _get_plugin_fence_renderer

            if _get_plugin_fence_renderer(key) is None:
                return None
        except Exception:
            return None
    # lang 来自 LLM 输出，拼进富文本前必须转义
    safe = _html_mod.escape(key)
    return RichTextLabel(
        "<table cellspacing='0' cellpadding='6' width='100%'>"
        f"<tr><td><b>{safe}</b> 需要 WebEngine 渲染，当前 Qt 灰度渲染器不渲染图表。"
        "在设置中关闭「Qt 灰度渲染器」后重开会话即可查看；下方为原始源码。</td></tr></table>"
    )


_WARMUP_DONE = False


def warmup_qt_renderer() -> None:
    """预建一块代码块与正文标签，把 pygments/QTextEdit/图标/字体的首次冷启动
    从首帧挪到启动空闲期。

    实测：首个 CodeBlockWidget 构造 53ms（含 pygments 高亮编译、QTextEdit
    首次创建、SVG 图标渲染），不预热时会在首帧计入一次 >50ms 长任务；预热
    （238ms，idle 执行不阻塞可见首屏）后同一流式场景长任务 0。失败静默：
    预热只是性能优化，不能影响功能。
    """
    global _WARMUP_DONE
    if _WARMUP_DONE:
        return
    _WARMUP_DONE = True
    try:
        code = CodeBlockWidget("def warm(x):\n    return x + 1\n", "python")
        text = RichTextLabel("<p>预热正文标签</p>")
        QApplication.processEvents()
        code.deleteLater()
        text.deleteLater()
    except Exception:  # noqa: BLE001 — 预热失败不影响渲染
        pass


class MarkdownBlockViewer(QWidget):
    """纯 Qt 块级消息正文渲染器（CodeWebViewer 替换原型）。

    对外接口与 CodeWebViewer 对齐：append_chunk / finish_streaming /
    refresh_theme / get_plain_text / contentHeightChanged。
    """

    contentHeightChanged = pyqtSignal(int)
    saveFileRequested = pyqtSignal(str, str)  # (code, lang) — 兼容 MessageCard 工厂连接

    # 首帧大块量分片渲染：单卡一次建 377 块实测 405ms 同步阻塞（打开含超长
    # 单卡的历史会话）。按每拍 24 块（~26ms/拍）建块并让出事件循环，长任务归零。
    # 仅用于非流式首帧（_widgets 为空）；流式与增量更新仍走整段 reconcile。
    _PAGED_MIN_BLOCKS = 40
    _PAGED_MIN_CHARS = 4000
    _PAGED_BUDGET_MS = 16.0

    def __init__(self, parent: Optional[QWidget] = None, light: bool = False):
        super().__init__(parent)
        self._light = light
        policy = self.sizePolicy()
        policy.setVerticalPolicy(QSizePolicy.Maximum)
        self.setSizePolicy(policy)
        self._md = ""
        self._lazy_markdown_cb: Callable[[], str] | None = None
        self._streaming = True
        self._waiting_for_tools = False
        # [P0] 顶层段解析缓存：(prev_md, top_segs)，_reconcile 增量复用用
        self._parse_cache = (None, None)
        # ── [X1] 四级渲染派发状态：立即 / 100ms 合并 / 自适应 150-300-500 / 非流式 40ms ──
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.timeout.connect(self._perform_update)
        self._last_render_ts = 0.0
        self._current_adaptive_interval = 300
        self._last_chunk_ns = 0
        self._keys: List[Tuple[str, str]] = []
        self._widgets: List[QWidget] = []
        # ── 首帧分片渲染状态（见 _start_paged_body）──
        self._page_items: Optional[list] = None
        self._page_cursor = 0
        self._page_md = ""
        self._page_timer = QTimer(self)
        self._page_timer.setSingleShot(True)
        self._page_timer.setInterval(0)
        self._page_timer.timeout.connect(self._page_body_step)
        # ── 坞态（Streaming Dock）状态 ──
        # None 表示尚未进入过活动坞，迟到的首个工具块需区分初始状态与已收起状态。
        self._dock_active: Optional[bool] = None
        self._tool_progress: tuple = ()
        self._progress_runs = ()
        self._output_mode = getattr(parent, "_output_mode", None)
        # ── CodeWebViewer 兼容属性（MessageCard 动态读写） ──
        self._is_js_ready = True  # Qt 渲染器无 JS 层，恒为就绪态
        self._tool_compact_mode = True  # 简洁模式：工具卡默认折叠（坞态仅此模式启用）
        self._needs_full_render = True
        self._stable_html = ""
        self._stable_md_len = 0
        self._tool_md_cache: Dict[str, str] = _BoundedToolMdCache()  # [B2] 有界化（MessageCard 直接 .clear()；懒写入经 getattr 打到本 viewer）
        self._tool_target_id = "tool-content"  # 非编辑工具的分区目标（对齐 WebEngine DOM id）
        self._thinking_finalized = False
        self._think_text_streaming_started = False
        self._reasoning_streaming_started = False
        self._vbox = QVBoxLayout(self)
        self._vbox.setContentsMargins(14, 6, 14, 8)
        self._vbox.setSpacing(2)
        Colors.refresh()

        # 「工具与思考」区在正文之上（对齐 WebEngine 版 DOM 顺序）
        self._tool_section: Optional[ToolSectionWidget] = None
        # 正文块统一挂独立容器：tool_section 常驻顶部、不做位置搬移（[T44]），
        # 独立容器只用于统一管理正文块层级
        self._body_box = QWidget()
        self._apply_body_font()
        self._body_lay = QVBoxLayout(self._body_box)
        self._body_lay.setContentsMargins(0, 0, 0, 0)
        self._body_lay.setSpacing(2)
        # 尾部 stretch：无它时最后一个块会被拉满剩余空间（实测代码块被撑到
        # 582px，实际内容仅 113px）。内容顶齐、多余空间留在底部。
        self._body_lay.addStretch(1)
        self._vbox.addWidget(self._body_box)

    @property
    def _md(self) -> str:
        # 定时绘制、导出、复制都读同一个快照。同一拍的碎片只在首次读取时合并。
        if self._md_chunks is not None:
            self._md = "".join(self._md_chunks)
        return self._md_text

    @_md.setter
    def _md(self, text: str) -> None:
        # 整段替换和延迟回调均覆盖尚未绘制的旧内容。
        self._md_text = text
        self._md_chunks: list[str] | None = None
        self._md_tail = text[-32:]

    # ── 公开接口 ──
    def set_markdown(self, text: str) -> None:
        self._md = text or ""
        self._reconcile(force=True)

    def append_chunk(self, text: str) -> None:
        if not text:
            return
        if self._md_chunks is None:
            self._md_chunks = [self._md_text]
        self._md_chunks.append(text)
        self._md_tail = (self._md_tail + text[-32:])[-32:]
        # 后台窗口可能长时间没有渲染机会，避免无限积累短字符串。
        if len(self._md_chunks) >= 4096:
            self._md = "".join(self._md_chunks)
        # [X1] chunk 间隔自适应更新派发档位 + 合并派发（不再每 chunk 同步全量）
        now_ns = time.monotonic_ns()
        if self._last_chunk_ns:
            gap_ms = (now_ns - self._last_chunk_ns) / 1e6
            if gap_ms < 200:
                self._current_adaptive_interval = ADAPTIVE_FAST_MS
            elif gap_ms > 500:
                self._current_adaptive_interval = ADAPTIVE_SLOW_MS
            else:
                self._current_adaptive_interval = ADAPTIVE_SAFETY_MS
        self._last_chunk_ns = now_ns
        self._schedule_render(immediate=False)

    def finish_streaming(self, keep_dock: bool = False, immediate: bool = True) -> None:
        """流式结束。keep_dock=True 时保留坞态（S1：文本先于工具结果结束），
        等最后工具完成由 MessageCard 回调 _sync_streaming_dock(False) 归位。

        [P0 修复] immediate 为接口对齐参数：本类经 MessageCard 赋给 self.viewer
        （markdown-block-viewer 灰度通道），MessageCard.finish_streaming 无条件
        透传 immediate（T11 错峰链），签名缺失会抱 TypeError。本类是同步纯 Qt
        渲染（_reconcile 直接重建块），无 JS 投递可择机，错峰无意义，故忽略。
        """
        self._streaming = False
        self._waiting_for_tools = keep_dock
        if not keep_dock and self._dock_active:
            self._sync_streaming_dock(False)
        # [X1] 收尾后挂起拍不得再触发（终态由本次 force reconcile 落定）
        self._render_timer.stop()
        self._perform_update()

    def get_plain_text(self) -> str:
        return self._md

    def _apply_body_font(self) -> None:
        set_style_sheet_if_changed(
            self._body_box, f'QWidget {{ background:transparent; }} QLabel[chatBody="true"] {{ {chat_font_css()} }}'
        )

    def refresh_font(self) -> None:
        self._apply_body_font()
        self.refresh_theme()

    def refresh_theme(self) -> None:
        # ⚠️ 必须清 HTML 前缀缓存：缓存命中与否只判文本，**不感知主题令牌**。
        # 而 _md_to_html 产出的 inline style 里嵌了当前主题色（见 _inject_qt_rich_styles），
        # 不清 = 切主题后旧卡片的稳定前缀沿用旧配色（实测 _qt_theme 令牌变化后
        # 增量输出 != 整段输出）。此约定对齐 _ICON_PIXMAP_CACHE（key 不含主题，
        # 靠 refresh 入口清理）。
        Colors.refresh()
        _HTML_PREFIX_CACHE.clear()
        _TEXT_BLOCK_CACHE.clear()
        self._parse_cache = (None, None)
        self._reconcile(force=True)
        for code in self.findChildren(CodeBlockWidget):
            code.refresh_theme()

    def cleanup(self) -> None:
        # deleteLater 前仍可能收到下一拍。取消建块并释放捕获消息卡的延迟回调。
        self._render_timer.stop()
        if (timer := getattr(self, "_incr_timer", None)) is not None:
            timer.stop()
        self._cancel_paged_body()
        self._lazy_markdown_cb = None
        self._parse_cache = (None, None)
        self._tool_md_cache.clear()

    # ── MessageCard 灰度兼容层（duck-typing CodeWebViewer 调用面） ──
    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        # 高度自治：向 MessageCard 报告自身高度（父容器滚底依赖 heightChanged 链路）
        self.contentHeightChanged.emit(self.height())

    def page(self) -> "_NullPage":
        """兼容 `viewer.page().runJavaScript(...)` 调用点：全部 no-op。

        Qt 渲染器无 JS 层；工具流式注入等 DOM 操作依赖 markdown 全量
        reconcile（`<tool>` 块解析）达成同等效果。
        """
        return _NullPage()

    def _refresh_viewer_font(self) -> None:
        """no-op：Qt 控件字体由 QSS 统一管理（refresh_theme 时自动生效）。"""

    def update_tool_elapsed(self, durations: dict[str, int]) -> None:
        for row in self.findChildren(ToolProgressRow):
            if row.call_id in durations:
                row.elapsed.setText(f"已运行 {durations[row.call_id]}s")
                row.elapsed.show()
            else:
                row.elapsed.hide()

    def set_tool_progress_blocks(self, blocks) -> None:
        source = blocks if isinstance(blocks, list) else ()
        self._progress_runs = ()
        self._tool_views = {b["tool_call_id"]: b["_result_view"] for b in source
                             if isinstance(b, dict) and b.get("_result_view") and b.get("tool_call_id")}
        self._tool_progress = tuple(b for b in source if isinstance(b, dict) and b.get("type") == "tool_streaming")

    def set_tool_progress_positions(self, parts, positions):
        # 文本统一走原有解析器；运行块夹在两段正文之间时保留真实的切分边界。
        runs = []
        start = 0
        for stop, block in positions:
            runs.append(("\n\n".join(parts[start:stop]), block))
            start = stop
        runs.append(("\n\n".join(parts[start:]), None))
        self._progress_runs = runs

    def _sync_streaming_dock(self, active: bool) -> None:
        """流式活动坞（对齐 WebEngine 版 _setStreamingDock）：

        [T44] 不再做位置调换：工具/思考区**始终在卡片顶部**（构造序即
        tool_section → body_box），坞态只负责两件事——流式期间卡片区限高内滚
        保证实时进度可见，流式结束解除限高并折叠成「工具与思考 · 分项计数」。
        正文按自然高度在下方生长，全卡只有外层聊天列表一个滚动条。
        """
        # 仅简洁模式启用坞态；欢迎卡片（light 骨架语义）不进坞态
        if not active:
            self._waiting_for_tools = False
        on = bool(active) and bool(self._tool_compact_mode) and not self._light
        if on == bool(self._dock_active):
            return
        self._dock_active = on
        if self._tool_section is None:
            return
        self._tool_section.set_dock_active(on)
        QTimer.singleShot(0, lambda: self.contentHeightChanged.emit(self.height()))

    def _copy_to_clipboard(self, copy_selection: bool = False) -> None:
        """兼容导出路径：复制全文 markdown（Qt 渲染器无选区概念，忽略 copy_selection）。"""
        QApplication.clipboard().setText(self._md)

    @property
    def _markdown_text(self) -> str:
        return self._md

    @_markdown_text.setter
    def _markdown_text(self, value: str) -> None:
        self.set_markdown(value or "")

    def _schedule_render(self, immediate: bool = False) -> None:
        """[X1] 四级渲染派发（对齐 WebEngine 版 _schedule_render 同构策略）。

        immediate（批量加载等）→ 立即同步；流式 + 硬边界（\\n\\n / ``` /
        </think>）→ 立即同步；流式 + 软边界（句号）→ 100ms 合并窗；无边界
        → 自适应间隔派发；非流式 → 40ms。cb（MessageCard 增量构建回调）
        统一由 _perform_update 消费，本函数不再同步消费。
        """
        if immediate:
            self._render_timer.stop()
            self._perform_update()
            return
        if not self._streaming:
            self._render_timer.start(40)
            return
        # 最长边界是 </think>。尾片不足以跨过连续空白时取全文，保持原有 rstrip 语义。
        tail = self._md_tail
        if len(tail) == 32 and len(tail.rstrip()) < 8:
            tail = self._md
        if self._has_reached_clean_boundary(tail):
            self._render_timer.stop()
            self._perform_update()
            return
        if self._has_reached_soft_boundary(tail):
            # 软边界（句号）：100ms 合并窗。窗内挂起一拍（已激活且间隔更大则
            # 收紧到合并窗）；窗外距上次渲染足够远 → 同步渲染
            since_s = time.monotonic() - self._last_render_ts
            if since_s < SOFT_BOUNDARY_MERGE_MS / 1000.0:
                if self._render_timer.isActive() and self._render_timer.interval() > SOFT_BOUNDARY_MERGE_MS:
                    self._render_timer.start(SOFT_BOUNDARY_MERGE_MS)
                elif not self._render_timer.isActive():
                    self._render_timer.start(SOFT_BOUNDARY_MERGE_MS)
                return
            self._render_timer.stop()
            self._perform_update()
            return
        # 无边界：自适应间隔派发。⚠️ 必须 isActive 守卫：QTimer.start() 对激活中

        # 的单发定时器重置倒计时，快速流式（chunk 间隔 < 档位）下每 chunk 重启

        # → 倒计时永不到期 → 无边界内容（纯代码流/无句号英文段）格式化渲染

        # 饿死至 finish（对齐 WebEngine 版 isActive 守卫）。

        if not self._render_timer.isActive():

            self._render_timer.start(self._current_adaptive_interval)


    def _perform_update(self) -> None:

        """[X1] 派发落点：停增量兑底、消费 cb、刷新基准、全量 reconcile。"""

        if getattr(self, "_incr_timer", None) is not None and self._incr_timer.isActive():

            self._incr_timer.stop()

        self._last_render_ts = time.monotonic()

        cb = getattr(self, "_lazy_markdown_cb", None)

        if cb is not None:

            self._lazy_markdown_cb = None

            self._md = cb()

        self._reconcile(force=True)


    def _append_text_incremental(self, text: str) -> None:
        """正文已到达时，按上一拍落地时间合并刷新，避免每批额外等待完整周期。"""
        if not hasattr(self, "_incr_timer"):
            self._incr_timer = QTimer(self)
            self._incr_timer.setSingleShot(True)
            self._incr_timer.timeout.connect(self._do_incremental_render)

        if not self._incr_timer.isActive():
            elapsed_ms = (time.monotonic() - self._last_render_ts) * 1000
            self._incr_timer.start(max(0, math.ceil(80 - elapsed_ms)))

    def _do_incremental_render(self) -> None:
        if getattr(self, "_lazy_markdown_cb", None) is not None:
            self._render_timer.stop()
            self._perform_update()

    @staticmethod

    def _has_reached_clean_boundary(md_text: str) -> bool:

        """兼容 MessageCard.append_text：自然边界检测（简化复刻 CodeWebViewer 同名逻辑）。"""

        if not md_text:

            return False

        if md_text.endswith("\n\n"):

            return True

        # [PERF] avoid full-copy rstrip on every stream tick: skip rstrip when tail is not whitespace

        stripped = md_text.rstrip() if md_text and md_text[-1] in " \t\r\n" else md_text

        # fix: 补 ~~~ 形态对齐 CodeWebViewer._CLEAN_BOUNDARY_CODE_BLOCK_RE 口径
        # （~~~ 是渲染型 fence 合法开栏）：漏判则 ~~~ 围栏结尾永不命中硬边界
        # immediate，图表落地退化为软定时器
        return (
            stripped.endswith("</think>")
            or stripped.endswith("```")
            or stripped.endswith("~~~")
        )


    @staticmethod

    def _has_reached_soft_boundary(md_text: str) -> bool:

        """兼容 MessageCard.append_text：句号类软边界检测。"""

        # [PERF] avoid full-copy rstrip: walk back over trailing whitespace (usually 0-2 steps)

        s = md_text or ""

        i = len(s) - 1

        while i >= 0 and s[i] in " \t\r\n":

            i -= 1

        return i >= 0 and s[i] in "。！？!?.；;"


    # ── 内部 ──

    def _reconcile(self, force: bool = False) -> None:
        self._cancel_paged_body()

        mode = self._output_mode.layout_for(self._streaming) if self._output_mode is not None else None
        if mode is not None and mode.plan is not None:
            owner = self.parent()
            while owner is not None and not hasattr(owner, "_content_data"):
                owner = owner.parent()
            source = getattr(owner, "_content_data", None)
            if isinstance(source, list):
                items = self._planned_items(source)
                self._widgets, self._keys = reconcile_widgets(
                    self._body_lay, self._widgets, self._keys, items, self._build_block_widget,
                    self._streaming, self._waiting_for_tools,
                )
                return
        md = self._md
        if self._streaming and self._reasoning_streaming_started and not self._thinking_finalized:
            md = md.removesuffix("</think>")
        # 首段复用历史解析缓存，其后为运行框和它后面新到的短正文。
        runs = self._progress_runs
        if runs:
            md = runs[0][0].strip()
        prev_md, prev_segs = self._parse_cache
        blocks, segs = _parse_viewer_blocks(md, prev_md, prev_segs)
        # 静态历史和已结束的回复没有下一批文本。保留完整 Markdown 和控件，不再持有中间段。
        self._parse_cache = (md, segs) if self._streaming or self._waiting_for_tools else (None, None)
        if runs:
            for i, (segment, preview) in enumerate(runs):
                if i and segment.strip():
                    blocks.extend(parse_blocks(segment.strip()))
                if preview is not None:
                    blocks.append(preview)
        elif self._tool_progress:
            blocks.extend(self._tool_progress)
        views = getattr(self, "_tool_views", {})
        if views:
            blocks = [_view_block(b, views.get(b.get("tool_call_id"))) for b in blocks]
        # 指纹驻留：复用块引用稳定，首帧算过 "_fp" 后直读（见 _block_key）
        for b in blocks:
            if "_fp" not in b and b["type"] != "tool_streaming":
                b["_fp"] = _block_key(b)

        if mode is not None and mode.grouped:
            items = self._grouped_items(blocks)
            self._widgets, self._keys = reconcile_widgets(
                self._body_lay, self._widgets, self._keys, items, self._build_block_widget,
                self._streaming, self._waiting_for_tools,
            )
            return

        side = []
        body = []
        for block in blocks:
            kind = block["type"]
            side_tool = kind == "tool" and not block.get("is_edit")
            if kind == "tool_streaming":
                side_tool = not _is_edit_tool_name(block["name"])
            (side if kind == "think" or side_tool else body).append(block)
        side_items = _slot_items(side)
        body_items = _slot_items(body)

        if self._should_page_body(body_items):
            # 工具区块数少，一次性落定；正文按拍分片，避免一次 400ms 级阻塞。
            self._ensure_tool_section()
            if self._tool_section is not None:
                self._tool_section.reconcile(side_items, self._streaming, self._waiting_for_tools)
            self._start_paged_body(body_items)
            return

        self._widgets, self._keys = reconcile_widgets(

            self._body_lay, self._widgets, self._keys, body_items, self._build_block_widget,
            self._streaming, self._waiting_for_tools,

        )

        if side_items and self._tool_section is None:
            self._tool_section = ToolSectionWidget(self)
            self._vbox.insertWidget(0, self._tool_section)
            if self._dock_active is not None:
                self._tool_section.set_dock_active(self._dock_active)
        if self._tool_section is not None:
            self._tool_section.reconcile(side_items, self._streaming, self._waiting_for_tools)

    def _ensure_tool_section(self) -> None:
        if self._tool_section is None:
            self._tool_section = ToolSectionWidget(self)
            self._vbox.insertWidget(0, self._tool_section)
            if self._dock_active is not None:
                self._tool_section.set_dock_active(self._dock_active)

    def _should_page_body(self, body_items) -> bool:
        """首帧大块量才分片：非流式、尚无块控件、正文够长够多。"""
        return (
            not self._streaming
            and not self._widgets
            and len(self._md) >= self._PAGED_MIN_CHARS
            and len(body_items) >= self._PAGED_MIN_BLOCKS
        )

    def paged_render_pending(self) -> bool:
        """首帧分片是否未完成。回收器用它推迟取高（中间高度偏小会抖滚动）。"""
        return self._page_items is not None

    def _cancel_paged_body(self) -> None:
        self._page_items = None
        self._page_md = ""
        if self._page_timer.isActive():
            self._page_timer.stop()

    def _start_paged_body(self, items) -> None:
        self._page_items = items
        self._page_md = self._md
        self._page_cursor = 0
        self._page_timer.start(0)

    def _page_body_step(self) -> None:
        """按时间预算建块（非固定块数）：块大时少建、块小时多建，每拍 ≤16ms。

        首帧分片前提是 _widgets 为空，追加语义与 reconcile_widgets 的空表
        分支完全一致（slot/fp 直接 append）；不走 reconcile 避免每拍 O(n)
        重扫前缀。
        """
        items = self._page_items
        if items is None or self._page_md != self._md:
            self._cancel_paged_body()
            return
        t0 = time.perf_counter()
        widgets, keys, lay = self._widgets, self._keys, self._body_lay
        cursor = self._page_cursor
        while cursor < len(items):
            slot, block = items[cursor]
            w = self._build_block_widget(block)
            # 构造和挂载控件均可同步触发切换或回收。旧批次不能改写新文档的游标、定时器或布局。
            if self._page_items is not items:
                w.deleteLater()
                return
            lay.insertWidget(len(widgets), w)
            if self._page_items is not items:
                lay.removeWidget(w)
                w.hide()
                w.deleteLater()
                return
            widgets.append(w)
            keys.append((slot, _block_key(block)))
            cursor += 1
            if (time.perf_counter() - t0) * 1000.0 >= self._PAGED_BUDGET_MS:
                break
        self._page_cursor = cursor
        if cursor < len(items):
            self._page_timer.start(0)
        else:
            self._cancel_paged_body()


    def _planned_items(self, source):
        """先按原始块规划，再展开为 Qt 控件；正文中的表格和代码围栏共用同一阶段。"""
        from ..messages import content_to_markdown
        from ..contracts.message_layout import describe_group, layout_items

        kinds = []
        rendered = []
        previous, prefix = self._parse_cache
        self._parse_cache = (None, None)
        for block in source:
            kind = block["type"]
            if kind in ("tool_streaming", "context_activity"):
                parsed = [block]
            else:
                tid = block.get("tool_call_id") if kind == "tool_result" else None
                md = self._tool_md_cache.get(tid) if tid else None
                if md is None:
                    md = content_to_markdown([block])
                    if tid:
                        remember_tool_markdown(self._tool_md_cache, tid, md)
                if kind == "reasoning" and block is source[-1] and self._streaming and not self._thinking_finalized:
                    md = md.removesuffix("</think>")
                # 布局插件仍接收全部块。仅复用末条流式文本内已闭合的代码围栏，
                # 不缓存布局决策、工具状态或插件标签的渲染结果。
                if kind == "text" and block is source[-1] and "```" in md:
                    cached = prefix if isinstance(prefix, _FencePrefix) else None
                    parsed, state = _parse_viewer_blocks(md, previous, cached)
                    if self._streaming and isinstance(state, _FencePrefix) and state.end:
                        self._parse_cache = (md, state)
                else:
                    parsed = parse_blocks(md)
                if block.get("_result_view"):
                    parsed = [_view_block(b, block["_result_view"]) for b in parsed]
            kinds.append("reasoning" if kind == "reasoning" else "body" if parsed else "blank")
            rendered.append(parsed)

        items = layout_items(kinds, source)
        kinds = tuple(item.kind for item in items)
        mode = self._output_mode.layout_for(self._streaming)
        groups = mode.layout(kinds, streaming=self._streaming, items=items)
        result = []
        last = 0
        for start, stop, opened in groups:
            for children in rendered[last:start]:
                result.extend(children)
            members = [child for children in rendered[start:stop] for child in children]
            if members:
                label, suffix = describe_group(mode, kinds[start:stop], source[start:stop])
                result.append(self._activity_group(members, label, suffix, opened))
            last = stop
        for children in rendered[last:]:
            result.extend(children)
        # 给终态组独立的槽名，避免复用流式组的手动展开状态。
        return [(f"{mode.id}/{slot}" if block["type"] == "group" else slot, block)
                for slot, block in _slot_items(result)]

    def _activity_group(self, members, label, suffix, opened):
        fingerprint = tuple(_block_key(b) for b in members)
        return {
            "type": "group", "members": members, "streaming": self._streaming,
            "label": label, "suffix": suffix, "opened": opened, "waiting_for_tools": self._waiting_for_tools,
            "_fp": (opened, self._streaming, self._waiting_for_tools, label, suffix, fingerprint),
        }

    def _grouped_items(self, blocks):
        from ..contracts.message_layout import describe_group
        from .render_helpers import _keep_in_content_tools

        if not any(b["type"] in ("think", "tool", "tool_streaming", "context_activity") for b in blocks):
            return _slot_items(blocks)
        keep = _keep_in_content_tools()
        kinds = []
        for block in blocks:
            if block["type"] == "context_activity":
                kind = "context_activity"
            elif block["type"] == "think":
                kind = "reasoning"
            elif block["type"] in ("tool", "tool_streaming") and block.get("name") not in keep:
                kind = "tool"
            else:
                kind = "body"
            kinds.append(kind)

        result = []
        last = 0
        mode = self._output_mode.layout_for(self._streaming)
        for start, stop, opened in mode.layout(tuple(kinds), streaming=self._streaming):
            result.extend(blocks[last:start])
            members = blocks[start:stop]
            sources = []
            for block in members:
                if block["type"] == "tool":
                    sources.append({"name": block["name"], "success": block["success"],
                                    "arguments": _tool_args_from_block(block)})
                else:
                    sources.append(block)
            label, suffix = describe_group(mode, kinds[start:stop], sources)
            result.append(self._activity_group(members, label, suffix, opened))
            last = stop
        result.extend(blocks[last:])
        return _slot_items(result)

    @staticmethod

    def _build_block_widget(b: Dict[str, Any]) -> QWidget:
        if b["type"] == "context_activity":
            from ..messages import content_to_markdown

            return RichTextLabel(content_to_markdown([b]))
        if b["type"] == "group":
            return CompactActivityGroup(b)
        if b["type"] == "think":
            return ThinkCard(b["content"], b["completed"])

        if b["type"] == "tool_streaming":
            return ToolProgressRow(b)

        if b["type"] == "code":

            notice = _chart_fence_notice(b["lang"])

            if notice is not None:

                # 图表类 fence：上方说明卡片 + 下方源码，而不是把图表源码

                # 默默当成普通代码高亮（用户会以为"图表渲染成这样了"）

                holder = QWidget()

                lay = QVBoxLayout(holder)

                lay.setContentsMargins(0, 0, 0, 0)

                lay.setSpacing(6)

                lay.addWidget(notice)

                lay.addWidget(CodeBlockWidget(b["code"], b["lang"]))

                return holder

            return CodeBlockWidget(b["code"], b["lang"])

        if b["type"] == "tool" and b.get("view"):
            return ToolResultWidget(b)
        if b["type"] == "tool":

            return ToolCardWidget(b)  # 编辑类工具：结果展示在正文之中

        if b["type"] == "tag":

            return RichTextLabel(b["html"])  # 插件内联标签卡（已由渲染器生成 HTML）

        if b["type"] == "quote":

            return QuoteCard(b["html"])

        if b["type"] == "table":

            return TableBlockWidget(b["header"], b["rows"])

        if b["type"] == "hr":

            return HRSeparator()

        return RichTextLabel(b["html"])

