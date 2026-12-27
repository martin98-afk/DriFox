# -*- coding: utf-8 -*-
"""卡片内嵌成果栏（InlineArtifactPanel）

展示工具/插件推送的成果条目（生成图片、视频、HTML、文本、任意文件），挂在
assistant 气泡布局末尾（任务看板之后、页脚之前）。与 ``InlineTodoPanel`` 同构：

1. **默认折叠**：卡片空间宝贵，常态只占「分隔条 + 统计 + 图片缩略图带」。
2. **展开全量**：列表不限高、不内滚（QScrollArea sizeHint 缓存会让宿主高度链
   拿到滞后值，见 InlineTodoPanel 同款注释）；超过 ``MAX_VISIBLE_ITEMS`` 时
   只渲染前 N 条，溢出提示可点击展开全部。宽度够时自动排成 1~3 列网格。
3. **无成果整区隐藏**：零高度，不占布局。

与任务看板的关键语义差异——**不迁卡**：任务列表是"当前状态"，每轮工具都会
迁到最新卡；成果属于产生它的那一轮，新卡不继承旧卡的成果。宿主侧
宿主 ``_sync_artifact_panel`` 只投递到产生它的那一轮卡片，不做旧卡卸载。

五类条目分控件渲染（spec: 2026-10-24-message-artifacts-panel-design）：

=====  ========  ====================================
kind   预览      交互
=====  ========  ====================================
image  真缩略图  单击内置预览；左键拖拽导出；右键菜单
video  视频封面  单击播放；左键拖拽导出；右键菜单
html   徽标+名   双击浏览器；左键拖拽导出；右键菜单
text   徽标+名   双击系统程序；左键拖拽导出；右键菜单
file   徽标+名   双击系统程序；左键拖拽导出；右键菜单
=====  ========  ====================================

缩略图懒解码：折叠态画廊与展开列表分两队列分帧解码（每拍一张），
4K PNG 全量解码约百毫秒级，一帧一张不会卡死 UI 线程。折叠画廊所有
缩略图统一 84×84 方格（方向 C，用户拍板），块数按宽度计算，溢出收进
「+N」；cover 裁切由自绘圆角完成，点击缩略图/展开列表仍可看完整图。

每个成果可带 ``description``（说明它是干什么的）：展开行在文件名下固定
显示说明，最多两行、末行省略；折叠态只显示大图缩略图，说明留在 tooltip。
共用面板保留画廊，普通文件在下方单行显示，图片和视频不再重复列入文件清单。

数据入口按 ``path`` 合并（同路径原位更新、新路径追加），同轮多次推送不会
互相覆盖；历史会话加载时由 ``render_batch_to_assistant_card`` 从 tool 消息的
``artifacts`` 字段重建。
"""

import os
import weakref
from typing import Any, Dict, List, Optional

from PyQt5.QtCore import (
    QAbstractAnimation, QEvent, QEasingCurve, QMargins, QPointF, QPropertyAnimation, QRectF,
    QSize, Qt, QThreadPool, QTimer, QUrl, pyqtSignal,
)
from PyQt5.QtGui import (
    QColor, QDesktopServices, QFontMetrics, QImageReader, QMouseEvent, QMovie, QPainter,
    QPainterPath, QPen, QPixmap, QTextLayout,
)
from PyQt5.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QMenu, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from drifox_zero.sdk import (
    Animations, BorderRadius, BoundedLRUCache, Colors, ElidedLabel, InlinePanelHeader, InlinePanelStyle as Style,
    font_size_css, get_font_family_css, get_unified_font, is_light_theme,
    opaque_surface_color, parse_color, scale_font_size,
)

from .video_poster import video_poster

# 单卡最多渲染条数：插件一次性推几百个文件时把卡片撑爆（上限外折叠进「还有 N 个」）
MAX_VISIBLE_ITEMS = 20
# 折叠态画廊（方向 C，用户拍板 2026-11-20）：无文字，只排大图方格（cover 裁切），
# 块数按宽度计算，溢出收进「+N」。
_COLLAPSED_THUMB = 84
_COLLAPSED_GAP = 10
_COLLAPSED_PAD_X = 14
_COLLAPSED_PAD_Y = 4
_COLLAPSED_BORDER = 0
# 折叠态可见块上限（病态超宽兜底；slots 先算再用它截断）
_COLLAPSED_MAX_THUMBS = 12
# 摘要行（「另有 N 个文件」）高度
_COLLAPSED_SUMMARY_H = 20
# 展开列表：行高 / 缩略图与徽标 / 行间距
_LIST_ROW_H = 52
_LIST_ROW_H_WITH_DESC = 68
_THUMB_W, _THUMB_H = 40, 40
_LIST_GAP = 4
# 展开列表自适应网格：单列最小内容宽 / 列间距 / 最大列数
_LIST_MIN_COL_W = 330
_LIST_COL_GAP = 8
_LIST_MAX_COLS = 3
# 图片缩略图不叠类型角标（18×14 装不下 "IMG"，review 视觉复核裁定删除）；
# 类型信息由摘要行与非图片徽标表达。
# 展开列表限高放行值（Qt 伪无限，同 markdown 折叠卡惯例）
_QWIDGETSIZE_MAX = 16777215

# kind → (徽标短标签, 语义色 token 名)；颜色在渲染时从 Colors 动态取，
# 主题切换后 refresh_style 重新解析（禁止模块导入期固化 hex）。
_KIND_META = {
    "image": ("IMG", "INFO"),
    "video": ("VID", "TAG_PURPLE"),
    "html": ("HTML", "WARNING"),
    "text": ("TXT", "SUCCESS"),
    "file": ("FILE", "TEXT_MUTED"),
}
# 人类可读类型名（展开列表 meta 行 / tooltip）
_KIND_LABEL = {
    "image": "图像",
    "video": "视频",
    "html": "HTML",
    "text": "文本",
    "file": "文件",
}

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".svg"}
_VIDEO_EXTS = {".mp4", ".m4v", ".mov", ".webm", ".mkv", ".avi", ".ogv"}
_GALLERY_KINDS = {"image", "video"}
_HTML_EXTS = {".html", ".htm"}
_TEXT_EXTS = {".md", ".txt", ".json", ".csv", ".log", ".py", ".js", ".ts", ".yaml", ".yml"}


def _normalize_item(raw: Any) -> Optional[Dict[str, Any]]:
    """条目归一化：只认契约字段，未知字段忽略；非法条目返回 None

    容忍脏数据是硬要求——插件先升级/主程序后升级、插件手拼 dict 都可能喂进
    各种形状，面板绝不能因一条坏数据崩掉整卡。
    """
    if not isinstance(raw, dict):
        return None
    path = str(raw.get("path") or "").strip()
    if not path:
        return None
    kind = str(raw.get("kind") or "").strip().lower()
    if kind not in _KIND_META:
        kind = _kind_from_ext(path)
    return {
        "path": path,
        "kind": kind,
        "name": str(raw.get("name") or os.path.basename(path)),
        "width": raw.get("width"),
        "height": raw.get("height"),
        "size": raw.get("size"),
        "caption": str(raw.get("caption") or "").strip(),
        "description": str(raw.get("description") or raw.get("caption") or "").strip()[:300],
        "meta": raw.get("meta") if isinstance(raw.get("meta"), dict) else {},
    }


def _kind_from_ext(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    if ext in _IMAGE_EXTS:
        return "image"
    if ext in _VIDEO_EXTS:
        return "video"
    if ext in _HTML_EXTS:
        return "html"
    if ext in _TEXT_EXTS:
        return "text"
    return "file"


def _thumb_key(path: str, w: int, h: int, dpr: float = 1.0, radius: int = 6) -> str:
    """缩略图缓存 key：路径 + 逻辑尺寸 + DPR + 圆角半径"""
    return f"{path}|{w}x{h}@{dpr:.2f}|r{radius}"


def _human_size(size: Any) -> str:
    try:
        n = int(size)
    except (TypeError, ValueError):
        return ""
    if n <= 0:
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return ""


def _kind_color(kind: str) -> str:
    """kind 的语义色（运行时取 Colors，主题刷新后自动跟随）"""
    Colors.refresh()
    return getattr(Colors, _KIND_META.get(kind, _KIND_META["file"])[1])


def _with_alpha(color: str, alpha: int) -> str:
    """统一用 rgba() 表达底/边透明度，避免 hex8 在旧 QSS 解析差异"""
    c = QColor(color)
    if not c.isValid():
        return color
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {alpha})"


def _relative_luminance(color: QColor) -> float:
    def channel(value: int) -> float:
        s = value / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    return (
        0.2126 * channel(color.red())
        + 0.7152 * channel(color.green())
        + 0.0722 * channel(color.blue())
    )


def _contrast_ratio(fg: QColor, bg: QColor) -> float:
    """WCAG 对比度（1~21），用于边框与卡片底的层级校验"""
    hi, lo = sorted((_relative_luminance(fg), _relative_luminance(bg)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _panel_card_surface() -> QColor:
    """展开清单半透明底色叠加在聊天区上的实际颜色。"""
    Colors.refresh()
    card_fg = Colors.CARD_BG
    if "{alpha}" in card_fg:
        card_fg = card_fg.format(alpha=255)
    chat = opaque_surface_color(card_fg, 150, Colors.CONTENT_BG)
    return opaque_surface_color(card_fg, 250, chat.name())


def _derived_card_border() -> str:
    """卡片边框：Colors.BORDER 对卡片合成底 <1.5 时按主题明暗逐档校正。

    展开清单与聊天区使用同一底色，通过边框区分层次。
    """
    Colors.refresh()
    card = _panel_card_surface()
    border = QColor(Colors.BORDER)
    if not border.isValid() or _contrast_ratio(border, card) >= 1.5:
        return Colors.BORDER

    light = is_light_theme()
    color = QColor(border)
    for _ in range(40):
        color = color.darker(108) if light else color.lighter(108)
        if _contrast_ratio(color, card) >= 1.5:
            break
    return color.name()


def _rounded_cover(pix: QPixmap, w: int, h: int, radius: int, dpr: float = 1.0) -> QPixmap:
    """cover 裁切 + 圆角：QSS border-radius 不裁 pixmap，必须自绘。

    统一方格（方向 C）要视觉满格：先按 KeepAspectRatioByExpanding 缩放到覆盖
    目标框，再居中裁切，最后用 QPainterPath 裁圆角。
    """
    tw, th = max(1, int(round(w * dpr))), max(1, int(round(h * dpr)))
    scaled = pix.scaled(tw, th, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    x = max(0, (scaled.width() - tw) // 2)
    y = max(0, (scaled.height() - th) // 2)
    cropped = scaled.copy(x, y, tw, th)
    out = QPixmap(tw, th)
    out.fill(Qt.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.Antialiasing)
    path = QPainterPath()
    rr = max(0.0, radius * dpr)
    path.addRoundedRect(0, 0, tw, th, rr, rr)
    painter.setClipPath(path)
    painter.drawPixmap(0, 0, cropped)
    painter.end()
    out.setDevicePixelRatio(dpr)
    return out


class _KindBadge(QLabel):
    """非图片条目的类型徽标：语义色圆角色块 + 短标签"""

    def __init__(self, kind: str, parent=None):
        super().__init__(parent)
        self._kind = kind
        self._label = _KIND_META.get(kind, _KIND_META["file"])[0]
        self.setFixedSize(_THUMB_W, _THUMB_H)
        self.setAlignment(Qt.AlignCenter)
        # 徽标字与样式必须构造期落地：此前只在主题刷新里补，而刷新路径遍历的是
        # 列表根节点（徽标是行的子控件，永远命中不到）→ 徽标一直是空白色块。
        self.setText(self._label)
        self.refresh_style()

    def refresh_style(self) -> None:
        color = _kind_color(self._kind)
        self.setStyleSheet(
            f"QLabel {{ background: {_with_alpha(color, 22)}; color: {color};"
            f" border: 1px solid {_with_alpha(color, 55)}; border-radius: {BorderRadius.SM};"
            f" {get_font_family_css()} {font_size_css(11)}; font-weight: 600; }}"
        )


class _BorderedThumbLabel(QLabel):
    """画廊大图：圆角图片 + 同半径自绘边框。

    不用 QSS border：QLabel 的 QSS 边框与 pixmap 自裁圆角容易错位，且
    QSS 会按边框收缩内容矩形，导致边框与图片边缘不贴合。这里让 pixmap
    和边框共用 BorderRadius.MD 同一半径，边框画在图片最上层。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._radius = int(BorderRadius.MD.rstrip("px"))
        self._normal_color = parse_color(_with_alpha(Colors.TEXT_PRIMARY, 45))
        self._hover_color = parse_color(Colors.BORDER_ACCENT)
        self._border_color = QColor(self._normal_color)
        self._hovered = False

    def set_border_colors(self, normal_color, hover_color) -> None:
        self._normal_color = parse_color(normal_color)
        self._hover_color = parse_color(hover_color)
        self._border_color = QColor(self._hover_color if self._hovered else self._normal_color)
        self.update()

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hovered = True
        self._border_color = QColor(self._hover_color)
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hovered = False
        self._border_color = QColor(self._normal_color)
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(self._border_color, 1))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), self._radius, self._radius)

    def _draw_badge(self, painter, text):
        if not text or self.width() < 64:
            return
        font = self.font()
        font.setPixelSize(10)
        painter.setFont(font)
        width = painter.fontMetrics().horizontalAdvance(text) + 8
        if width <= self.width() - 8:
            rect = QRectF(self.width() - width - 4, self.height() - 19, width, 15)
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(0, 0, 0, 155))
            painter.drawRoundedRect(rect, 4, 4)
            painter.setPen(Qt.white)
            painter.drawText(rect, Qt.AlignCenter, text)


class _VideoThumb(_BorderedThumbLabel):
    """后台只读一帧，封面回到界面线程后再创建 QPixmap。"""

    poster_ready = pyqtSignal(bytes)

    def __init__(self, parent, duration=""):
        super().__init__(parent)
        self._duration = duration
        self.poster_ready.connect(self._set_poster, Qt.QueuedConnection)

    def load_poster(self, path, cache, key):
        self._cache = cache
        self._key = key
        ref = weakref.ref(self)

        def read():
            if ref() is None:
                return
            try:
                data = video_poster(path)
            except Exception:
                # 可选的系统解码器出错时保留播放按钮，不让异常退出 Qt 工作线程。
                return
            if data and (label := ref()) is not None:
                try:
                    label.poster_ready.emit(data)
                except RuntimeError:
                    pass  # 已切换会话或重排画廊

        QThreadPool.globalInstance().start(read)

    def _set_poster(self, data):
        pix = QPixmap()
        if pix.loadFromData(data):
            cover = _rounded_cover(pix, self.width(), self.height(), self._radius, self.devicePixelRatioF())
            self._cache[self._key] = cover
            self.setPixmap(cover)

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        center = QPointF(self.width() / 2, self.height() / 2)
        r = min(13.0, self.width() * 0.28)
        p.setBrush(QColor(0, 0, 0, 148))
        p.drawEllipse(center, r, r)
        p.setBrush(Qt.white)
        p.drawPolygon(
            center + QPointF(-0.25 * r, -0.44 * r), center + QPointF(-0.25 * r, 0.44 * r), center + QPointF(0.48 * r, 0)
        )
        self._draw_badge(p, self._duration)


class _GifThumb(_BorderedThumbLabel):
    """仅悬停的动图解码后续帧，离开或切页时释放解码器。"""

    def __init__(self, parent, path):
        super().__init__(parent)
        self._path = path
        self._movie = None

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._movie is None:
            painter = QPainter(self)
            self._draw_badge(painter, "GIF")

    def enterEvent(self, event):
        super().enterEvent(event)
        if self._movie is not None or not Animations.motion_enabled():
            return
        movie = self._movie = QMovie(self._path, parent=self)
        size = QImageReader(self._path).size()
        if size.isValid():
            movie.setScaledSize(size.scaled(self.size() * self.devicePixelRatioF(), Qt.KeepAspectRatioByExpanding))
        movie.frameChanged.connect(self._show_frame)
        movie.start()

    def _show_frame(self):
        if self._movie is not None:
            pix = self._movie.currentPixmap()
            if not pix.isNull():
                self.setPixmap(_rounded_cover(pix, self.width(), self.height(), self._radius, self.devicePixelRatioF()))

    def _stop(self):
        if self._movie is not None:
            self._movie.stop()
            self._movie.deleteLater()
            self._movie = None

    def leaveEvent(self, event):
        self._stop()
        super().leaveEvent(event)

    def hideEvent(self, event):
        self._stop()
        super().hideEvent(event)


class _ClampedTextLabel(QWidget):
    """最多显示 max_lines 行的自动换行文本，末行超出时右侧省略。

    说明允许两行但不能把行高撑飞：用 QTextLayout 排版，超过行数时末行用
    QFontMetrics.elidedText 截断；高度随实际行数变化并通知宿主重算。
    """

    heightChanged = pyqtSignal()

    def __init__(
        self,
        text: str,
        parent=None,
        *,
        max_lines: int = 2,
        font_px: int = 11,
        fixed_width: Optional[int] = None,
        align=None,
    ):
        super().__init__(parent)
        self._text = " ".join(str(text or "").split())
        self._max_lines = max(1, int(max_lines))
        self._align = align if align is not None else (Qt.AlignLeft | Qt.AlignVCenter)
        self._color = parse_color(Colors.TEXT_SECONDARY)
        self._display_lines: List[str] = []
        self._last_w = -1
        # 文本自身不挂 tooltip：悬停冒泡到成果行，由行级大 tooltip 统一提示
        font = get_unified_font(font_px)
        font.setPixelSize(scale_font_size(font_px))
        self.setFont(font)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self._line_h = max(1, self.fontMetrics().lineSpacing())
        self._fixed_h = self._line_h
        self.setFixedHeight(self._fixed_h)
        if fixed_width:
            self.setFixedWidth(int(fixed_width))
            self._relayout(int(fixed_width))
        else:
            self._relayout(260)

    def text(self) -> str:
        return self._text

    def set_text_color(self, color) -> None:
        new_color = parse_color(color)
        if new_color != self._color:
            self._color = new_color
            self.update()

    def _compute_lines(self, width: int) -> List[str]:
        if not self._text or width <= 0:
            return [self._text] if self._text else []
        layout = QTextLayout(self._text, self.font())
        layout.beginLayout()
        spans = []
        while True:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(width)
            spans.append((line.textStart(), line.textLength()))
            if len(spans) > self._max_lines:
                break
        layout.endLayout()
        overflow = len(spans) > self._max_lines
        if overflow:
            spans = spans[: self._max_lines]
        if not spans:
            return [self._text]
        if not overflow:
            return [self._text[start : start + length] for start, length in spans]
        lines = [self._text[start : start + length] for start, length in spans[:-1]]
        last_start = spans[-1][0]
        rest = self._text[last_start:]
        lines.append(self.fontMetrics().elidedText(rest, Qt.ElideRight, max(1, width)))
        return lines

    def _relayout(self, width: int) -> None:
        self._last_w = width
        self._line_h = max(1, self.fontMetrics().lineSpacing())
        self._display_lines = self._compute_lines(width)
        lines_n = max(1, len(self._display_lines))
        target_h = lines_n * self._line_h
        if target_h != self._fixed_h:
            self._fixed_h = target_h
            self.setFixedHeight(target_h)
            self.updateGeometry()
            self.heightChanged.emit()
        self.update()

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().changeEvent(event)
        # 全局 QSS polish 可能在构造后才改字体：同步行高并重算固定高，
        # 否则布局按旧行高留位，说明第二行会和 meta 叠在一起。
        if event.type() == QEvent.FontChange and hasattr(self, "_line_h"):
            new_line_h = max(1, self.fontMetrics().lineSpacing())
            if new_line_h != self._line_h:
                width = self.width() if self.width() > 0 else max(1, self._last_w)
                self._relayout(width)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        width = event.size().width()
        if width != self._last_w:
            self._relayout(width)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        return QSize(0, self._fixed_h)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.TextAntialiasing)
        painter.setFont(self.font())
        painter.setPen(self._color)
        for i, line in enumerate(self._display_lines):
            painter.drawText(
                0,
                i * self._line_h,
                self.width(),
                self._line_h,
                self._align,
                line,
            )


class _ArtifactHeader(InlinePanelHeader):
    """成果展开后显示排序选项。"""

    optionsClicked = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__("成果", "upload-file", parent)
        self._options_btn = QPushButton("选项", self)
        self._options_btn.setCursor(Qt.PointingHandCursor)
        self._options_btn.hide()
        self._options_btn.clicked.connect(self.optionsClicked)
        self.add_accessory(self._options_btn)


class _ArtifactGridLayout(QGridLayout):
    """画廊与清单交接时只裁切底部，保留各列的完整行高和间距。"""

    def setGeometry(self, rect):
        extra = max(0, self.sizeHint().height() - rect.height())
        super().setGeometry(rect.adjusted(0, 0, 0, extra))


class InlineArtifactPanel(QWidget):
    """成果栏：分隔条 + 行式清单（默认折叠）

    宿主通用内嵌面板（``UIPluginRegistry.register_card_inline_panel``，
    panel_id="artifacts"）：

    - ``update_items(items)``：运行态增量推送（同路径原位更新、新路径追加）
    - ``restore_items(items)``：会话重载时按落库的 tool 消息重建
    - ``heightChanged``：宿主自动接线做卡片高度锚定补偿
    - ``previewImageRequested``：宿主自动接线到内置图片预览
    """

    heightChanged = pyqtSignal()
    # 图片单击 → 宿主内置预览（复用 message_card._on_preview_image 通道）
    previewImageRequested = pyqtSignal(str)

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("artifactPanel")
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        self._collapsed = True
        self._tabbed = False
        self._show_all = False  # 点过「还有 N 项」后不再截断
        self._sort_mode = "added"
        self._items: List[Dict[str, Any]] = []
        self._last_sig: Optional[str] = None
        self._pending_thumbs: List[tuple] = []  # [(QLabel, path, w, h)] 展开态列表行的分帧解码队列
        self._pending_strip_thumbs: List[tuple] = []  # [(QLabel, path, w, h)] 折叠态画廊的解码队列
        # [A3-2] 有界 LRU（32 ≈ 384KB 上界 @64x48 RGBA 12KB/条）：面板随卡片
        # 存活、无确定性收尾点，上限是唯一可靠边界；命中触碰热序。
        # key 带 (path, 尺寸)：折叠画廊与展开列表请求不同尺寸，不互相污染
        self._thumb_pixmaps = BoundedLRUCache(32)
        # 左键拖拽导出（拖到资源管理器/聊天软件即引用该文件）
        self._drag_press_pos = None
        self._drag_started = False
        # 折叠画廊当前可见槽位数：宽度变化只在槽位数变化时重建（防逐像素重排/重解码）
        self._gallery_expanded = False
        self._strip_slot_count = -1
        self._strip_side = 0
        self._list_cols = 1
        # 展开动画状态：动画中宿主按钳后的 sizeHint 补偿（见 sizeHint 重写）
        self._list_anim: Optional[QPropertyAnimation] = None
        self._list_natural_h = 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        self._header = _ArtifactHeader(self)
        self._header.clicked.connect(self._on_collapse_clicked)
        self._header.optionsClicked.connect(self._show_options_menu)
        self._collapse_btn = self._header.disclosure
        layout.addWidget(self._header)

        # 折叠态画廊：透明容器 = 缩略图行 +（可选）非图片摘要行。
        # 只有折叠 + 有图片成果时可见，展开后让位给完整清单。
        self._thumb_strip = QFrame(self)
        self._thumb_strip.setObjectName("artifactStripCard")
        strip_box = QVBoxLayout(self._thumb_strip)
        strip_box.setContentsMargins(
            _COLLAPSED_PAD_X, _COLLAPSED_PAD_Y, _COLLAPSED_PAD_X, _COLLAPSED_PAD_Y
        )
        strip_box.setSpacing(0)
        strip_row = QWidget(self._thumb_strip)
        strip_row.setStyleSheet("background: transparent;")
        strip_row.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._strip_layout = QGridLayout(strip_row)
        self._strip_layout.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self._strip_layout.setContentsMargins(0, 0, 0, 0)
        self._strip_layout.setSpacing(_COLLAPSED_GAP)
        strip_box.addWidget(strip_row)
        self._summary_label = ElidedLabel("", self._thumb_strip)
        self._summary_label.setObjectName("artifactSummary")
        self._summary_label.setFixedHeight(_COLLAPSED_SUMMARY_H)
        self._summary_label.setVisible(False)
        strip_box.addWidget(self._summary_label)
        self._thumb_strip.setVisible(False)
        self._thumb_strip.installEventFilter(self)
        layout.addWidget(self._thumb_strip)

        # 列表容器：浅底圆角卡片；不用 QScrollArea（sizeHint 缓存失真，见模块注释），全量展示
        self._list_wrap = QFrame(self)
        self._list_wrap.setObjectName("artifactListCard")
        self._list_layout = _ArtifactGridLayout(self._list_wrap)
        self._list_layout.setContentsMargins(8, 6, 8, 6)
        self._list_layout.setHorizontalSpacing(_LIST_COL_GAP)
        self._list_layout.setVerticalSpacing(_LIST_GAP)
        self._compact_actions = False
        self._list_wrap.setVisible(False)
        layout.addWidget(self._list_wrap)
        # 面板按内容自然收缩，避免折叠状态在画廊下方留下整块空白。
        self.hide()  # 无成果整区隐藏
        self.refresh_style()

    def inline_tab(self):
        if self._items:
            count = len(self._items)
            has_media = any(item["kind"] in _GALLERY_KINDS for item in self._items)
            return dict(title="成果", icon="upload-file", count=str(count), summary=f"{count} 项成果", open=has_media)

    def set_tabbed(self, tabbed):
        """共用标题后直接展示清单，排序入口移到文件右键菜单。"""
        self._tabbed = tabbed
        if self._list_anim is not None:
            self._list_anim.stop()
            self._list_anim.deleteLater()
            self._list_anim = None
        self._collapsed = not tabbed
        self._header.setVisible(not tabbed)
        self._list_wrap.setMaximumHeight(_QWIDGETSIZE_MAX)
        self._gallery_expanded = False
        self._list_wrap.hide()
        self._header._options_btn.hide()
        margins = (0, 0, 0, 0) if tabbed else (8, 6, 8, 6)
        self._list_layout.setContentsMargins(*margins)
        self._list_layout.setVerticalSpacing(1 if tabbed else _LIST_GAP)
        self._style_strip()
        if self._items:
            # 成果可能早于其他面板到达，合并时同步更新已有行。
            self._rebuild()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        if not self._items:
            return
        if self._strip_needs_rebuild():
            self._rebuild_thumb_strip()
            self._emit_height_chain()
        if not self._collapsed and self._needs_list_reflow():
            self._rebuild_rows()
            self._schedule_thumb_decode()
            self._emit_height_chain()

    def _collapsed_slot_count(self, image_count: int) -> int:
        """按当前宽度算可见槽位（含可能的 +N 块），上限 12。

        W = ``_thumb_strip`` 外宽（画廊容器左右内边距已归零，等价内容宽）。
        槽宽由 ``_COLLAPSED_THUMB`` / ``_COLLAPSED_GAP`` 单一来源决定。
        单图特例：W 小于一格时仍显示 1 格（缩至可用宽）。
        """
        if image_count <= 0:
            return 0
        if image_count == 1:
            return 1
        content_w = self._strip_content_width()
        slots = (content_w + _COLLAPSED_GAP) // (_COLLAPSED_THUMB + _COLLAPSED_GAP)
        return max(0, min(slots, image_count, _COLLAPSED_MAX_THUMBS))

    # ── 折叠 ──

    def _on_collapse_clicked(self) -> None:
        self._collapsed = not self._collapsed
        self._header.set_expanded(not self._collapsed)
        self._header._options_btn.setVisible(not self._collapsed)
        if self._collapsed:
            # 折叠：先重建画廊拿目标占高（保持隐藏），列表收到同高后无缝换回画廊
            self._rebuild_thumb_strip()
            self._thumb_strip.setVisible(False)
            self._animate_list(False)
        else:
            # 展开前按当前宽度对账列数：折叠期间宽度可能已变，行还没重排过
            if self._items and self._needs_list_reflow():
                self._rebuild_rows()
            # 展开：先取画廊占高作等高起点，再隐藏画廊、钳列表同高显示（标题不动）
            start = self._list_wrap.maximumHeight() if self._list_anim is not None else self._strip_visual_height()
            self._thumb_strip.setVisible(False)
            self._list_wrap.setVisible(True)
            self._list_wrap.setMaximumHeight(start)
            self._animate_list(True, start)
            self._schedule_thumb_decode()

    def _strip_visual_height(self) -> int:
        """折叠态画廊的占高（含摘要行）；画廊不可见则 0"""
        if self._thumb_strip.isHidden():
            return 0
        return self._thumb_strip.height()

    def _animate_list(self, expanding: bool, start: Optional[int] = None) -> None:
        """展开列表高度动画（轴向 maximumHeight，惯例同 markdown 折叠卡）：

        与画廊等高交接：展开从画廊占高长出、收起收到画廊占高再换回，
        全程面板高度单调变化，标题不抖。展开 ENTER_MS+OutCubic / 收起
        EXIT_MS+OutQuad（OutCubic 收起尾段拖尾）；逐帧 emit heightChanged
        让宿主卡片高度跟随。
        """
        wrap = self._list_wrap
        old = self._list_anim
        if old is not None:
            old.stop()
            old.deleteLater()
        if not Animations.motion_enabled() or self.parentWidget() is None:
            self._collapse_btn.set_progress(float(expanding))
            # reduced-motion / 未挂载：跳过补间直落终值（收尾回调幂等）
            self._list_anim = None
            self._list_natural_h = 0
            if expanding:
                wrap.setMaximumHeight(_QWIDGETSIZE_MAX)
            else:
                wrap.hide()
                self._show_strip_after_collapse()
                wrap.setMaximumHeight(_QWIDGETSIZE_MAX)
            self._emit_height_chain()
            return
        if expanding:
            start = start if start is not None else self._strip_visual_height()
            target = max(wrap.sizeHint().height(), 1)
        else:
            start = wrap.maximumHeight() if old is not None else max(wrap.height(), 1)
            wrap.setMaximumHeight(start)
            target = self._thumb_strip.height() if self._strip_layout.count() > 0 else 0
        self._list_natural_h = max(wrap.sizeHint().height(), 1)
        anim = QPropertyAnimation(wrap, b"maximumHeight", self)
        self._list_anim = anim
        anim.setDuration(Animations.ENTER_MS if expanding else Animations.EXIT_MS)
        anim.setEasingCurve(QEasingCurve(Animations.EASE_ENTER if expanding else Animations.EASE_EXIT))
        anim.setStartValue(start)
        anim.setEndValue(target)
        arrow_start = self._collapse_btn._progress

        def frame(_value):
            t = anim.easingCurve().valueForProgress(anim.currentTime() / max(1, anim.duration()))
            self._collapse_btn.set_progress(arrow_start + (float(expanding) - arrow_start) * t)
            self._emit_height_chain()

        anim.valueChanged.connect(frame)
        anim.finished.connect(lambda: self._on_list_anim_done(expanding))
        anim.start()

    def _on_list_anim_done(self, expanding: bool) -> None:
        anim = self._list_anim
        self._list_anim = None
        if anim is not None:
            anim.deleteLater()
        self._collapse_btn.set_progress(float(expanding))
        self._list_natural_h = 0
        wrap = self._list_wrap
        if expanding:
            wrap.setMaximumHeight(_QWIDGETSIZE_MAX)  # 放开限高不二次跳变
        else:
            wrap.hide()
            wrap.setMaximumHeight(_QWIDGETSIZE_MAX)
            self._show_strip_after_collapse()
        self._emit_height_chain()

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        """动画期间手算钳后占高（宿主补偿取 max(sizeHint, height)）

        maximumHeight 只钳 height 不钳布局 sizeHint：不重写的话展开第一帧
        宿主就把卡片拉到全高，标题先跳后动画（实测抖动根因）。布局自然高
        在子项受钳时不可信，故按可见子项手算：header + spacing + 列表(钳)。
        """
        anim = self._list_anim
        if anim is None or anim.state() != QAbstractAnimation.Running:
            return super().sizeHint()
        lay = self.layout()
        margins = lay.contentsMargins() if lay is not None else QMargins(0, 0, 0, 0)
        spacing = lay.spacing() if lay is not None else 0
        h = self._header.sizeHint().height()
        if self._list_wrap.isVisible():
            h += spacing + max(0, int(self._list_wrap.maximumHeight()))
        if self._thumb_strip.isVisible():
            h += spacing + self._thumb_strip.height()
        return QSize(super().sizeHint().width(), max(1, h + margins.top() + margins.bottom()))

    def _show_strip_after_collapse(self) -> None:
        """折叠动画收尾：画廊回归 + 解码调度（高度已在动画前算好，切换等高无缝）"""
        # 折叠带与清单互斥：折叠看缩略图，展开看完整行
        self._thumb_strip.setVisible(self._collapsed and self._strip_layout.count() > 0)
        if self._collapsed:
            self._schedule_strip_decode()

    def _emit_height_chain(self) -> None:
        """高度链对账：布局失效 + 宿主补偿（动画逐帧调用，值单调不抖）"""
        lay = self.layout()
        if lay is not None:
            lay.invalidate()
        self.updateGeometry()
        self.heightChanged.emit()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        """可见瞬间对账高度（欠账补 emit，契约同 InlineTodoPanel.showEvent）"""
        super().showEvent(event)
        if self._strip_needs_rebuild():
            self._rebuild_thumb_strip()
        lay = self.layout()
        if lay is not None:
            lay.invalidate()
        self.updateGeometry()
        self._schedule_strip_decode()
        if not self._collapsed:
            self._schedule_thumb_decode()
        self.heightChanged.emit()

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt 命名
        """缩略图带实际拿到宽度后重算槽位。

        构造/初次挂载时 ``_thumb_strip`` 还是默认宽度，update_artifacts 建的
        是「空槽 +N」布局；宿主布局完成后的 resize 不经过面板 resizeEvent，
        必须监听子控件自身，否则要等一次折叠/展开才恢复缩略图。
        """
        if obj is self._thumb_strip and event.type() == QEvent.Resize:
            if self._strip_needs_rebuild():
                self._rebuild_thumb_strip()
                self._emit_height_chain()
        return super().eventFilter(obj, event)

    def _strip_needs_rebuild(self) -> bool:
        if not (self._collapsed or self._tabbed):
            return False
        count = sum(1 for it in self._items if it["kind"] in _GALLERY_KINDS)
        if not count:
            return False
        return (
            self._collapsed_slot_count(count) != self._strip_slot_count
            or self._strip_block_side() != self._strip_side
        )

    # ── 数据 ──

    def update_items(self, items: List[Dict[str, Any]]) -> None:
        """宿主通用契约：增量合并推送（同路径原位更新、新路径追加、保序）

        ★ 不替换：同轮多次工具产出与异步回填每次只带增量，整体替换会把先到
        的条目顶掉（2026-11 修）。空列表不清空，显式清空走 ``clear_artifacts``。
        """
        if not items:
            return
        merged = self._merge_items(self._items, items)
        self.update_artifacts(merged)

    def restore_items(self, items: List[Dict[str, Any]]) -> None:
        """宿主通用契约：会话重载历史回填（从 tool 消息的 artifacts 字段重建）"""
        self.update_items(items)

    @staticmethod
    def _merge_items(current, incoming) -> List[Dict[str, Any]]:
        """按 path 合并：同路径原位替换，新路径追加（保持首次出现顺序）"""
        merged = list(current or [])
        index = {}
        for i, item in enumerate(merged):
            if isinstance(item, dict) and item.get("path"):
                index[str(item["path"])] = i
        for raw in incoming or []:
            if not isinstance(raw, dict):
                continue
            path = str(raw.get("path") or "").strip()
            if not path:
                continue
            item = dict(raw)
            item["path"] = path
            pos = index.get(path)
            if pos is None:
                index[path] = len(merged)
                merged.append(item)
            else:
                merged[pos] = item
        return merged

    def update_artifacts(self, items: List[Dict[str, Any]]) -> None:
        """刷新成果列表（幂等：同签名跳过；同路径去重保序；坏条目静默丢弃）"""
        normalized: List[Dict[str, Any]] = []
        seen_paths: set = set()
        for raw in items or []:
            item = _normalize_item(raw)
            if item is None:
                continue
            key = item["path"]
            if key in seen_paths:
                continue
            seen_paths.add(key)
            normalized.append(item)
        if not normalized:
            self._items = []
            self._last_sig = None
            self._show_all = False
            self._gallery_expanded = False
            self._clear_items()
            self._clear_strip()
            self._thumb_strip.setVisible(False)
            self._header.set_extra("")
            self.hide()
            self.heightChanged.emit()
            return

        sig = repr([(it["path"], it["size"], it["kind"], it["name"], it["caption"], it["description"]) for it in normalized])
        if sig == self._last_sig and self._items:
            return
        self._last_sig = sig
        self._items = normalized
        self._rebuild()
        self.show()
        self._header.set_extra(f"{len(normalized)} 项")
        lay = self.layout()
        if lay is not None:
            lay.invalidate()
        self.updateGeometry()
        self.heightChanged.emit()

    def clear_artifacts(self) -> None:
        """清空（实例保留，仅隐藏——面板随卡片存活，重建时直接复用）"""
        self._items = []
        self._last_sig = None
        self._show_all = False
        self._gallery_expanded = False
        self._pending_thumbs = []
        self._clear_items()
        self._clear_strip()
        self._thumb_strip.setVisible(False)
        self._header.set_extra("")
        self.hide()
        self.heightChanged.emit()

    def _clear_items(self) -> None:
        """彻底摘除旧条目（setParent(None) 防残影，同 InlineTodoPanel._clear_items）"""
        # 解码队列一并清空：旧 label 即将销毁，残留队列会让分帧解码摸到死壳
        self._pending_thumbs = []
        while self._list_layout.count():
            item = self._list_layout.takeAt(0)
            w = item.widget()
            if w is None:
                continue
            w.setParent(None)
            w.deleteLater()

    def _list_available_width(self) -> int:
        """展开列表内容宽：卡片左右各 8px 内边距"""
        return max(0, self.width() - 16)

    def _list_column_count(self) -> int:
        """按可用宽算网格列数：列宽不低于 _LIST_MIN_COL_W，最多 _LIST_MAX_COLS"""
        width = self._list_available_width()
        cols = (width + _LIST_COL_GAP) // (_LIST_MIN_COL_W + _LIST_COL_GAP)
        return max(1, min(_LIST_MAX_COLS, int(cols)))

    def _visible_item_count(self) -> int:
        n = len(self._display_items())
        return n if self._show_all else min(n, MAX_VISIBLE_ITEMS)

    def _effective_list_cols(self, item_count: Optional[int] = None) -> int:
        """实际使用列数不超过可见条目数：单个成果铺满整行"""
        if item_count is None:
            item_count = self._visible_item_count()
        if self._tabbed or item_count <= 0:
            return 1
        return max(1, min(self._list_column_count(), item_count))

    def _rebuild(self) -> None:
        self._rebuild_thumb_strip()
        self._rebuild_rows()
        if not self._collapsed:
            self._schedule_thumb_decode()

    def _needs_list_reflow(self):
        cols = self._effective_list_cols()
        return cols != self._list_cols or self._compact_actions != self._use_icon_actions(cols)

    def _use_icon_actions(self, cols):
        return cols > 1 or (self._tabbed and self.width() < 260 + 8 * scale_font_size(Style.DETAIL))

    def _rebuild_rows(self) -> None:
        """按当前宽度重排展开行：窄时单列，宽时多列网格；单条铺满整行"""
        self._clear_items()
        display_items = self._display_items()
        if self._tabbed:
            display_items = [item for item in display_items if item["kind"] not in _GALLERY_KINDS]
            self._list_wrap.setVisible(bool(display_items))
        visible = display_items if self._show_all else display_items[:MAX_VISIBLE_ITEMS]
        cols = self._effective_list_cols(len(visible))
        self._list_cols = cols
        self._compact_actions = self._use_icon_actions(cols)
        for c in range(_LIST_MAX_COLS):
            self._list_layout.setColumnStretch(c, 1 if c < cols else 0)
        for idx, item in enumerate(visible):
            self._list_layout.addWidget(self._build_row(item, compact=self._compact_actions), idx // cols, idx % cols)
        overflow = len(display_items) - len(visible)
        if overflow > 0:
            if self._tabbed:
                more = QPushButton(f"展开其余 {overflow} 项成果", self._list_wrap)
                Style.style_more(more, False)
                more.clicked.connect(self._expand_all)
            else:
                more = QLabel(f"… 还有 {overflow} 项，点击展开全部", self._list_wrap)
                more.setStyleSheet(f"QLabel {{ {Style.text_css(secondary=True)} border: none; padding: 4px 12px; }}")
                more.mousePressEvent = lambda _ev: self._expand_all()
            more.setCursor(Qt.PointingHandCursor)
            more.setToolTip("展开全部成果条目")
            overflow_row = (len(visible) + cols - 1) // cols
            self._list_layout.addWidget(more, overflow_row, 0, 1, cols, Qt.AlignLeft)

    def _expand_all(self) -> None:
        """「还有 N 项」点击：取消截断重排（单向，数据更新后保持全量）"""
        if self._show_all:
            return
        self._show_all = True
        self._rebuild()
        lay = self.layout()
        if lay is not None:
            lay.invalidate()
        self.updateGeometry()
        self.heightChanged.emit()

    def _display_items(self) -> List[Dict[str, Any]]:
        """返回当前选项对应的展示顺序，保留原始成果顺序作为默认。"""
        if self._sort_mode == "name":
            return sorted(self._items, key=lambda item: str(item.get("name") or "").casefold())
        return list(self._items)

    def _show_options_menu(self) -> None:
        """打开成果列表选项菜单，切换排序方式并立即刷新当前列表。"""
        menu = QMenu(self)
        menu.setStyleSheet(
            f"QMenu {{ background: {Colors.CARD_BG.format(alpha=255)};"
            f" border: 1px solid {Colors.BORDER}; border-radius: {BorderRadius.MD}; padding: 4px; }}"
            f" QMenu::item {{ color: {Colors.TEXT_PRIMARY}; padding: 7px 18px;"
            f" border-radius: {BorderRadius.SM}; {get_font_family_css()} {font_size_css(12)}; }}"
            f" QMenu::item:selected {{ background: {Colors.HOVER_BG}; }}"
        )
        self._add_sort_actions(menu)
        button = self._header._options_btn
        menu.exec_(button.mapToGlobal(button.rect().bottomLeft()))
        menu.deleteLater()

    def _add_sort_actions(self, menu):
        for mode, label in (("added", "按添加顺序"), ("name", "按名称排序")):
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(self._sort_mode == mode)
            action.triggered.connect(lambda checked=False, m=mode: self._set_sort_mode(m))

    def _set_sort_mode(self, mode: str) -> None:
        if mode not in ("added", "name") or mode == self._sort_mode:
            return
        self._sort_mode = mode
        self._rebuild()
        self.updateGeometry()
        self.heightChanged.emit()

    # ── 折叠态缩略图带 ──

    def _clear_strip(self) -> None:
        self._pending_strip_thumbs = []
        while self._strip_layout.count():
            item = self._strip_layout.takeAt(0)
            w = item.widget()
            if w is None:
                continue
            w.setParent(None)
            w.deleteLater()

    def _strip_content_width(self) -> int:
        """画廊容器去掉左右内边距后的可用内容宽"""
        strip_w = self._thumb_strip.width()
        if strip_w <= 32:
            # 尚未完成布局（构造期 / 未 show）：按常见会话宽度兜底
            strip_w = 420
        return max(0, strip_w - 2 * _COLLAPSED_PAD_X - 2 * _COLLAPSED_BORDER)

    def _strip_block_side(self) -> int:
        """单格边长在极窄栏缩到内容可用宽，确保单图可见。"""
        return max(24, min(_COLLAPSED_THUMB, self._strip_content_width()))

    def _dpr(self) -> float:
        """当前 DPR（qtbot/无窗口环境回退 1.0）"""
        try:
            return max(1.0, float(self.devicePixelRatioF()))
        except (AttributeError, RuntimeError):
            return 1.0

    def _build_strip_thumb(self, item: Dict[str, Any]) -> QLabel:
        """图片、动图和视频共享画廊尺寸、拖拽和右键菜单。"""
        path = item["path"]
        side = self._strip_block_side()
        desc = str(item.get("description") or "").strip()
        kind = item["kind"]
        if kind == "video":
            duration = (item.get("meta") or {}).get("duration")
            thumb = _VideoThumb(self._thumb_strip, f"{duration}s" if duration else "")
        elif path.lower().endswith(".gif"):
            thumb = _GifThumb(self._thumb_strip, path)
        else:
            thumb = _BorderedThumbLabel(self._thumb_strip)
        thumb.setObjectName("artifactThumbnail")
        thumb.setFixedSize(side, side)
        thumb.setAlignment(Qt.AlignCenter)
        thumb.setCursor(Qt.PointingHandCursor)
        tip = item["name"]
        if desc:
            tip += f"\n{desc}"
        action = "单击播放" if kind == "video" else "单击预览"
        tip += f"\n{_KIND_LABEL[kind]} · {action}，左键拖拽可引用到其他应用"
        thumb.setToolTip(tip)
        strip_radius = int(BorderRadius.MD.rstrip("px"))
        pix = self._thumb_pixmaps.get(_thumb_key(path, side, side, self._dpr(), strip_radius))
        if pix is not None and not pix.isNull():
            thumb.setPixmap(pix)
        else:
            if kind != "video":
                thumb.setText("…")
            self._pending_strip_thumbs.append((thumb, path, side, side))
        thumb.setAccessibleName(item["name"])
        thumb.mousePressEvent = lambda ev: self._on_row_press(ev, path, kind, thumb)
        thumb.mouseReleaseEvent = lambda ev: self._on_row_release(ev, path, kind, thumb)
        thumb.mouseMoveEvent = lambda ev: self._on_row_move(ev, path, thumb)
        return thumb

    def _toggle_gallery(self, event) -> None:
        if event.button() != Qt.LeftButton:
            return
        if not self._tabbed:
            self._on_collapse_clicked()
            return
        # 共用面板没有独立折叠标题，+N 只切换图片网格，不触碰宿主的标签和文件行。
        self._gallery_expanded = not self._gallery_expanded
        self._rebuild_thumb_strip()
        self._emit_height_chain()

    def _rebuild_thumb_strip(self) -> None:
        """独立面板折叠时保留一排大图，共用面板可原地展开多排。"""
        self._clear_strip()
        media = [it for it in self._display_items() if it["kind"] in _GALLERY_KINDS]
        if not media:
            self._gallery_expanded = False
            self._thumb_strip.hide()
            self._strip_slot_count = 0
            return
        slots = self._collapsed_slot_count(len(media))
        self._strip_slot_count = slots
        self._strip_side = side = self._strip_block_side()
        columns = max(1, slots)
        overflow = len(media) > slots
        visible = max(0, slots - 1) if overflow and not self._gallery_expanded else len(media)
        for index, item in enumerate(media[:visible]):
            thumb = self._build_strip_thumb(item)
            self._strip_layout.addWidget(thumb, index // columns, index % columns, Qt.AlignVCenter)
        if overflow:
            rest = len(media) - visible
            more = QLabel(f"+{rest}" if rest else "收起", self._thumb_strip)
            more.setObjectName("artifactOverflow")
            more.setFixedSize(side, side)
            more.setAlignment(Qt.AlignCenter)
            more.setCursor(Qt.PointingHandCursor)
            unit = "项媒体" if any(it["kind"] == "video" for it in media) else "张图片"
            more.setToolTip(f"还有 {rest} {unit}，点击展开全部" if rest else "收起")
            more.mousePressEvent = self._toggle_gallery
            self._strip_layout.addWidget(more, visible // columns, visible % columns, Qt.AlignVCenter)
        rows = (self._strip_layout.count() + columns - 1) // columns
        margins = self._thumb_strip.layout().contentsMargins()
        height = rows * side + (rows - 1) * _COLLAPSED_GAP + margins.top() + margins.bottom()
        self._thumb_strip.setFixedHeight(height + 2 * _COLLAPSED_BORDER)
        self._style_strip()
        self._thumb_strip.setVisible(self._tabbed or self._collapsed)
        self._schedule_strip_decode()

    # ── 条目行 ──

    def _build_row(self, item: Dict[str, Any], compact: bool = False) -> QFrame:
        row = QFrame(self._list_wrap)
        row.setObjectName("artifactItem")
        row.setProperty("artifactKind", item["kind"])
        desc_text = str(item.get("description") or "").strip()
        lay = QHBoxLayout(row)
        if self._tabbed:
            Style.layout_row(lay, Style.LEADING)
            # 按钮自带点击留白，末尾图标与变更列表箭头对齐。
            margins = lay.contentsMargins()
            margins.setRight(0)
            lay.setContentsMargins(margins)
        else:
            lay.setContentsMargins(8, 6, 8, 6)
            lay.setSpacing(10)
            if not desc_text:
                row.setFixedHeight(_LIST_ROW_H)

        kind = item["kind"]
        path = item["path"]

        # 合并后预览和状态图标共用左侧列，独立画廊仍用原图尺寸。
        duration = ""
        side = Style.LEADING if self._tabbed else _THUMB_W
        if kind == "image":
            thumb = QLabel(row)
            thumb.setObjectName("artifactRowThumb")
            thumb.setFixedSize(side, side)
            thumb.setAlignment(Qt.AlignCenter)
            pix = self._thumb_pixmaps.get(_thumb_key(path, side, side, self._dpr()))
            if pix is not None and not pix.isNull():
                thumb.setPixmap(pix)
            else:
                thumb.setText("…")
                # 折叠态也入队但不调度（_decode_next_thumb 检查折叠态即停）；
                # 展开切换时 _on_collapse_clicked 统一调度。此前版本折叠态
                # 直接剔除队列，导致「先推数据后展开」的场景缩略图永不解码。
                self._pending_thumbs.append((thumb, path, side, side))
        elif kind == "video":
            meta = item.get("meta") or {}
            if meta.get("duration"):
                duration = f"{meta['duration']}s"
            thumb = _VideoThumb(row, duration)
            thumb.setObjectName("artifactRowThumb")
            thumb.setFixedSize(side, side)
            thumb.setAlignment(Qt.AlignCenter)
            self._pending_thumbs.append((thumb, path, side, side))
        elif self._tabbed:
            thumb = QLabel(row)
            thumb.setObjectName("artifactFileIcon")
            thumb.setFixedSize(side, side)
            thumb.setAlignment(Qt.AlignCenter)
        else:
            thumb = _KindBadge(kind, row)
        lay.addWidget(thumb)

        name = ElidedLabel(item["name"], row)
        name.setToolTip("")
        name.setObjectName("artifactName")
        name.setTextFormat(Qt.PlainText)
        size_text = _human_size(item.get("size"))
        if self._tabbed:
            # 文件名优先，说明使用剩余宽度。扩展名已有文件类型，大小整段显示或让位。
            name.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
            name.setMinimumWidth(60)
            lay.addWidget(name)
            if desc_text and not compact:
                note = ElidedLabel(desc_text, row, elide_mode=Qt.ElideRight)
                note.setTextFormat(Qt.PlainText)
                note.setObjectName("artifactDescription")
                note.setToolTip("")
                lay.addWidget(note, 1)
            else:
                lay.addStretch(1)
            if size_text and not compact:
                size_label = QLabel(size_text, row)
                size_label.setObjectName("artifactMeta")
                size_label.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
                lay.addWidget(size_label)
        else:
            text_col = QVBoxLayout()
            text_col.setSpacing(2)
            text_col.addWidget(name)
            if desc_text:
                desc = _ClampedTextLabel(desc_text, row, max_lines=2, font_px=Style.DETAIL)
                desc.setObjectName("artifactDescription")
                desc.set_text_color(Colors.REALTIME_TEXT_SECONDARY)
                desc.heightChanged.connect(lambda r=row, d=desc: self._on_row_height_changed(r, d))
                text_col.addWidget(desc)
            meta_bits = [_KIND_LABEL.get(kind, "文件")]
            if item.get("width") and item.get("height"):
                meta_bits.append(f"{item['width']}×{item['height']}")
            if size_text:
                meta_bits.append(size_text)
            meta = ElidedLabel(" · ".join(meta_bits), row)
            meta.setToolTip("")
            meta.setObjectName("artifactMeta")
            text_col.addWidget(meta)
            lay.addLayout(text_col, stretch=1)

        for label, icon, tip, action in (
            ("打开", "eye", "打开成果", lambda: self._on_row_activate(path, kind)),
            ("文件夹", "folder", "打开所在文件夹", lambda: self._reveal_in_folder(path)),
        ):
            button = QPushButton("" if compact or self._tabbed else label, row)
            button.setObjectName("artifactActionButton")
            button.setProperty("actionIcon", icon)
            button.setAccessibleName(tip)
            button.setCursor(Qt.PointingHandCursor)
            button.setToolTip(tip)
            button.setIconSize(QSize(14, 14))
            if self._tabbed:
                button.setFixedSize(30, 26)
            button.clicked.connect(action)
            lay.addWidget(button)

        details = [size_text, duration]
        if item.get("width") and item.get("height"):
            details.append(f"{item['width']}×{item['height']}")
        tip = f"{path}\n（双击打开，左键拖拽可引用到其他应用，右键更多操作）"
        if self._tabbed and any(details):
            tip = " · ".join(filter(None, details)) + "\n" + tip
        if desc_text:
            tip = f"{desc_text}\n{tip}"
        row.setToolTip(tip)
        row.setCursor(Qt.PointingHandCursor)

        if kind not in _GALLERY_KINDS:
            row.mouseDoubleClickEvent = lambda ev, p=path, k=kind: self._on_row_activate(p, k)
        row.mousePressEvent = lambda ev, p=path, k=kind, r=row: self._on_row_press(ev, p, k, r)
        row.mouseReleaseEvent = lambda ev, p=path, k=kind, r=row: self._on_row_release(ev, p, k, r)
        row.mouseMoveEvent = lambda ev, p=path, r=row: self._on_row_move(ev, p, r)
        row.setContextMenuPolicy(Qt.CustomContextMenu)
        self._style_row(row)
        if desc_text and not self._tabbed:
            # 固定为「名称 + 说明两行 + meta」的完整高度，宽度收缩导致说明
            # 1→2 行时不需要再向父布局要高度，避免瞬间重叠
            row.setFixedHeight(self._desc_row_height(row, desc))
        return row

    @staticmethod
    def _scaled_text_height(px: int) -> int:
        font = get_unified_font(px)
        font.setPixelSize(scale_font_size(px))
        return QFontMetrics(font).height()

    def _desc_row_height(self, row: QWidget, desc: _ClampedTextLabel) -> int:
        """带说明行的固定高度：按当前实际字号的说明行高度 + 名称/meta 度量"""
        metric_h = (
            12
            + self._scaled_text_height(Style.TITLE)
            + desc._line_h * desc._max_lines
            + self._scaled_text_height(Style.DETAIL)
            + 8
        )
        hint_h = 0
        if row.layout() is not None:
            row.layout().invalidate()
            hint_h = row.layout().sizeHint().height()
        return max(_LIST_ROW_H_WITH_DESC, metric_h, hint_h)

    def _on_row_height_changed(self, row: QWidget, desc: Optional[_ClampedTextLabel] = None) -> None:
        """说明折行/字体变化：固定行高随行高变化，并通知宿主高度链"""
        if self._tabbed:
            row.layout().invalidate()
        elif desc is not None:
            row.setFixedHeight(self._desc_row_height(row, desc))
        elif row.layout() is not None:
            row.setFixedHeight(max(_LIST_ROW_H_WITH_DESC, row.layout().sizeHint().height()))
        row.updateGeometry()
        list_layout = self._list_wrap.layout()
        if list_layout is not None:
            list_layout.invalidate()
        lay = self.layout()
        if lay is not None:
            lay.invalidate()
        self.updateGeometry()
        if self._list_wrap.isVisible():
            self.heightChanged.emit()

    def _on_row_press(self, ev: QMouseEvent, path: str, kind: str, row: QFrame) -> None:
        """左键按下只记拖拽起点；单击预览改到抬起（否则一按就预览，拖不走）"""
        if ev.button() == Qt.LeftButton:
            self._drag_press_pos = ev.pos()
            self._drag_started = False
        elif ev.button() == Qt.RightButton:
            self._show_context_menu(ev.globalPos(), path, kind)

    def _on_row_release(self, ev: QMouseEvent, path: str, kind: str, row: QFrame) -> None:
        started = self._drag_started
        self._drag_press_pos = None
        self._drag_started = False
        if ev.button() == Qt.LeftButton and not started and kind in _GALLERY_KINDS:
            self._on_row_activate(path, kind)

    def _on_row_move(self, ev: QMouseEvent, path: str, row: QWidget) -> None:
        """左键按住移动超阈值 → 起拖（mime urls，可拖到资源管理器/聊天窗口）"""
        if self._drag_press_pos is None or not (ev.buttons() & Qt.LeftButton):
            return
        from PyQt5.QtWidgets import QApplication

        if (ev.pos() - self._drag_press_pos).manhattanLength() < QApplication.startDragDistance():
            return
        # 只起拖一次：清空起点后，同一手势内的后续 move 全部短路
        self._drag_press_pos = None
        drag = self._make_drag(path, row)
        if drag is None:
            return
        self._drag_started = True
        try:
            drag.exec_(Qt.CopyAction)
        except RuntimeError:
            pass

    def _make_drag(self, path: str, row: QWidget):
        """构造文件拖拽对象（独立方法，便于单测直接校验 mimeData）"""
        if not path or not os.path.exists(path):
            return None
        from PyQt5.QtCore import QMimeData
        from PyQt5.QtGui import QDrag

        drag = QDrag(self)
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(path)])
        drag.setMimeData(mime)
        try:
            # 优先用已裁圆角的行内缩略图（40×40），避免 grab 直角/透明角黑边；
            # 无缩略图（视频/文本行）时对 grab 结果做同款圆角裁切。
            thumb = row.findChild(QLabel, "artifactRowThumb")
            pix = thumb.pixmap() if thumb is not None else None
            if pix is None or pix.isNull():
                raw = row.grab()
                if raw.isNull():
                    return drag
                width = min(240, max(64, raw.width()))
                pix = raw.scaledToWidth(width, Qt.SmoothTransformation)
            radius = int(BorderRadius.SM.rstrip("px"))
            pix = _rounded_cover(pix, pix.width(), pix.height(), radius)
            if not pix.isNull():
                drag.setPixmap(pix)
        except (RuntimeError, AttributeError):
            pass
        return drag

    def _on_row_activate(self, path: str, kind: str) -> None:
        """静态图片走内置预览，动图与视频交给支持播放的 file.open。

        与消息卡片里点工具参数文件走同一条链路：装了 file-tree 这类接管方时，
        代码 / md / 图片直接开在应用内预览页，不跳出应用。
        """
        if kind == "image" and not path.lower().endswith(".gif"):
            self.previewImageRequested.emit(path)
            return
        self._open_with_opener_chain(path)

    @staticmethod
    def _open_with_opener_chain(path: str) -> None:
        """经能力池 file.open 打开：插件接管优先，无人接管自动降级系统程序

        ⚠️ 不直接 import 宿主注册表：插件与主程序之间的唯一调用入口是能力池。
        能力不可用（未声明 / 未注册）时才用本机兜底，保证点得动。
        """
        try:
            from drifox_zero.sdk import caps_for

            api = caps_for("file.open", plugin="artifacts-manager", surface="ui")
            if api is not None:
                api["open"](path)
                return
        except Exception:
            pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _show_context_menu(self, global_pos, path: str, kind: str) -> None:
        """右键菜单（主题样式与 TabPanel._build_context_menu 同款：运行时插值 QSS，

        裸 QMenu 不吃全局主题样式，深色主题下整块全黑——必须显式套。）
        """

        menu = QMenu(self)
        menu.setStyleSheet(f"""
            QMenu {{
                background: {Colors.CARD_BG.format(alpha=255)};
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
            QMenu::separator {{
                height: 1px;
                background: {Colors.BORDER};
                margin: 4px 8px;
            }}
        """)
        if kind == "image" and not path.lower().endswith(".gif"):
            act_preview = menu.addAction("预览")
            act_preview.triggered.connect(lambda: self._on_row_activate(path, kind))
            menu.addSeparator()
        act_open = menu.addAction("打开文件")
        act_open.triggered.connect(lambda: self._open_with_opener_chain(path))
        act_folder = menu.addAction("打开所在文件夹")
        act_folder.triggered.connect(lambda: self._reveal_in_folder(path))
        act_copy = menu.addAction("复制路径")
        act_copy.triggered.connect(lambda: self._copy_path(path))
        if self._tabbed and len(self._items) > 1:
            menu.addSeparator()
            self._add_sort_actions(menu)
        menu.exec_(global_pos)
        menu.deleteLater()

    def _reveal_in_folder(self, path: str) -> None:
        """资源管理器定位文件（Windows explorer /select；其余平台打开父目录）"""
        if not path or not os.path.exists(path):
            return
        import subprocess
        import sys

        if sys.platform == "win32":
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(path) or "/"))

    def _copy_path(self, path: str) -> None:
        from PyQt5.QtWidgets import QApplication

        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(path)

    def _style_row(self, row: QFrame) -> None:
        row.setStyleSheet(f"""
            {Style.row_css("artifactItem")}
            QLabel#artifactName {{ {Style.text_css()} font-weight: 400; border: none; }}
            QLabel#artifactMeta, QLabel#artifactDescription {{ {Style.text_css(secondary=True)} border: none; }}
            QLabel#artifactFileIcon, QLabel#artifactRowThumb {{ background: transparent; border: none; }}
            {Style.action_css("QPushButton#artifactActionButton")}
        """)
        glyph = row.findChild(QLabel, "artifactFileIcon")
        if glyph is not None:
            glyph.setPixmap(Style.icon("upload-file", Style.ICON).pixmap(Style.ICON, Style.ICON))
        for button in row.findChildren(QPushButton, "artifactActionButton"):
            button.setIcon(Style.icon(button.property("actionIcon")))

    # ── 缩略图分帧解码 ──

    def _schedule_thumb_decode(self) -> None:
        """展开态逐帧解码缩略图：每拍一张让出事件循环，多张 4K 图不卡 UI"""
        if not self._pending_thumbs:
            return
        QTimer.singleShot(0, self._decode_next_thumb)

    def _decode_next_thumb(self) -> None:
        # 队首不可见（如刚又被折叠）就先不取：pop 掉会永久丢掉这张的解码机会，
        # 再展开时队列已空 → 缩略图永驻占位符。
        if self._collapsed or not self._pending_thumbs:
            return
        label, path, w, h = self._pending_thumbs[0]
        if not label.isVisible():
            return
        self._pending_thumbs.pop(0)
        self._apply_thumb(label, path, w, h)
        if self._pending_thumbs:
            QTimer.singleShot(10, self._decode_next_thumb)

    def _schedule_strip_decode(self) -> None:
        """折叠态缩略图带解码（与列表队列分离，互不阻塞）"""
        if not self._pending_strip_thumbs:
            return
        QTimer.singleShot(0, self._decode_next_strip_thumb)

    def _decode_next_strip_thumb(self) -> None:
        if self._thumb_strip.isHidden() or not self._pending_strip_thumbs:
            return
        label, path, w, h = self._pending_strip_thumbs[0]
        if not label.isVisible():
            return
        self._pending_strip_thumbs.pop(0)
        self._apply_thumb(label, path, w, h)
        if self._pending_strip_thumbs:
            QTimer.singleShot(10, self._decode_next_strip_thumb)

    def _apply_thumb(self, label: QLabel, path: str, w: int = _THUMB_W, h: int = _THUMB_H) -> None:
        """解码并回填（缓存命中直接复用；失败显示类型徽标不报错）"""
        dpr = self._dpr()
        radius = int(
            (BorderRadius.MD if isinstance(label, _BorderedThumbLabel) else BorderRadius.SM).rstrip("px")
        )
        try:
            key = _thumb_key(path, w, h, dpr, radius)
            pix = self._thumb_pixmaps.get(key)
            if pix is None and isinstance(label, _VideoThumb):
                label.load_poster(path, self._thumb_pixmaps, key)
                return
            if pix is None:
                pix = self._load_thumb(path, w, h, radius)
                if pix is not None and not pix.isNull():
                    self._thumb_pixmaps[key] = pix
            if not label.isVisible():
                return
            if pix is not None and not pix.isNull():
                label.setPixmap(pix)
            else:
                # 文件已清理/不存在：显示类型徽标而非无解释的 ✕（64 方格内 10 档/600 居中，不贴边）
                label.setText(_KIND_META["image"][0])
                f = label.font()
                f.setPixelSize(scale_font_size(10))
                f.setBold(True)
                label.setFont(f)
                label.setToolTip(f"{path}\n文件已不存在或无法读取（可能已被清理）")
        except (OSError, RuntimeError):
            pass

    def _load_thumb(
        self, path: str, w: int = _THUMB_W, h: int = _THUMB_H, radius: Optional[int] = None
    ) -> Optional[QPixmap]:
        """按缩略尺寸解码并做 cover + 圆角（方向 C 固定方格）

        SVG 直接按物理像素渲染，避免小图标先变成低分辨率位图再被放大。
        """
        dpr = self._dpr()
        if path.lower().endswith(".svg"):
            reader = QImageReader(path)
            size = reader.size()
            if size.isValid():
                reader.setScaledSize(size.scaled(round(w * dpr), round(h * dpr), Qt.KeepAspectRatioByExpanding))
            source = QPixmap.fromImage(reader.read())
        else:
            source = QPixmap(path)
        if source.isNull():
            return None
        if radius is None:
            radius = int(BorderRadius.SM.rstrip("px"))
        return _rounded_cover(source, w, h, radius, dpr)

    # ── 主题 ──

    def refresh_style(self) -> None:
        self._header.refresh_style()
        self._style_strip()
        for i in range(self._list_layout.count()):
            w = self._list_layout.itemAt(i).widget()
            if isinstance(w, QFrame) and w.objectName() == "artifactItem":
                self._style_row(w)
        # 徽标/角标是行/缩略图的子控件，旧实现按行根节点遍历永远命中不到
        for badge in self.findChildren(_KindBadge):
            badge.refresh_style()
        # 说明是自绘控件，不走 QSS，颜色在这里统一刷新
        for label in self.findChildren(_ClampedTextLabel):
            if label.objectName() == "artifactStripDescription":
                label.set_text_color(Colors.TEXT_MUTED)
            else:
                label.set_text_color(Colors.REALTIME_TEXT_SECONDARY)

    def _style_strip(self) -> None:
        """折叠时只有单张图片带边框，展开后的文件列表保留独立底色。"""
        border = _derived_card_border()
        card_css = (
            f"background: {Colors.CARD_BG.format(alpha=250)};"
            f" border: 1px solid {border}; border-radius: {BorderRadius.MD};"
        )
        self._thumb_strip.setStyleSheet("QFrame#artifactStripCard { background: transparent; border: none; }")
        if self._tabbed:
            card_css = "background: transparent; border: none;"
        self._list_wrap.setStyleSheet(f"QFrame#artifactListCard {{ {card_css} }}")
        self._summary_label.setStyleSheet(
            f"QLabel#artifactSummary {{ color: {Colors.TEXT_MUTED}; background: transparent;"
            f" {get_font_family_css()} {font_size_css(11)}; padding: 0 2px; }}"
        )
        for lab in self._thumb_strip.findChildren(QLabel):
            name = lab.objectName()
            if name == "artifactThumbnail":
                lab.setStyleSheet(
                    f"QLabel#artifactThumbnail {{ background: {Colors.HOVER_BG};"
                    f" border: none; border-radius: {BorderRadius.MD}; }}"
                )
                if isinstance(lab, _BorderedThumbLabel):
                    lab.set_border_colors(_with_alpha(Colors.TEXT_PRIMARY, 45), Colors.BORDER_ACCENT)
            elif name == "artifactOverflow":
                lab.setStyleSheet(
                    f"QLabel#artifactOverflow {{ color: {Colors.TEXT_SECONDARY};"
                    f" background: transparent; border: 1px dashed {Colors.BORDER};"
                    f" border-radius: {BorderRadius.MD}; {get_font_family_css()} {font_size_css(12)};"
                    f" font-weight: 600; }}"
                )
