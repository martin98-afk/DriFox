# -*- coding: utf-8 -*-
"""文件预览页 — 图片 / 文本类文件的卡片内预览

功能：
- 类型判定：图片（按 Qt 实际支持的格式）/ 文本（后缀白名单）/ 其他（交默认程序）
- 图片：适应窗口为基准，Ctrl+滚轮或按钮缩放，左键拖动平移，双击复位
- 文本：只读 + 等宽字体 + 左侧行号区
- 限流：超大文本只显示前 N 行，超大图片按长边缩放载入，超标文件拒绝预览

设计约束（闭包）：
- 不导入 plugins.session_backend.core / plugins.qt_frontend.widgets 内部的任何模块（与 cards.py / tree_widget.py 同规则）
- 纯 PyQt5 + 插件 SDK，文件读写走 stdlib
"""

import base64
import csv
import hashlib
import json
import math
import os
import re
import stat
import struct
import sys
import tempfile
import zipfile
from bisect import bisect_left
from functools import lru_cache
from html import escape as _html_escape
from typing import Callable, Optional, Tuple
from urllib.parse import quote
from xml.etree import ElementTree as _ET

from loguru import logger
from PyQt5.QtCore import (
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QRegularExpression,
    QSize,
    QSizeF,
    Qt,
    QTimer,
    QUrl,
    pyqtSignal,
    pyqtSlot,
)
from PyQt5.QtGui import (
    QBrush,
    QColor,
    QDesktopServices,
    QFont,
    QFontDatabase,
    QIcon,
    QImage,
    QImageReader,
    QKeySequence,
    QMovie,
    QPainter,
    QPalette,
    QPixmap,
    QSyntaxHighlighter,
    QTextBlockFormat,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
    QTextLayout,
)
from PyQt5.QtWidgets import (
    QFrame,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QShortcut,
    QSizePolicy,
    QSlider,
    QStackedLayout,
    QStackedWidget,
    QStyle,
    QTextBrowser,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
try:  # QtMultimedia 缺失时降级提示（不阻断插件导入）
    from PyQt5.QtMultimedia import QMediaContent, QMediaPlayer

    _HAS_MULTIMEDIA = True
except Exception:  # pragma: no cover
    QMediaContent = None
    QMediaPlayer = None
    _HAS_MULTIMEDIA = False
try:
    from PyQt5.QtMultimediaWidgets import QGraphicsVideoItem, QVideoWidget
except Exception:  # pragma: no cover
    QGraphicsVideoItem = None
    QVideoWidget = None
from drifox_zero.sdk import AppIcon, ChoiceSearch, TransparentToolButton, caps_for, pool_for, use

from .diffview import (
    DiffModel,
    KIND_ADD,
    KIND_CONTEXT,
    KIND_DEL,
    KIND_HUNK,
    changed_line_map_from_model,
    diff_for_path,
)
from .highlight import CodeHighlighter, analyze
from .video_cover import VideoCover, read_cover

icons = caps_for("ui.icons", plugin="file-tree", surface="ui") or AppIcon

# ── 限流阈值 ──────────────────────────────────────────────

TEXT_MAX_BYTES = 1024 * 1024  # 超过只读前 1MB

# 查找栏匹配数上限：极多的匹配逐条建 ExtraSelection 会拖慢输入响应
_FIND_MAX_HITS = 1000
# 单行长日志若不折行，Qt 在每次移动光标时都要绘制整行。
_AUTO_WRAP_CHARS = 16 * 1024
# 编辑入口快捷键：mac 用 ⌘E（Ctrl+E 是系统 emacs 行尾绑定）
_EDIT_KEY = "Meta+E" if sys.platform == "darwin" else "Ctrl+E"
_EDIT_KEY_HINT = "⌘E" if sys.platform == "darwin" else "Ctrl+E"
_SAVE_KEY_HINT = "⌘S" if sys.platform == "darwin" else "Ctrl+S"
# 显示行数上限。实测（离屏，QPlainTextEdit 全文载入）：2000 行 6ms、1 万行 33ms、
# 5 万行 213ms —— 视图本身扛得住，原 2000 行偏保守，且会造成「跳行到 3000 行却
# 静默落在第 2000 行」的失真。语法高亮另有一套阈值（highlight.py 的 256KB / 4000 行），
# 与显示上限解耦：放大显示上限不会让高亮跟着变贵。
TEXT_MAX_LINES = 20000
IMAGE_MAX_BYTES = 50 * 1024 * 1024  # 超过拒绝预览
IMAGE_MAX_PIXELS = 20_000_000  # 超过按长边缩放载入（防 300MB+ QImage 卡死）
IMAGE_MAX_SIDE = 4096

# ── 后缀集合 ──────────────────────────────────────────────

# 文本类：按后缀白名单（宁缺毋滥，未知后缀交系统默认程序）
_TEXT_EXTS = {
    # 代码
    ".py", ".pyi", ".pyx", ".pxd", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx",
    ".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh", ".hxx", ".m", ".mm",
    ".cs", ".java", ".kt", ".kts", ".scala", ".go", ".rs", ".swift", ".dart",
    ".rb", ".php", ".lua", ".pl", ".pm", ".r", ".jl", ".sql", ".vue", ".svelte",
    ".sh", ".bash", ".zsh", ".fish", ".ps1", ".psm1", ".bat", ".cmd",
    # 配置 / 数据
    ".json", ".json5", ".jsonc", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf",
    ".properties", ".env", ".lock", ".csv", ".tsv", ".xml", ".plist", ".gradle",
    ".gitignore", ".gitattributes", ".editorconfig", ".dockerignore",
    # 文档 / 标记
    ".md", ".markdown", ".rst", ".txt", ".log", ".tex", ".bib",
    ".html", ".htm", ".css", ".scss", ".sass", ".less", ".svg",
}
# 无后缀但确定是文本的常见文件名（小写比较）
_TEXT_NAMES = {
    "dockerfile", "makefile", "cmakelists.txt", "license", "readme", "changelog",
    "authors", "notice", "procfile", "gemfile", "rakefile", "vagrantfile", ".gitignore",
}


# markdown / HTML / SVG / CSV / JSON：渲染态 + 三态循环（渲染 / 源码高亮 / 源码纯文本）
_MD_EXTS = {".md", ".markdown"}
_HTML_EXTS = {".html", ".htm"}
_SVG_EXTS = {".svg"}
_CSV_EXTS = {".csv", ".tsv"}
_JSON_EXTS = {".json"}
# 媒体 / 模型 / 思维导图：WebView 只读渲染（无源码态）
_VIDEO_EXTS = {".mp4", ".m4v", ".webm", ".mov", ".ogv", ".mkv", ".avi"}
_AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".oga", ".opus", ".aiff", ".aif"}
_MODEL_EXTS = {".obj", ".stl", ".glb", ".gltf"}
_MINDMAP_EXTS = {".mm", ".opml", ".xmind"}
_MD_CYCLE = {"render": "source_hl", "source_hl": "source_plain", "source_plain": "render"}
# 渲染态走插件 WebView 的类型；媒体只读渲染类型；文本类（可读/可编辑）类型
_RICH_KINDS = ("markdown", "html", "svg", "csv", "json")
_IMAGE_KINDS = ("image", "gif")
_PLAYER_KINDS = ("video", "audio")  # QtMultimedia 播放（Servo 无媒体后端）
_WEB_MEDIA_KINDS = ("model", "mindmap")  # WebView 渲染的媒体类型
_TEXT_KINDS = ("text", "markdown", "html", "svg", "csv", "json")

# 预览页 _content 页索引
_PAGE_TEXT = 1
_PAGE_MD = 3
_PAGE_PLAYER = 4

def _image_exts() -> frozenset:
    """Qt 实际支持的图片后缀（不硬编码，平台差异自动跟随）"""
    try:
        formats = QImageReader.supportedImageFormats()
    except Exception:
        formats = []
    exts = set()
    for fmt in formats:
        if isinstance(fmt, (bytes, bytearray)):
            name = fmt.decode("ascii", "ignore")
        elif hasattr(fmt, "data"):
            name = bytes(fmt.data()).decode("ascii", "ignore")
        else:
            name = str(fmt)
        name = name.strip().lower()
        if name:
            exts.add("." + name)
    if not exts:
        exts = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp", ".ico", ".tif", ".tiff"}
    return frozenset(exts)


_IMAGE_EXTS = _image_exts()
_GIF_EXTS = {".gif"}


def detect_kind(path: str) -> str:
    """判定预览类型：``"image"`` / ``"markdown"`` / ``"html"`` / ``"text"`` / ``""``（不支持）"""
    try:
        if not path or not os.path.isfile(path):
            return ""
    except OSError:
        return ""
    name = os.path.basename(path).lower()
    ext = os.path.splitext(name)[1].lower()
    # SVG 优先于图片：Qt 图片渲染不支持完整 SVG（滤镜/文字/脚本），走 WebView
    if ext in _SVG_EXTS:
        return "svg"
    # GIF 先于通用图片识别，交给 QMovie 按帧解码。
    if ext in _GIF_EXTS:
        return "gif"
    if ext in _IMAGE_EXTS:
        return "image"
    if ext in _MD_EXTS:
        return "markdown"
    if ext in _HTML_EXTS:
        return "html"
    if ext in _CSV_EXTS:
        return "csv"
    if ext in _JSON_EXTS:
        return "json"
    if ext in _VIDEO_EXTS:
        return "video"
    if ext in _AUDIO_EXTS:
        return "audio"
    if ext in _MODEL_EXTS:
        return "model"
    if ext in _MINDMAP_EXTS:
        return "mindmap"
    if ext in _TEXT_EXTS or name in _TEXT_NAMES:
        return "text"
    return ""


# ── 读取 ──────────────────────────────────────────────────


def _decode_with_encoding(raw: bytes) -> Tuple[str, str]:
    """解码并回报编码名（写回按原编码）；UTF-8(含 BOM) → GBK → UTF-8 替换，全程不抛"""
    if raw.startswith(b"\xef\xbb\xbf"):
        try:
            return raw.decode("utf-8-sig"), "utf-8-sig"
        except UnicodeDecodeError:
            pass
    for encoding in ("utf-8", "gbk"):
        try:
            return raw.decode(encoding), encoding
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8"


def _decode_bytes(raw: bytes) -> str:
    """UTF-8（含 BOM）→ GBK → UTF-8 替换非法字节，全程不抛"""
    return _decode_with_encoding(raw)[0]


def _file_version(st, raw):
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, hashlib.sha256(raw).digest()


def _disk_version(path):
    with open(path, "rb") as stream:
        return _file_version(os.fstat(stream.fileno()), stream.read(TEXT_MAX_BYTES + 1))


def _commit_text(path, payload, expected):
    # 写完临时文件再复核版本。沿用链接目标与原权限，写入失败时保留原文件。
    target = os.path.realpath(path)
    if not os.access(target, os.W_OK):
        raise PermissionError("文件不可写")
    mode = stat.S_IMODE(os.stat(target).st_mode)
    pending = None
    try:
        with tempfile.NamedTemporaryFile(dir=os.path.dirname(target), delete=False) as stream:
            pending = stream.name
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(pending, mode)
        if os.path.realpath(path) != target or _disk_version(target) != expected:
            raise OSError("保存期间文件再次发生变化，请核对后重试")
        os.replace(pending, target)
        pending = None
    finally:
        if pending:
            try:
                os.unlink(pending)
            except OSError as exc:
                logger.warning(f"[FilePreview] 临时文件清理失败: {exc}")


def _restore_line_endings(source, text, eol):
    """Qt 将段落转成同一种分隔符。仅在原文件混用行尾时按行匹配。"""
    separators = re.findall(r"\r\n|[\n\r\u2029]", source)
    if not separators or all(s == eol for s in separators):
        return text.replace("\n", eol)
    from difflib import SequenceMatcher

    before = re.split(r"\r\n|[\n\r\u2029]", source)
    after = text.split("\n")
    endings = [eol] * len(after)
    for op, i, j, x, y in SequenceMatcher(None, before, after).get_opcodes():
        if op in ("equal", "replace"):
            for offset in range(min(j - i, y - x, len(separators) - i)):
                endings[x + offset] = separators[i + offset]
    endings[-1] = ""
    return "".join(line + ending for line, ending in zip(after, endings, strict=True))


def read_text_full(path: str) -> Tuple[str, str, dict]:
    """读文本，返回 ``(内容, 限流提示, 元数据)``；二进制内容抛 ``ValueError``

    元数据记录写回所需信息：``encoding``（原编码）/ ``eol``（原行尾）/
    ``truncated``（内容被截断则禁止编辑）/ ``mtime_ns`` / ``size``。
    """
    with open(path, "rb") as f:
        st = os.fstat(f.fileno())
        size = st.st_size
        raw = f.read(TEXT_MAX_BYTES + 1)
    over_bytes = len(raw) > TEXT_MAX_BYTES or len(raw) != size
    raw = raw[:TEXT_MAX_BYTES]
    if b"\x00" in raw[:8192]:
        raise ValueError("该文件含二进制内容，无法作为文本预览")
    text, encoding = _decode_with_encoding(raw)
    match = re.search(r"\r\n|[\n\r]", text)
    eol = match[0] if match else "\n"
    lossy = not over_bytes and text.encode(encoding) != raw

    over_lines = False
    total_lines = 0
    lines = text.splitlines()
    if len(lines) > TEXT_MAX_LINES:
        total_lines = len(lines)
        text = "\n".join(lines[:TEXT_MAX_LINES])
        over_lines = True
    # 提示带总行数：只说「仅显示前 N 行」用户不知道还剩多少。
    # ★ 只在**读完整文件**时给总数：字节超限时 len(lines) 只是前 1MB 内的行数，
    #   当总行数报出去会误导（实测 5.7MB 文件报「共 36064 行」，实际远不止）。
    tail = f"（共 {total_lines} 行）" if over_lines and not over_bytes else ""
    if over_bytes and over_lines:
        hint = f"文件较大（{size / 1024 / 1024:.1f} MB），仅显示前 {TEXT_MAX_LINES} 行{tail}"
    elif over_bytes:
        hint = f"文件较大（{size / 1024 / 1024:.1f} MB），仅显示前 {TEXT_MAX_BYTES // 1024} KB"
    elif over_lines:
        hint = f"文件行数较多，仅显示前 {TEXT_MAX_LINES} 行{tail}"
    else:
        hint = ""
    if lossy:
        hint = "文件编码无法无损识别，仅可预览"
    meta = {
        "version": _file_version(st, raw),
        "lossy": lossy,
        "encoding": encoding,
        "eol": eol,
        "truncated": bool(over_bytes or over_lines),
        "mtime_ns": st.st_mtime_ns,
        "size": size,
    }
    return text, hint, meta


def read_text(path: str) -> Tuple[str, str]:
    """读文本，返回 (内容, 限流提示)。二进制内容抛 ``ValueError``。"""
    text, hint, _ = read_text_full(path)
    return text, hint


def _image_reader(path: str) -> Tuple[QImageReader, str]:
    """静图和动图共用文件大小限制和缩放策略。"""
    size = os.path.getsize(path)
    if size > IMAGE_MAX_BYTES:
        raise ValueError(f"图片过大（{size / 1024 / 1024:.1f} MB），请用默认程序打开")

    reader = QImageReader(path)
    reader.setAutoTransform(True)  # 按 EXIF 方向摆正
    hint = ""
    dim = reader.size()
    if dim.isValid() and dim.width() > 0 and dim.height() > 0:
        w, h = dim.width(), dim.height()
        if w * h > IMAGE_MAX_PIXELS:
            scale = IMAGE_MAX_SIDE / float(max(w, h))
            reader.setScaledSize(QSize(max(1, int(w * scale)), max(1, int(h * scale))))
            hint = f"图片尺寸 {w}×{h}，已缩小载入"
    return reader, hint


def read_image(path: str) -> Tuple[QPixmap, str]:
    """读图片，返回 (pixmap, 缩放提示)。超限或解码失败抛 ``ValueError``。"""
    reader, hint = _image_reader(path)
    image = reader.read()
    if image.isNull():
        raise ValueError(reader.errorString() or "无法读取该图片")
    return QPixmap.fromImage(image), hint


@lru_cache(maxsize=1)
def _mono_family() -> str:
    # Qt 在 macOS 遇到缺失的首选字体会同步构建全部别名。按原顺序选已安装的字体。
    installed = set(QFontDatabase().families())
    for name in ("Cascadia Mono", "Consolas", "Menlo", "DejaVu Sans Mono", "Courier New"):
        if name in installed:
            return name
    return QFontDatabase.systemFont(QFontDatabase.FixedFont).family()


def _mono_font(pixel_size: int) -> QFont:
    font = QFont(_mono_family())
    font.setStyleHint(QFont.Monospace)
    font.setPixelSize(max(10, int(pixel_size)))
    return font


class _SplitButton(QWidget):
    """「默认程序图标 + 下拉箭头」分裂按钮（两个独立按钮拼成）

    ★ 不用 QToolButton 的 MenuButtonPopup：``QToolButton::showMenu`` 不是虚函数，
    C++ 点箭头时直接调自身实现去弹内置空菜单，Python 重写拦不住（表现为点了没反应），
    且它自绘的 menu indicator 在透明背景上就是一块黑方块。
    两个 TransparentToolButton 拼装后，行为全在 Python 侧，hover 也由组件自带。
    """

    default_clicked = pyqtSignal()
    menu_clicked = pyqtSignal()

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setFixedSize(46, 26)
        self.setAttribute(Qt.WA_StyledBackground, False)
        self.setMouseTracking(True)
        self._hover_bg = QColor(255, 255, 255, 18)
        self._hover = False

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # 子按钮只负责点与图标，hover 底色统一由本控件画（整块亮，不碎成两块）
        plain_qss = (
            "QToolButton { background: transparent; border: none; }"
            "QToolButton:hover { background: transparent; }"
            "QToolButton:pressed { background: transparent; }"
        )
        self._icon_btn = QToolButton(self)
        self._icon_btn.setAutoRaise(True)
        self._icon_btn.setStyleSheet(plain_qss)
        self._icon_btn.setFixedSize(28, 26)
        self._icon_btn.setIconSize(QSize(16, 16))
        self._icon_btn.setCursor(Qt.PointingHandCursor)
        self._icon_btn.clicked.connect(self.default_clicked.emit)
        self._icon_btn.setIcon(icons.APPLICATION.icon())

        self._arrow_btn = QToolButton(self)
        self._arrow_btn.setAutoRaise(True)
        self._arrow_btn.setStyleSheet(plain_qss)
        self._arrow_btn.setFixedSize(18, 26)
        self._arrow_btn.setIconSize(QSize(10, 10))
        self._arrow_btn.setCursor(Qt.PointingHandCursor)
        self._arrow_btn.setIcon(icons.CARE_DOWN_SOLID.icon())
        self._arrow_btn.clicked.connect(self.menu_clicked.emit)

        layout.addWidget(self._icon_btn)
        layout.addWidget(self._arrow_btn)

    # ── 外观 ──

    def set_hover_color(self, color: QColor) -> None:
        self._hover_bg = QColor(color)
        self.update()

    def paintEvent(self, event):  # noqa: N802 (Qt 命名)
        if not self._hover:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(Qt.NoPen)
        painter.setBrush(self._hover_bg)
        painter.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 5, 5)

    def enterEvent(self, event):  # noqa: N802
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802
        # 鼠标移到子按钮上时也会收到 leave，用全局位置复核是否还在本控件内
        rect = self.rect()
        inside = rect.contains(self.mapFromGlobal(self.cursor().pos()))
        self._hover = inside
        self.update()
        super().leaveEvent(event)

    def set_icon(self, icon: QIcon) -> None:
        self._icon_btn.setIcon(icon)

    def icon(self) -> QIcon:
        return self._icon_btn.icon()

    def set_tooltip(self, text: str) -> None:
        self._icon_btn.setToolTip(text)
        self._arrow_btn.setToolTip(text)

    def set_icon_color(self, color: QColor) -> None:
        self._arrow_btn.setIcon(icons.CARE_DOWN_SOLID.icon(color=color))


# ── 省略名标签 ────────────────────────────────────────────


class _ElidedLabel(QLabel):
    """按控件宽度中间省略的 QLabel（窄栏里文件名常超出）"""

    def __init__(self, text: str = "", parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.elide_mode = Qt.ElideMiddle
        self._full_text = text or ""
        # Ignored 宽度策略：省略后的文本不参与布局宽度计算，否则名字短时
        # 标签自己先缩窄，省略结果来回跳（stretch 区由布局分配后 resizeEvent 重算）
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        super().setText(self._full_text)

    def setText(self, text: str):  # noqa: N802 (Qt 命名)
        self._full_text = text or ""
        self.setToolTip(self._full_text)
        self._update_elide()

    def full_text(self) -> str:
        return self._full_text

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._update_elide()

    def _update_elide(self):
        avail = max(0, self.contentsRect().width() - 2)
        elided = self.fontMetrics().elidedText(self._full_text, self.elide_mode, avail)
        super().setText(elided)


# ── 行号区 ────────────────────────────────────────────────


class _LineNumberArea(QWidget):
    def __init__(self, editor: "_CodeView"):
        super().__init__(editor)
        self._editor = editor

    def sizeHint(self):  # noqa: N802
        return QSize(self._editor.line_number_area_width(), 0)

    def paintEvent(self, event):  # noqa: N802
        self._editor.paint_line_numbers(event)

    def mousePressEvent(self, event):  # noqa: N802
        self._editor.gutter_clicked(event)


class _CodeView(QPlainTextEdit):
    """只读代码视图（行号 + 等宽字体 + 语法高亮 + 换行开关，跟随主题）"""

    context_menu_requested = pyqtSignal(QPoint)  # 参数为全局坐标
    highlight_ready = pyqtSignal(str, str)  # (语言名, 跳过原因) — 异步上色完成

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setLineWrapMode(QPlainTextEdit.NoWrap)
        self._manual_wrap = False
        self.setFrameShape(QFrame.NoFrame)
        self.setUndoRedoEnabled(False)
        self.setCursorWidth(1)
        # 接管右键：QPlainTextEdit 自带的菜单是原生英文黑菜单，与卡片两张皮
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._on_context_menu)
        self._font_px = 14
        self._theme_sig = None  # apply_theme 参数快照，用于函数级早退
        self._dark_applied = None  # 上次下发的明暗态（高亮配色只在它变化时重跑）
        self._highlight_on = True
        self._language = ""
        self._source_path = ""
        self._source_text = ""
        self._highlighter = CodeHighlighter(self.document())
        self._highlight_tasks = None
        self._highlight_job = None
        self._highlight_timer = QTimer(self)
        self._highlight_timer.setSingleShot(True)
        self._highlight_timer.timeout.connect(self._run_highlight_async)
        self._gutter_bg = QColor(255, 255, 255, 16)
        self._gutter_text = QColor(150, 150, 150)
        self._gutter = _LineNumberArea(self)
        self.blockCountChanged.connect(self._update_gutter_width)
        self.updateRequest.connect(self._on_update_request)
        self._update_gutter_width()
        # ── 差异态 ──
        # 当前是「差异视图」（True）还是「源码视图」（False）。差异视图直接摆 diff
        # 模型的行序列（带 +/- 底色与新旧行号）；源码视图只给变更行加底色。
        self._diff_mode = False
        self._diff_model: Optional[DiffModel] = None
        # 源码视图下的变更标记：{行号(1 起): "add" / "del"}
        self._line_marks: dict = {}
        # 差异视图下每块对应的新/旧文件行号（块号 → 行号，hunk 行为 0）
        self._diff_new_numbers: list = []
        self._diff_old_numbers: list = []
        self._add_bg = QColor(46, 160, 67, 46)
        self._del_bg = QColor(248, 81, 73, 46)
        # 已上过色的块号集合（下次只撤这些，避免逐块无条件 setBlockFormat）
        self._applied_blocks: set = set()
        # 跳行后等一帧再把目标行移到视口中部（内容刚换页时滚动条上限未稳定）
        self._pending_jump_line = 0

    # ── 主题 ──

    def apply_theme(
        self,
        text_color: QColor,
        gutter_text: QColor,
        gutter_bg: QColor,
        selection: QColor,
        font_pixel_size: int,
        extra_qss: str = "",
        is_dark: bool = True,
    ) -> None:
        # 主题参数按值快照：同一预览反复 set_colors（每次打开文件都会走一遍）
        # 时跳过 setFont/setStyleSheet/重上色。selection 必须用 HexArgb 取快照，
        # HexRgb 会丢掉 alpha（70/120 两档选区被视作相同 → 串色）。
        want_px = max(11, int(font_pixel_size))
        style_sig = (
            text_color.name(),
            selection.name(QColor.HexArgb),
            extra_qss,
            int(gutter_text.rgba()),
            int(gutter_bg.rgba()),
            bool(is_dark),
        )
        # 字号与样式分开判定：只改字号不该重设样式表，只改颜色不该重置用户缩放。
        # want_px == _font_px 这道判定不能省：Ctrl+滚轮 set_font_pixel_size 会绕过
        # 签名改字号，只比签名会把缩放后的字号「粘」在新打开的文件上不回默认值。
        font_changed = self._theme_sig is None or want_px != self._font_px
        style_changed = style_sig != self._theme_sig
        if not font_changed and not style_changed:
            return
        if font_changed:
            self._font_px = want_px
            self.setFont(_mono_font(self._font_px))
            self._update_gutter_width()
        if style_changed:
            self._theme_sig = style_sig
            self._gutter_text = gutter_text
            self._gutter_bg = gutter_bg
            # 高亮配色只跟明暗走，换文字色不必重跑一遍词法着色
            if self._dark_applied != bool(is_dark):
                self._dark_applied = bool(is_dark)
                self._highlighter.set_theme(is_dark)
            self.setStyleSheet(
                f"QPlainTextEdit {{"
                f"  background: transparent; border: none;"
                f"  color: {text_color.name()};"
                f"  selection-color: {text_color.name()};"
                f"  selection-background-color: {selection.name(QColor.HexArgb)};"
                f"}}"
                f"{extra_qss}"
            )
        self._gutter.update()

    # ── 右键菜单 ──

    def _on_context_menu(self, pos: QPoint) -> None:
        self.context_menu_requested.emit(self.viewport().mapToGlobal(pos))

    # ── 差异态 / 跳行 ──

    def set_diff(self, model: Optional[DiffModel]) -> None:
        """挂上（或清掉）差异模型；当前在差异视图则立即重摆内容

        传入 None / 空模型 = 清掉差异，视图回落到源码并抹掉全部变更底色。
        """
        self._diff_model = model if (model is not None and len(model)) else None
        self._line_marks = changed_line_map_from_model(self._diff_model)
        if self._diff_model is None:
            if self._diff_mode:
                self.show_source()
            else:
                self._apply_diff_marks()
            return
        if self._diff_mode:
            self._render_diff_model()
        else:
            self._apply_diff_marks()

    def has_diff(self) -> bool:
        return self._diff_model is not None

    def diff_mode(self) -> bool:
        return self._diff_mode

    def show_diff(self) -> bool:
        """切到差异视图（摆 diff 行序列）；无差异返回 False"""
        if self._diff_model is None:
            return False
        self._diff_mode = True
        self._render_diff_model()
        return True

    def show_source(self) -> None:
        """切回源码视图（保留已挂的差异模型与变更行底色）"""
        self._diff_mode = False
        self._highlighter.clear(replacing_text=True)
        self._applied_blocks = set()  # setPlainText 抹掉全部块格式
        self.setPlainText(self._source_text)
        self._update_gutter_width()
        self._apply_diff_marks()
        self.refresh_highlight()

    def _render_diff_model(self) -> None:
        """把 diff 模型的行序列摆进视图（带 +/- 底色）"""
        model = self._diff_model
        if model is None:
            return
        self.cancel_highlight()
        self._highlighter.clear(replacing_text=True)  # 差异视图的颜色来自变更标记
        text_lines = []
        self._diff_new_numbers = []
        self._diff_old_numbers = []
        want = {}
        for idx, ln in enumerate(model.lines):
            text_lines.append(ln.text)
            self._diff_new_numbers.append(ln.new_no or 0)
            self._diff_old_numbers.append(ln.old_no or 0)
            if ln.kind == KIND_ADD:
                want[idx] = self._add_bg
            elif ln.kind == KIND_DEL:
                want[idx] = self._del_bg
        self._applied_blocks = set()  # setPlainText 已清掉全部块格式
        self.setPlainText("\n".join(text_lines))
        self._update_gutter_width()
        self._apply_block_colors(want)

    def _apply_diff_marks(self) -> None:
        """源码视图：给变更行（新增 / 紧邻删除）设底色；无标记时全部抹掉"""
        if self._diff_mode:
            return
        total = self.blockCount()
        want = {}
        for no, kind in self._line_marks.items():
            if 1 <= no <= total:
                want[no - 1] = self._add_bg if kind == "add" else self._del_bg
        self._apply_block_colors(want)

    def _apply_block_colors(self, want: dict) -> None:
        """按块号设底色；只动「本次要上色」与「上次上过、这次要撤」的块

        ★ 不逐块无条件 setBlockFormat：那样每个块都会标脏文档并触发重排，
        2000 行文件实测是几十毫秒级；只碰变化的块后只剩一次单遍扫描。
        """
        stale = self._applied_blocks - set(want)
        if not want and not stale:
            return
        doc = self.document()
        cursor = QTextCursor(doc)
        cursor.beginEditBlock()
        block = doc.begin()
        number = 0
        while block.isValid():
            color = want.get(number)
            if color is not None or number in stale:
                fmt = QTextBlockFormat()
                fmt.setBackground(QBrush(color) if color is not None else QBrush(Qt.NoBrush))
                cursor.setPosition(block.position())
                cursor.setBlockFormat(fmt)
            block = block.next()
            number += 1
        cursor.endEditBlock()
        self._applied_blocks = set(want)

    def set_line_marks(self, marks: dict) -> None:
        """外部直接给变更行标记（{行号(1 起): "add"/"del"}）"""
        self._line_marks = dict(marks or {})
        self._apply_diff_marks()

    def jump_to_line(self, line: int) -> None:
        """跳到指定行（1 起）并把光标放过去；差异视图按新文件行号定位"""
        if line <= 0:
            return
        target = 0
        if self._diff_mode and self._diff_new_numbers:
            target = -1
            for i, no in enumerate(self._diff_new_numbers):
                if no == line:
                    target = i
                    break
            if target < 0:
                # 目标行不在差异视图里（被删 / 在 hunk 外）：退到最接近的变更行
                target = max((i for i, no in enumerate(self._diff_new_numbers) if no), default=0)
        else:
            target = line - 1
        block = self.document().findBlockByNumber(max(0, target))
        if not block.isValid():
            # 越界（跳到未显示的行）：钳到末行，而不是静默不动
            block = self.document().lastBlock()
            if not block.isValid():
                return
        self.setTextCursor(QTextCursor(block))
        self._pending_jump_line = max(0, target)
        QTimer.singleShot(0, self._apply_pending_jump)

    def _apply_pending_jump(self) -> None:
        block = self.document().findBlockByNumber(self._pending_jump_line)
        if not block.isValid():
            return
        self._pending_jump_line = 0
        self.centerCursor()

    def gutter_clicked(self, event) -> None:
        """行号区点击：把光标移到对应行"""
        y = event.pos().y()
        block = self.firstVisibleBlock()
        offset = self.contentOffset()
        top = int(self.blockBoundingGeometry(block).translated(offset).top())
        while block.isValid():
            height = int(self.blockBoundingRect(block).height())
            if top <= y < top + height:
                self.setTextCursor(QTextCursor(block))
                return
            top += height
            block = block.next()

    # ── 行号区几何 ──

    def line_number_area_width(self) -> int:
        digits = max(2, len(str(max(1, self.blockCount()))))
        return 10 + self.fontMetrics().horizontalAdvance("9") * digits

    def _update_gutter_width(self, *_args):
        self.setViewportMargins(self.line_number_area_width(), 0, 0, 0)

    def _on_update_request(self, rect: QRect, dy: int):
        if dy:
            self._gutter.scroll(0, dy)
        else:
            self._gutter.update(0, rect.y(), self._gutter.width(), rect.height())
        if rect.contains(self.viewport().rect()):
            self._update_gutter_width()

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        cr = self.contentsRect()
        self._gutter.setGeometry(QRect(cr.left(), cr.top(), self.line_number_area_width(), cr.height()))

    def paintEvent(self, e):  # noqa: N802
        # Qt5 在未折行时，即使只移动一次选区也会绘制整行的所有字形。
        # 只读长日志复用原文档的定位和选区，只把可见列及两侧余量交给绘制器。
        if self.isReadOnly() and not self.wrap_enabled() and self.blockCount() <= 2 and self._paint_wide_line():
            return
        super().paintEvent(e)

    def _paint_wide_line(self) -> bool:
        doc = self.document()
        if doc is None or doc.characterCount() <= _AUTO_WRAP_CHARS:
            return False
        viewport = self.viewport()
        block = doc.begin()
        # 允许日志末尾带一个换行。跨行选择、第二行有内容或底纹时交回原生绘制。
        if doc.blockCount() == 2:
            tail = block.next()
            if (
                tail.length() != 1
                or tail.blockFormat().background().style() != Qt.BrushStyle.NoBrush
                or self.textCursor().selectionEnd() >= tail.position()
            ):
                return False
        layout = block.layout()
        if (
            viewport is None
            or layout is None
            or layout.lineCount() != 1
            or block.blockFormat().background().style() != Qt.BrushStyle.NoBrush
            or layout.formats()
        ):
            return False
        # 制表位、双向文字、语法着色和差异底纹使用完整排版，避免切片改变字形位置。
        if getattr(self, "_wide_revision", None) != doc.revision():
            import unicodedata

            self._wide_revision = doc.revision()
            chars = set(block.text())
            self._wide_plain = "\t" not in chars and not any(
                unicodedata.bidirectional(c) in {"R", "AL", "AN", "RLE", "RLO", "RLI"} for c in chars
            )
        if not self._wide_plain:
            return False
        layout.setCacheEnabled(True)
        line = layout.lineAt(0)
        origin = self.blockBoundingGeometry(block).translated(self.contentOffset()).topLeft()
        left = line.xToCursor(-origin.x() - 64)
        right = line.xToCursor(viewport.width() - origin.x() + 64)
        if right <= left:
            return False
        cursor = QTextCursor(doc)
        cursor.setPosition(left)
        cursor.setPosition(right, QTextCursor.KeepAnchor)
        # 位置均为 Qt 的 UTF-16 偏移，避免 emoji 后光标与搜索高亮错位。
        part = QTextLayout(cursor.selectedText(), doc.defaultFont(), viewport)
        part.setTextOption(layout.textOption())
        part.beginLayout()
        visible = part.createLine()
        visible.setLineWidth(line.width())
        part.endLayout()
        start = line.cursorToX(left)[0]
        if abs(visible.cursorToX(right - left)[0] - (line.cursorToX(right)[0] - start)) > 0.1:
            return False
        ctx = self.getPaintContext()
        highlights = []
        for selection in ctx.selections:
            a = max(left, selection.cursor.selectionStart())
            b = min(right, selection.cursor.selectionEnd())
            if b > a:
                region = QTextLayout.FormatRange()
                region.start, region.length, region.format = a - left, b - a, selection.format
                highlights.append(region)
        painter = QPainter(viewport)
        painter.setPen(ctx.palette.text().color())
        part.draw(painter, origin + QPointF(start, line.y() + line.ascent() - visible.ascent()), highlights)
        return True

    def paint_line_numbers(self, event):
        painter = QPainter(self._gutter)
        painter.fillRect(event.rect(), self._gutter_bg)
        painter.setFont(self.font())

        block = self.firstVisibleBlock()
        number = block.blockNumber()
        offset = self.contentOffset()
        top = int(self.blockBoundingGeometry(block).translated(offset).top())
        bottom_limit = event.rect().bottom()
        line_height = self.fontMetrics().height()
        gutter_width = self._gutter.width()
        diff_mode = self._diff_mode and bool(self._diff_new_numbers)

        while block.isValid():
            height = int(self.blockBoundingRect(block).height())
            bottom = top + height
            if top > bottom_limit:
                break
            if block.isVisible() and bottom >= event.rect().top():
                if diff_mode:
                    # 差异视图：行号取模型里的新文件行号（删除行 / hunk 行为空）
                    label = ""
                    if 0 <= number < len(self._diff_new_numbers):
                        new_no = self._diff_new_numbers[number]
                        label = str(new_no) if new_no else ""
                    kind = (
                        self._diff_model.lines[number].kind
                        if self._diff_model is not None and number < len(self._diff_model.lines)
                        else KIND_CONTEXT
                    )
                    mark = {KIND_ADD: self._add_bg, KIND_DEL: self._del_bg}.get(kind)
                    if mark is not None:
                        painter.fillRect(0, top, 3, height, mark)
                else:
                    label = str(number + 1)
                    mark = self._line_marks.get(number + 1)
                    if mark:
                        painter.fillRect(
                            0, top, 3, height, self._add_bg if mark == "add" else self._del_bg
                        )
                painter.setPen(self._gutter_text)
                painter.drawText(
                    0,
                    top,
                    gutter_width - 6,
                    line_height,
                    Qt.AlignRight | Qt.AlignTop,
                    label,
                )
            top = bottom
            block = block.next()
            number += 1

    # ── 内容 ──

    def set_source(self, path: str, text: str) -> Tuple[str, str]:
        """立即显示文本，词法分析放到受管后台任务。"""
        self._source_path = path
        self._source_text = text
        self._highlighter.clear(replacing_text=True)
        self._diff_mode = False  # 新文件一律回源码态，差异由调用方随后投递
        self._applied_blocks = set()  # setPlainText 抹掉全部块格式
        # 只改显示，不插入换行符。用户手动切换后，同一预览面板始终沿用其选择。
        if not self._manual_wrap:
            long_line = len(text) >= _AUTO_WRAP_CHARS and any(
                len(line) >= _AUTO_WRAP_CHARS for line in text.splitlines()
            )
            if long_line != self.wrap_enabled():
                self.setLineWrapMode(QPlainTextEdit.WidgetWidth if long_line else QPlainTextEdit.NoWrap)
        self.setPlainText(text)
        self.moveCursor(QTextCursor.Start)
        self._update_gutter_width()
        self._apply_diff_marks()  # setPlainText 抹掉块格式：已挂的变更底色要补回
        self._language = ""
        self.refresh_highlight()
        return "", "" if self._highlight_on else "off"

    def set_editable(self, editable: bool) -> None:
        """切换读写态；编辑期间由调用方负责停高亮（spans 按行号索引，改行会错位）"""
        editable = bool(editable)
        self.setReadOnly(not editable)
        self.setUndoRedoEnabled(editable)
        if editable:
            self.cancel_highlight()
            self._highlighter.clear()
            self.setFocus()

    def is_editable(self) -> bool:
        return not self.isReadOnly()

    def reset_source(self) -> None:
        """新文件即将替换旧内容。切到图片或媒体也要停止旧文件的高亮。"""
        self.cancel_highlight()
        self._highlighter.clear(replacing_text=True)
        self._diff_mode = False
        self._diff_model = None
        self._line_marks = {}
        self._source_text = ""
        self._source_path = ""

    def cancel_highlight(self) -> None:
        self._highlight_timer.stop()
        if self._highlight_job is not None:
            self._highlight_job.cancel()
            self._highlight_job = None

    def refresh_highlight(self) -> None:
        self.cancel_highlight()
        if self._highlight_on and self._source_text and not self._diff_mode and not self.is_editable():
            # 同一次事件内连续切文件，只分析最后一个。
            self._highlight_timer.start(0)

    def _run_highlight_async(self) -> None:
        path, text = self._source_path, self._source_text
        try:
            if self._highlight_tasks is None:
                pool = pool_for("file-tree", surface="ui", host=self.window())
                if pool is None or "task.background" not in pool:
                    # 独立预览没有任务宿主时保留原来的本地着色，不创建失管线程。
                    self._accept_highlight(analyze(path, text))
                    return
                self._highlight_tasks = pool.branch("task.background", owner=self)
            self._highlight_job = self._highlight_tasks["task.background"](
                lambda handle: analyze(path, text, is_cancelled=handle.cancelled),
                name="file-tree-highlight",
                on_done=self._accept_highlight,
                on_error=self._highlight_failed,
            )
        except (KeyError, PermissionError, RuntimeError) as exc:
            self._highlight_failed(exc)

    def _highlight_failed(self, _exc) -> None:
        self._accept_highlight(([], "", "failed"))

    def _accept_highlight(self, result) -> None:
        self._highlight_job = None
        spans, language, skipped = result
        self._highlighter.set_spans(spans, self.firstVisibleBlock().blockNumber())
        self._language = language
        self.highlight_ready.emit(language, skipped)

    def set_highlight_enabled(self, enabled: bool) -> Tuple[str, str]:
        self._highlight_on = bool(enabled)
        self.refresh_highlight()
        if not self._highlight_on:
            self._highlighter.clear()
            return "", "off"
        return self._language, ""

    def highlight_enabled(self) -> bool:
        return self._highlight_on

    def language_name(self) -> str:
        return self._language

    # ── 换行 / 字号 ──

    def set_wrap(self, enabled: bool) -> None:
        self._manual_wrap = True
        self.setLineWrapMode(QPlainTextEdit.WidgetWidth if enabled else QPlainTextEdit.NoWrap)

    def wrap_enabled(self) -> bool:
        return self.lineWrapMode() == QPlainTextEdit.WidgetWidth

    def set_font_pixel_size(self, pixel_size: int) -> None:
        self._font_px = max(10, min(32, int(pixel_size)))
        self.setFont(_mono_font(self._font_px))
        self._update_gutter_width()

    def font_pixel_size(self) -> int:
        return self._font_px

    def wheelEvent(self, event):  # noqa: N802 (Qt 命名)
        # Ctrl+滚轮缩放字号：长文件看细节/缩略都常用，和图片视图保持一致的手感
        if event.modifiers() & (Qt.ControlModifier | Qt.MetaModifier):
            steps = event.angleDelta().y() / 120.0
            if steps:
                step = 2 if abs(steps) >= 2 else 1
                self.set_font_pixel_size(self._font_px + (step if steps > 0 else -step))
            event.accept()
            return
        super().wheelEvent(event)


# ── 图片视图 ──────────────────────────────────────────────


class _ImageView(QWidget):
    """自绘图片视图：以「适应窗口」为 1x，支持自由平移与缩放

    交互对齐主流看图器：
    - 左键 / 中键拖动平移；图大于视口时按边界滑动，图完整放得下时
      允许临时拖开、松手回中
    - 滚轮直接缩放（不必按 Ctrl），以光标为锚点；Shift+滚轮横向平移
    - 双击在「适应窗口」与「1:1 原始像素」之间切换
    - 键盘 + / - 缩放，0 适应窗口，1 原始像素
    """

    MIN_ZOOM = 0.05
    MAX_ZOOM = 40.0

    zoom_changed = pyqtSignal(float)  # 当前相对原图的显示比例（1.0 = 100% 像素）
    context_menu_requested = pyqtSignal(QPoint)  # 右键菜单（全局坐标）

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._pixmap = QPixmap()
        self._movie: Optional[QMovie] = None
        self._zoom = 1.0
        self._offset = QPointF(0.0, 0.0)
        self._drag_origin: Optional[QPoint] = None
        self._drag_start_offset = QPointF(0.0, 0.0)
        self._drag_button = None
        self.setCursor(Qt.OpenHandCursor)
        self.setFocusPolicy(Qt.WheelFocus)
        self.setMinimumSize(1, 1)
        # 图片区右键：全局预览 / 引用 / 复制路径（菜单由卡片构建）
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._on_context_menu)

    # ── 状态 ──

    def set_gif(self, path: str) -> str:
        reader, hint = _image_reader(path)
        movie = QMovie(path, b"gif", self)
        # 逐帧读取，避免长动图的全部解码帧常驻内存。
        movie.setCacheMode(QMovie.CacheNone)
        if reader.scaledSize().isValid():
            movie.setScaledSize(reader.scaledSize())
        movie.start()
        first = movie.currentPixmap()
        if first.isNull():
            movie.deleteLater()
            raise ValueError(movie.lastErrorString() or "无法读取该 GIF")
        self.set_pixmap(first)
        self._movie = movie
        movie.frameChanged.connect(self._on_gif_frame)
        if not self.isVisible():
            movie.setPaused(True)
        return hint

    def _on_gif_frame(self, _frame: int) -> None:
        if self._movie is not None:
            # 换帧保留用户的缩放和平移。
            self._pixmap = self._movie.currentPixmap()
            self.update()

    def hideEvent(self, event):  # noqa: N802
        if self._movie is not None and self._movie.state() == QMovie.Running:
            self._movie.setPaused(True)
        super().hideEvent(event)

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        if self._movie is not None and self._movie.state() == QMovie.Paused:
            self._movie.setPaused(False)

    def set_pixmap(self, pixmap: QPixmap) -> None:
        if self._movie is not None:
            self._movie.stop()
            self._movie.deleteLater()
            self._movie = None
        self._pixmap = pixmap
        self._zoom = 1.0
        self._offset = QPointF(0.0, 0.0)
        self.update()
        self._emit_zoom()

    def has_image(self) -> bool:
        return not self._pixmap.isNull()

    @property
    def zoom(self) -> float:
        return self._zoom

    def reset_zoom(self) -> None:
        self._zoom = 1.0
        self._offset = QPointF(0.0, 0.0)
        self.update()
        self._emit_zoom()

    def zoom_in(self) -> None:
        self._apply_zoom(self._zoom * 1.25, None)

    def zoom_out(self) -> None:
        self._apply_zoom(self._zoom / 1.25, None)

    def zoom_percent(self) -> float:
        """当前显示比例（1.0 = 原图 100% 像素）"""
        return self._fit_scale() * self._zoom

    def zoom_to_fit(self) -> None:
        self.reset_zoom()

    def zoom_to_actual(self) -> None:
        """切到 1:1 原始像素（大图立刻可拖动看细节）"""
        fit = self._fit_scale()
        if fit <= 0:
            return
        self._apply_zoom(1.0 / fit, None)

    def _emit_zoom(self) -> None:
        try:
            self.zoom_changed.emit(self.zoom_percent())
        except Exception:
            pass

    def _image_larger_than_view(self) -> bool:
        """图像当前绘制尺寸是否超出视口（决定拖动是滑动还是临时拖开）"""
        if self._pixmap.isNull():
            return False
        scale = self._fit_scale() * self._zoom
        return (
            self._pixmap.width() * scale > self.width() + 0.5
            or self._pixmap.height() * scale > self.height() + 0.5
        )

    # ── 缩放数学 ──

    def _fit_scale(self) -> float:
        """适应窗口的缩放比（小图不放大，保持 1:1）"""
        if self._pixmap.isNull():
            return 1.0
        vw = max(1, self.width() - 8)
        vh = max(1, self.height() - 8)
        iw = max(1, self._pixmap.width())
        ih = max(1, self._pixmap.height())
        return min(vw / iw, vh / ih, 1.0)

    def _apply_zoom(self, new_zoom: float, anchor: Optional[QPointF]) -> None:
        new_zoom = max(self.MIN_ZOOM, min(self.MAX_ZOOM, new_zoom))
        if abs(new_zoom - self._zoom) < 1e-6 or self._pixmap.isNull():
            return
        scale_old = self._fit_scale() * self._zoom
        scale_new = self._fit_scale() * new_zoom
        cx = self.width() / 2.0
        cy = self.height() / 2.0
        point = anchor if anchor is not None else QPointF(cx, cy)
        if scale_old > 0:
            # 光标下的图像点相对图像中心的偏移（图像像素），缩放后保持该点不动
            ux = (point.x() - cx - self._offset.x()) / scale_old
            uy = (point.y() - cy - self._offset.y()) / scale_old
        else:
            ux = uy = 0.0
        self._offset = QPointF(
            point.x() - cx - ux * scale_new,
            point.y() - cy - uy * scale_new,
        )
        self._zoom = new_zoom
        if self._image_larger_than_view():
            self._clamp_offset()
        else:
            self._offset = QPointF(0.0, 0.0)
        self.update()
        self._emit_zoom()

    def _clamp_offset(self) -> None:
        """逐轴限制偏移；放得下的方向保持居中，小图拖动过程由调用方单独处理。"""
        if self._pixmap.isNull():
            self._offset = QPointF(0.0, 0.0)
            return
        scale = self._fit_scale() * self._zoom
        draw_w = self._pixmap.width() * scale
        draw_h = self._pixmap.height() * scale
        limit_x = max(0.0, (draw_w - self.width()) / 2.0)
        limit_y = max(0.0, (draw_h - self.height()) / 2.0)
        self._offset.setX(max(-limit_x, min(limit_x, self._offset.x())))
        self._offset.setY(max(-limit_y, min(limit_y, self._offset.y())))

    # ── 绘制 ──

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        if self._pixmap.isNull():
            return
        scale = self._fit_scale() * self._zoom
        draw_w = self._pixmap.width() * scale
        draw_h = self._pixmap.height() * scale
        cx = self.width() / 2.0 + self._offset.x()
        cy = self.height() / 2.0 + self._offset.y()
        target = QRectF(cx - draw_w / 2.0, cy - draw_h / 2.0, draw_w, draw_h)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.drawPixmap(target, self._pixmap, QRectF(self._pixmap.rect()))

    # ── 交互 ──

    def wheelEvent(self, event):  # noqa: N802
        pixels = event.pixelDelta()
        delta = pixels if not pixels.isNull() else event.angleDelta()
        distance = delta.y() or delta.x()
        if not distance:
            event.accept()
            return
        if event.modifiers() & Qt.ShiftModifier:
            # Shift+滚轮：横向平移（放大后左右查看）
            dx = distance if not pixels.isNull() else distance / 2.0
            self._offset = QPointF(self._offset.x() + dx, self._offset.y())
            self._clamp_offset()
            self.update()
            event.accept()
            return
        # 滚轮直接缩放：看图时不必先按住 Ctrl，手感与主流看图器一致
        # 触控板按连续逻辑像素计量，与每格滚轮平移 60 px 的现有灵敏度一致。
        steps = distance / (60.0 if not pixels.isNull() else 120.0)
        self._apply_zoom(self._zoom * 1.2 ** max(-32.0, min(32.0, steps)), event.posF())
        event.accept()

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() in (Qt.LeftButton, Qt.MiddleButton) and not self._pixmap.isNull():
            self._drag_origin = event.pos()
            self._drag_start_offset = QPointF(self._offset)
            self._drag_button = event.button()
            self.setCursor(Qt.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802
        if self._drag_origin is not None:
            delta = event.pos() - self._drag_origin
            self._offset = QPointF(
                self._drag_start_offset.x() + delta.x(),
                self._drag_start_offset.y() + delta.y(),
            )
            if self._image_larger_than_view():
                self._clamp_offset()
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if self._drag_origin is not None and event.button() == self._drag_button:
            self._drag_origin = None
            self._drag_button = None
            self.setCursor(Qt.OpenHandCursor)
            if self._image_larger_than_view():
                self._clamp_offset()
            else:
                # 图完整放得下：拖动只用于临时看某角，松手回中
                self._offset = QPointF(0.0, 0.0)
            self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton:
            # 适应 ↔ 1:1 来回切：双击是看图时最顺手的「放大看细节 / 退回全局」
            if abs(self.zoom_percent() - 1.0) < 0.02:
                self.zoom_to_actual()
            else:
                self.zoom_to_fit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event):  # noqa: N802
        key = event.key()
        if key in (Qt.Key_Plus, Qt.Key_Equal):
            self.zoom_in()
            event.accept()
            return
        if key in (Qt.Key_Minus, Qt.Key_Underscore):
            self.zoom_out()
            event.accept()
            return
        if key == Qt.Key_0:
            self.zoom_to_fit()
            event.accept()
            return
        if key == Qt.Key_1:
            self.zoom_to_actual()
            event.accept()
            return
        super().keyPressEvent(event)

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._clamp_offset()
        # 视口变了，适应比例跟着变：同步刷新百分比显示（首次 show 时也靠这一步）
        self._emit_zoom()

    def _on_context_menu(self, pos: QPoint) -> None:
        self.context_menu_requested.emit(self.mapToGlobal(pos))


# ── 预览页 ────────────────────────────────────────────────


class _FindBar(QFrame):
    """文件树和预览页共用查找栏：输入框 + 匹配计数 + 上一个/下一个 + 关闭

    ↑↓ 循环切换，Esc 关闭。文件树允许回车确认当前项。
    """

    query_changed = pyqtSignal(str)
    step_requested = pyqtSignal(int)  # +1 下一个 / -1 上一个
    closed = pyqtSignal()

    def __init__(self, parent: Optional[QWidget] = None, *, placeholder="在文件中查找", confirm=False):
        super().__init__(parent)
        self.setObjectName("file-preview-findbar")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 4, 6, 4)
        lay.setSpacing(2)

        self._confirm = confirm
        self._edit = ChoiceSearch(placeholder, self)
        self._edit.setObjectName("file-preview-find-input")
        self._edit.setToolTip(
            "↑↓ 切换匹配项，回车查看，Esc 关闭" if confirm else "Enter 查找下一个，Shift+Enter 查找上一个，Esc 关闭"
        )
        self._edit.textChanged.connect(self.query_changed.emit)
        self._edit.installEventFilter(self)

        self._prev_btn = TransparentToolButton(self)
        self._prev_btn.setFixedSize(24, 24)
        self._prev_btn.setAccessibleName("上一个匹配项")
        self._prev_btn.setToolTip("上一个（↑ / Shift+Enter / Shift+F3）")
        self._prev_btn.clicked.connect(lambda *_: self.step_requested.emit(-1))

        self._next_btn = TransparentToolButton(self)
        self._next_btn.setFixedSize(24, 24)
        self._next_btn.setAccessibleName("下一个匹配项")
        self._next_btn.setToolTip("下一个（↓ / F3）" if confirm else "下一个（↓ / Enter / F3）")
        self._next_btn.clicked.connect(lambda *_: self.step_requested.emit(1))

        self._close_btn = TransparentToolButton(self)
        self._close_btn.setFixedSize(24, 24)
        self._close_btn.setAccessibleName("关闭查找")
        self._close_btn.setToolTip("关闭查找（Esc）")
        self._close_btn.clicked.connect(self._on_close_clicked)

        for button in (self._prev_btn, self._next_btn, self._close_btn):
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        lay.addWidget(self._edit, 1)
        lay.addWidget(self._prev_btn)
        lay.addWidget(self._next_btn)
        lay.addWidget(self._close_btn)
        self.set_count(0, 0)
        self.hide()

    def _on_close_clicked(self, *_args) -> None:
        """clicked(bool) 带参数，不能直接接零参信号 emit"""
        self.closed.emit()

    def query(self) -> str:
        return self._edit.text()

    def set_count(self, current: int, total: int, truncated: bool = False, *, pending=False, description="") -> None:
        label = "0" if self.query() else ""
        status = "未找到匹配项" if label else ""
        if total:
            label = f"{current + 1}/{total}" + ("+" if truncated else "")
            status = f"第 {current + 1} 项，" + (f"仅显示前 {total} 项" if truncated else f"共 {total} 项")
        # 同一轮匹配内数字区宽度固定，窄面板也给短计数留位置。
        digits = 2 * len(str(total)) + 1 + int(truncated)
        if pending:
            label = label + "…" if total else "…"
            digits += 1
        self._edit.set_feedback(
            label, description or status, digits=digits, progress=(current + 1) / total if total > 1 else 0.0
        )
        self._prev_btn.setEnabled(total > 1 or pending)
        self._next_btn.setEnabled(total > 1 or pending)

    def open_bar(self) -> None:
        self.show()
        self._edit.setFocus()
        self._edit.selectAll()

    def eventFilter(self, obj, event):  # noqa: N802
        if obj is self._edit and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            mods = event.modifiers()
            shift = mods & Qt.KeyboardModifier.ShiftModifier
            if key == Qt.Key.Key_F3 and mods in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ShiftModifier):
                self.step_requested.emit(-1 if shift else 1)
                return True
            if self._confirm and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not shift:
                return False  # QLineEdit.returnPressed 确认当前文件
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Up, Qt.Key.Key_Down):
                back = key == Qt.Key.Key_Up or (key != Qt.Key.Key_Down and shift)
                self.step_requested.emit(-1 if back else 1)
                return True
            if key == Qt.Key.Key_Escape:
                self.closed.emit()
                return True
        return super().eventFilter(obj, event)

    def apply_theme(
        self,
        text_color: QColor,
        secondary: QColor,
        border: QColor,
        family: str,
        font_size: int,
    ) -> None:
        self._edit.setFixedHeight(max(32, font_size + 18))
        border_css = f"rgba({border.red()},{border.green()},{border.blue()},90)"
        self.setStyleSheet(
            f"#file-preview-findbar {{ background: transparent;"
            f"  border-bottom: 1px solid {border_css}; }}"
            f"#file-preview-find-input {{ background: transparent; color: {text_color.name()};"
            f"  border: none; padding: 4px 0; font-family: '{family}'; font-size: {font_size}px; }}"
            f"#file-preview-findbar QToolButton {{ color: {secondary.name()}; background: transparent;"
            f"  border: none; }}"
        )
        for btn, icon in (
            (self._prev_btn, icons.CHEVRON_UP_MED),
            (self._next_btn, icons.CHEVRON_DOWN_MED),
            (self._close_btn, icons.CLOSE),
        ):
            btn.setIconSize(QSize(16, 16))
            btn.setIcon(icon.icon(color=secondary))


# ── markdown 渲染态（插件 WebView / Servo）────────────────

# 页面内滚动条变量：与主程序统一视觉语言对齐（6px 细圆角半透明条，无轨道）
_MD_CSS = """
:root {
  --drifox-scrollbar-size: 6px;
  --drifox-scrollbar-thumb-inset: 0px;
  --drifox-scrollbar-thumb-border-width: 0px;
  --drifox-scrollbar-radius: 3px;
  --drifox-scrollbar-opacity: 1;
  --drifox-scrollbar-track: transparent;
  --drifox-scrollbar-thumb: @SCROLL_THUMB@;
  --drifox-scrollbar-thumb-border-color: transparent;
}
html, body { margin: 0; padding: 0; background: transparent; }
body {
  color: @TEXT@;
  font-family: @FONT_FAMILY@;
  font-size: @FONT_SIZE@px;
  line-height: 1.65;
  padding: 14px 18px 28px;
  word-wrap: break-word;
  overflow-wrap: anywhere;
}
article.md > :first-child { margin-top: 0; }
article.md > :last-child { margin-bottom: 0; }
h1, h2, h3, h4, h5, h6 { color: @TEXT@; font-weight: 600; line-height: 1.3; margin: 1.1em 0 0.55em; }
h1 { font-size: 1.55em; padding-bottom: 0.3em; border-bottom: 1px solid @BORDER@; }
h2 { font-size: 1.32em; padding-bottom: 0.25em; border-bottom: 1px solid @BORDER@; }
h3 { font-size: 1.15em; }
h4 { font-size: 1.02em; }
h5, h6 { font-size: 0.95em; color: @SECONDARY@; }
p { margin: 0.65em 0; }
a { color: @ACCENT@; text-decoration: none; }
a:hover { text-decoration: underline; }
ul, ol { margin: 0.65em 0; padding-left: 1.7em; }
li { margin: 0.22em 0; }
li > p { margin: 0.25em 0; }
blockquote { margin: 0.7em 0; padding: 2px 0 2px 12px; border-left: 3px solid @ACCENT@; color: @SECONDARY@; }
blockquote > :first-child { margin-top: 0; }
blockquote > :last-child { margin-bottom: 0; }
hr { border: none; border-top: 1px solid @BORDER@; margin: 1.1em 0; }
img { max-width: 100%; height: auto; border-radius: 4px; }
table { border-collapse: collapse; border-spacing: 0; width: 100%; margin: 0.75em 0; }
th, td { border: 1px solid @BORDER@; padding: 6px 10px; text-align: left; vertical-align: top; overflow-wrap: anywhere; }
th { background: @TABLE_HEAD_BG@; font-weight: 600; }
tr:nth-child(even) td { background: @TABLE_STRIPE@; }
code { font-family: @MONO_FAMILY@; font-size: 0.92em; background: @CODE_BG@; padding: 1px 5px; border-radius: 4px; }
pre { margin: 0.75em 0; padding: 10px 12px; background: @CODE_BG@; border-radius: 6px; overflow-x: auto; line-height: 1.5; }
pre code { background: transparent; padding: 0; border-radius: 0; font-size: 0.92em; }
.codehilite { background: transparent !important; margin: 0.75em 0; }
.codehilite pre { margin: 0; }
.codehilite span { background: transparent !important; }
"""

# 链接拦截：本地文档不允许直接导航到外部地址，统一交给宿主用默认程序打开
_MD_JS = """
(function () {
  function intercept(channel) {
    document.addEventListener('click', function (e) {
      var el = e.target;
      while (el && el !== document && !(el.tagName === 'A' && el.getAttribute('href'))) el = el.parentElement;
      if (!el || el === document) return;
      var href = el.getAttribute('href') || '';
      if (!href || href.charAt(0) === '#') return;
      e.preventDefault();
      try { channel.objects.preview.openLink(href); } catch (err) {}
    }, true);
  }
  if (window.qt && qt.webChannelTransport && window.QWebChannel) {
    new QWebChannel(qt.webChannelTransport, intercept);
  }
})();
"""


def _markdown_html(
    text: str,
    *,
    is_dark: bool,
    text_color: QColor,
    secondary: QColor,
    accent: QColor,
    border: QColor,
    font_family: str,
    font_size: int,
) -> Optional[str]:
    """markdown → 完整 HTML 文档（供插件 WebView 渲染）；markdown 库不可用/失败返回 None"""
    try:
        import markdown
    except Exception:
        return None
    try:
        md = markdown.Markdown(
            extensions=["fenced_code", "codehilite", "tables"],
            extension_configs={
                "codehilite": {
                    "noclasses": True,
                    "pygments_style": "friendly" if not is_dark else "dracula",
                    "guess_lang": False,
                }
            },
            output_format="html5",
        )
        body = md.convert(text or "")
    except Exception:
        return None
    border_rgba = f"rgba({border.red()},{border.green()},{border.blue()},90)"
    family = (font_family or "Microsoft YaHei").replace("'", "")
    css = (
        _MD_CSS.replace("@TEXT@", text_color.name())
        .replace("@SECONDARY@", secondary.name())
        .replace("@ACCENT@", accent.name())
        .replace("@BORDER@", border_rgba)
        .replace("@CODE_BG@", "rgba(255,255,255,0.07)" if is_dark else "rgba(0,0,0,0.05)")
        .replace("@TABLE_HEAD_BG@", "rgba(255,255,255,0.08)" if is_dark else "rgba(0,0,0,0.045)")
        .replace("@TABLE_STRIPE@", "rgba(255,255,255,0.03)" if is_dark else "rgba(0,0,0,0.02)")
        .replace("@SCROLL_THUMB@", "rgba(255,255,255,0.20)" if is_dark else "rgba(0,0,0,0.22)")
        .replace("@FONT_FAMILY@", f"'{family}', -apple-system, 'PingFang SC', 'Microsoft YaHei', sans-serif")
        .replace("@MONO_FAMILY@", "'SF Mono', 'Cascadia Mono', Menlo, Consolas, 'Courier New', monospace")
        .replace("@FONT_SIZE@", str(int(font_size)))
    )
    return (
        "<!doctype html><html><head><meta charset=\"utf-8\">"
        f"<style>{css}</style></head><body><article class=\"md\">{body}</article>"
        "<script src=\"qrc:///qtwebchannel/qwebchannel.js\"></script>"
        f"<script>{_MD_JS}</script></body></html>"
    )


def _html_preview_document(text: str, *, is_dark: bool) -> str:
    """用户 HTML 文件 → 可预览文档：统一 utf-8 / 滚动条变量，并注入链接拦截脚本"""
    html = text or "<!doctype html><html><body></body></html>"
    thumb = "rgba(255,255,255,0.20)" if is_dark else "rgba(0,0,0,0.22)"
    style = (
        "<style>:root{--drifox-scrollbar-size:6px;--drifox-scrollbar-thumb-inset:0px;"
        "--drifox-scrollbar-thumb-border-width:0px;--drifox-scrollbar-radius:3px;"
        f"--drifox-scrollbar-track:transparent;--drifox-scrollbar-thumb:{thumb};"
        "--drifox-scrollbar-thumb-border-color:transparent;}</style>"
    )
    scripts = (
        '<script src="qrc:///qtwebchannel/qwebchannel.js"></script>'
        f"<script>{_MD_JS}</script>"
    )
    # read_text_full 已解码为 str，setHtml 写入临时文件是 utf-8；已有 charset 声明改成 utf-8
    html, replaced = re.subn(
        r"<meta[^>]+charset\s*=[^>]*>",
        '<meta charset="utf-8">',
        html,
        count=1,
        flags=re.IGNORECASE,
    )
    prefix = ("" if replaced else '<meta charset="utf-8">') + style
    head = re.search(r"<head(?:\s[^>]*)?>", html, flags=re.IGNORECASE)
    if head:
        html = html[: head.end()] + prefix + html[head.end() :]
    else:
        html = prefix + html
    body_end = re.search(r"</body\s*>", html, flags=re.IGNORECASE)
    if body_end:
        html = html[: body_end.start()] + scripts + html[body_end.start() :]
    else:
        html = html + scripts
    return html


# ── 媒体 / 3D 模型 / 思维导图（WebView 只读渲染）──────────────

_MODEL_MAX_TRIS = 200_000
_MODEL_MAX_BYTES = 20 * 1024 * 1024  # 模型文件过大不内嵌渲染（读入 + base64 膨胀占内存）
_MINDMAP_MAX_BYTES = 5 * 1024 * 1024


def _scrollbar_vars_css(is_dark: bool) -> str:
    thumb = "rgba(255,255,255,0.20)" if is_dark else "rgba(0,0,0,0.22)"
    return (
        ":root{--drifox-scrollbar-size:6px;--drifox-scrollbar-thumb-inset:0px;"
        "--drifox-scrollbar-thumb-border-width:0px;--drifox-scrollbar-radius:3px;"
        f"--drifox-scrollbar-track:transparent;--drifox-scrollbar-thumb:{thumb};"
        "--drifox-scrollbar-thumb-border-color:transparent;}"
    )


def _default_theme_colors(is_dark: bool, text_color=None, secondary=None):
    text = text_color or (QColor(228, 228, 232) if is_dark else QColor(28, 28, 32))
    sec = secondary or (QColor(160, 160, 168) if is_dark else QColor(110, 110, 118))
    return text, sec


def _media_page(body: str, *, is_dark: bool, text_color=None, secondary=None, extra_css: str = "", script: str = "") -> str:
    text, _sec = _default_theme_colors(is_dark, text_color, secondary)
    css = (
        _scrollbar_vars_css(is_dark)
        + "html,body{margin:0;padding:0;background:transparent;height:100%;}"
        + f"body{{color:{text.name()};font-family:-apple-system,'PingFang SC','Microsoft YaHei',sans-serif;font-size:14px;}}"
        + extra_css
    )
    return (
        '<!doctype html><html><head><meta charset="utf-8">'
        f"<style>{css}</style></head><body>{body}"
        + (f"<script>{script}</script>" if script else "")
        + "</body></html>"
    )


def _gif_document(path: str, *, is_dark: bool = True, text_color=None, secondary=None) -> str:
    """GIF 动图 → HTML（WebView 渲染，保留多帧动画，居中自适应）"""
    _, sec = _default_theme_colors(is_dark, text_color, secondary)
    err_css = "body{display:flex;align-items:center;justify-content:center;}"
    try:
        size = os.path.getsize(path)
    except OSError as e:
        return _media_page(
            f'<div class="gif-error">无法读取图片：{_html_escape(str(e))}</div>',
            is_dark=is_dark, text_color=text_color, secondary=secondary, extra_css=err_css,
        )
    if size > IMAGE_MAX_BYTES:
        msg = f"图片过大（{size / 1024 / 1024:.1f} MB），请用默认程序打开"
        return _media_page(
            f'<div class="gif-error">{_html_escape(msg)}</div>',
            is_dark=is_dark, text_color=text_color, secondary=secondary, extra_css=err_css,
        )
    # 相对路径经 setHtml 注入的 <base href> 解析到文件所在目录
    src = _html_escape(quote(os.path.basename(path)), quote=True)
    body = (
        '<div class="gif-stage">'
        f'<img src="{src}" alt="">'
        '<div class="gif-error" hidden>无法显示该 GIF，请用默认程序打开</div>'
        "</div>"
    )
    css = (
        "body{display:flex;align-items:center;justify-content:center;}"
        ".gif-stage{display:flex;align-items:center;justify-content:center;"
        "max-width:100%;max-height:100%;padding:12px;box-sizing:border-box;}"
        "img{display:block;max-width:100%;max-height:calc(100vh - 24px);object-fit:contain;}"
        "img[hidden]{display:none;}"
        f".gif-error{{color:{sec.name()};font-size:13px;}}"
        ".gif-error[hidden]{display:none;}"
    )
    script = (
        "(function(){var i=document.querySelector('img'),e=document.querySelector('.gif-error');"
        "if(!i||!e)return;i.addEventListener('error',function(){i.hidden=true;e.hidden=false;});})();"
    )
    return _media_page(
        body, is_dark=is_dark, text_color=text_color, secondary=secondary, extra_css=css, script=script
    )


def _video_document(path: str, *, is_dark: bool = True, text_color=None, secondary=None) -> str:
    text, sec = _default_theme_colors(is_dark, text_color, secondary)
    url = _html_escape(QUrl.fromLocalFile(path).toString(), quote=True)
    border = f"rgba({sec.red()},{sec.green()},{sec.blue()},70)"
    card_bg = "rgba(255,255,255,0.06)" if is_dark else "rgba(0,0,0,0.04)"
    body = (
        '<div class="stage"><div class="player">'
        f'<video controls preload="metadata" src="{url}"></video>'
        '<div class="media-error" id="media-error" hidden>'
        "<strong>此视频格式无法由当前运行环境播放</strong><span>请用默认程序打开</span></div>"
        "</div></div>"
    )
    css = (
        "body{display:flex;align-items:center;justify-content:center;}"
        ".stage{max-width:100%;max-height:100%;padding:16px;box-sizing:border-box;display:flex;align-items:center;justify-content:center;}"
        ".player{max-width:100%;max-height:100%;display:flex;align-items:center;justify-content:center;"
        f"border-radius:12px;border:1px solid {border};background:{card_bg};overflow:hidden;}}"
        ".player.is-error{background:transparent;border-color:transparent;}"
        "video{display:block;max-width:100%;max-height:calc(100vh - 32px);border-radius:12px;outline:none;background:transparent;}"
        "video[hidden]{display:none;}"
        ".media-error{display:flex;flex-direction:column;align-items:center;gap:6px;padding:26px 30px;"
        f"border-radius:12px;border:1px solid {border};background:{card_bg};color:{sec.name()};font-size:13px;text-align:center;}}"
        ".media-error[hidden]{display:none;}"
        f".media-error strong{{color:{text.name()};font-size:14px;font-weight:600;}}"
    )
    script = (
        "(function(){var v=document.querySelector('video'),e=document.getElementById('media-error'),p=document.querySelector('.player');"
        "if(!v||!e)return;var failed=false;"
        "function fail(){if(failed)return;failed=true;v.hidden=true;e.hidden=false;if(p)p.classList.add('is-error');}"
        "function ok(){failed=false;v.hidden=false;e.hidden=true;if(p)p.classList.remove('is-error');}"
        "v.addEventListener('error',fail);v.addEventListener('loadedmetadata',ok);v.addEventListener('canplay',ok);"
        "setTimeout(function(){if(!failed&&v.readyState===0)fail();},2000);})();"
    )
    return _media_page(body, is_dark=is_dark, text_color=text_color, secondary=secondary, extra_css=css, script=script)


def _audio_document(path: str, *, is_dark: bool = True, text_color=None, secondary=None) -> str:
    text, sec = _default_theme_colors(is_dark, text_color, secondary)
    url = _html_escape(QUrl.fromLocalFile(path).toString(), quote=True)
    border = f"rgba({sec.red()},{sec.green()},{sec.blue()},70)"
    card_bg = "rgba(255,255,255,0.06)" if is_dark else "rgba(0,0,0,0.04)"
    body = (
        '<div class="stage"><div class="audio-card">'
        f'<audio controls preload="metadata" src="{url}"></audio>'
        '<div class="media-error" id="media-error" hidden>'
        "<strong>此音频格式无法由当前运行环境播放</strong><span>请用默认程序打开</span></div>"
        "</div></div>"
    )
    css = (
        "body{display:flex;align-items:center;justify-content:center;}"
        ".stage{padding:16px;box-sizing:border-box;max-width:100%;display:flex;align-items:center;justify-content:center;}"
        ".audio-card{display:flex;flex-direction:column;align-items:center;gap:10px;padding:18px 20px;"
        f"border-radius:12px;border:1px solid {border};background:{card_bg};box-sizing:border-box;width:min(560px,calc(100vw - 32px));}}"
        ".audio-card.is-error{background:transparent;border-color:transparent;padding:0;}"
        "audio{width:100%;outline:none;}"
        "audio[hidden]{display:none;}"
        ".media-error{display:flex;flex-direction:column;align-items:center;gap:6px;padding:26px 30px;"
        f"border-radius:12px;border:1px solid {border};background:{card_bg};color:{sec.name()};font-size:13px;text-align:center;}}"
        ".media-error[hidden]{display:none;}"
        f".media-error strong{{color:{text.name()};font-size:14px;font-weight:600;}}"
    )
    script = (
        "(function(){var a=document.querySelector('audio'),e=document.getElementById('media-error'),c=document.querySelector('.audio-card');"
        "if(!a||!e)return;var failed=false;"
        "function fail(){if(failed)return;failed=true;a.hidden=true;e.hidden=false;if(c)c.classList.add('is-error');}"
        "function ok(){failed=false;a.hidden=false;e.hidden=true;if(c)c.classList.remove('is-error');}"
        "a.addEventListener('error',fail);a.addEventListener('loadedmetadata',ok);a.addEventListener('canplay',ok);"
        "setTimeout(function(){if(!failed&&a.readyState===0)fail();},2000);})();"
    )
    return _media_page(body, is_dark=is_dark, text_color=text_color, secondary=secondary, extra_css=css, script=script)


# 3D 模型 WebGL 渲染器（无第三方依赖）：拖动旋转 / 滚轮缩放
_MODEL_JS = r"""
(function () {
  var canvas = document.querySelector('canvas');
  var dataEl = document.getElementById('model-data');
  var hint = document.querySelector('.model-hint');
  if (!canvas || !dataEl) return;
  function decode(b64, Type) {
    var bin = atob(b64 || '');
    var bytes = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    return new Type(bytes.buffer);
  }
  var positions = decode(dataEl.dataset.positions, Float32Array);
  var normals = decode(dataEl.dataset.normals, Float32Array);
  var indices = decode(dataEl.dataset.indices, Uint32Array);
  var gl = canvas.getContext('webgl2', {antialias: true, alpha: true});
  var isWebGL2 = !!gl;
  if (!gl) gl = canvas.getContext('webgl', {antialias: true, alpha: true}) || canvas.getContext('experimental-webgl', {antialias: true, alpha: true});
  if (!gl) { if (hint) hint.textContent = '当前环境不支持 WebGL，无法渲染 3D 模型'; return; }
  var uintOK = isWebGL2 || !!gl.getExtension('OES_element_index_uint');
  if (!uintOK && positions.length / 3 > 65535) { if (hint) hint.textContent = '模型顶点过多，当前环境无法渲染'; return; }
  var min = [Infinity, Infinity, Infinity], max = [-Infinity, -Infinity, -Infinity];
  for (var i = 0; i < positions.length; i += 3) {
    for (var k = 0; k < 3; k++) {
      var v = positions[i + k];
      if (v < min[k]) min[k] = v;
      if (v > max[k]) max[k] = v;
    }
  }
  var center = [(min[0] + max[0]) / 2, (min[1] + max[1]) / 2, (min[2] + max[2]) / 2];
  var radius = 0.5 * Math.sqrt(Math.pow(max[0] - min[0], 2) + Math.pow(max[1] - min[1], 2) + Math.pow(max[2] - min[2], 2)) || 1;
  function compile(type, src) {
    var s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s);
    return gl.getShaderParameter(s, gl.COMPILE_STATUS) ? s : null;
  }
  var vs = compile(gl.VERTEX_SHADER, 'attribute vec3 aPos; attribute vec3 aNormal; uniform mat4 uMVP; uniform mat4 uModel; varying vec3 vNormal; void main(){ vNormal = mat3(uModel) * aNormal; gl_Position = uMVP * vec4(aPos, 1.0); }');
  var fs = compile(gl.FRAGMENT_SHADER, 'precision mediump float; varying vec3 vNormal; uniform vec3 uColor; void main(){ vec3 n = normalize(vNormal); float d = abs(dot(n, normalize(vec3(0.35, 0.6, 0.72)))); float l = 0.32 + 0.68 * d; gl_FragColor = vec4(uColor * l, 1.0); }');
  if (!vs || !fs) { if (hint) hint.textContent = '着色器编译失败'; return; }
  var prog = gl.createProgram(); gl.attachShader(prog, vs); gl.attachShader(prog, fs); gl.linkProgram(prog);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) { if (hint) hint.textContent = '着色器链接失败'; return; }
  gl.useProgram(prog);
  function buffer(data, target) {
    var b = gl.createBuffer(); gl.bindBuffer(target, b); gl.bufferData(target, data, gl.STATIC_DRAW); return b;
  }
  var posBuf = buffer(positions, gl.ARRAY_BUFFER);
  var nrmBuf = buffer(normals, gl.ARRAY_BUFFER);
  var idxBuf = buffer(indices, gl.ELEMENT_ARRAY_BUFFER);
  var aPos = gl.getAttribLocation(prog, 'aPos');
  var aNormal = gl.getAttribLocation(prog, 'aNormal');
  gl.enableVertexAttribArray(aPos); gl.enableVertexAttribArray(aNormal);
  gl.bindBuffer(gl.ARRAY_BUFFER, posBuf); gl.vertexAttribPointer(aPos, 3, gl.FLOAT, false, 0, 0);
  gl.bindBuffer(gl.ARRAY_BUFFER, nrmBuf); gl.vertexAttribPointer(aNormal, 3, gl.FLOAT, false, 0, 0);
  gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, idxBuf);
  gl.uniform3f(gl.getUniformLocation(prog, 'uColor'), @ACCENT_R@, @ACCENT_G@, @ACCENT_B@);
  var uMVP = gl.getUniformLocation(prog, 'uMVP');
  var uModel = gl.getUniformLocation(prog, 'uModel');
  gl.enable(gl.DEPTH_TEST);
  gl.disable(gl.CULL_FACE);
  gl.clearColor(0, 0, 0, 0);
  function mul(a, b) {
    var o = new Array(16);
    for (var c = 0; c < 4; c++) for (var r = 0; r < 4; r++) {
      o[c * 4 + r] = a[r] * b[c * 4] + a[4 + r] * b[c * 4 + 1] + a[8 + r] * b[c * 4 + 2] + a[12 + r] * b[c * 4 + 3];
    }
    return o;
  }
  function perspective(fovy, aspect, near, far) {
    var f = 1 / Math.tan(fovy / 2), nf = 1 / (near - far);
    return [f / aspect, 0, 0, 0, 0, f, 0, 0, 0, 0, (far + near) * nf, -1, 0, 0, 2 * far * near * nf, 0];
  }
  function lookAt(eye, target, up) {
    var zx = eye[0] - target[0], zy = eye[1] - target[1], zz = eye[2] - target[2];
    var zl = Math.sqrt(zx * zx + zy * zy + zz * zz) || 1; zx /= zl; zy /= zl; zz /= zl;
    var xx = up[1] * zz - up[2] * zy, xy = up[2] * zx - up[0] * zz, xz = up[0] * zy - up[1] * zx;
    var xl = Math.sqrt(xx * xx + xy * xy + xz * xz) || 1; xx /= xl; xy /= xl; xz /= xl;
    var yx = zy * xz - zz * xy, yy = zz * xx - zx * xz, yz = zx * xy - zy * xx;
    return [xx, yx, zx, 0, xy, yy, zy, 0, xz, yz, zz, 0,
      -(xx * eye[0] + xy * eye[1] + xz * eye[2]), -(yx * eye[0] + yy * eye[1] + yz * eye[2]), -(zx * eye[0] + zy * eye[1] + zz * eye[2]), 1];
  }
  var theta = 0.7, phi = 0.35, dist = 2.8;
  var scale = 1 / radius;
  var model = [scale, 0, 0, 0, 0, scale, 0, 0, 0, 0, scale, 0, -center[0] * scale, -center[1] * scale, -center[2] * scale, 1];
  function render() {
    var dpr = window.devicePixelRatio || 1;
    var w = canvas.clientWidth || 1, h = canvas.clientHeight || 1;
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
    }
    gl.viewport(0, 0, canvas.width, canvas.height);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    var proj = perspective(0.9, w / h, 0.01, 100);
    var eye = [dist * Math.cos(phi) * Math.sin(theta), dist * Math.sin(phi), dist * Math.cos(phi) * Math.cos(theta)];
    var mvp = mul(mul(proj, lookAt(eye, [0, 0, 0], [0, 1, 0])), model);
    gl.uniformMatrix4fv(uMVP, false, new Float32Array(mvp));
    gl.uniformMatrix4fv(uModel, false, new Float32Array(model));
    gl.drawElements(gl.TRIANGLES, indices.length, uintOK ? gl.UNSIGNED_INT : gl.UNSIGNED_SHORT, 0);
  }
  var dragging = false, lastX = 0, lastY = 0;
  canvas.addEventListener('mousedown', function (e) { dragging = true; lastX = e.clientX; lastY = e.clientY; e.preventDefault(); });
  window.addEventListener('mousemove', function (e) {
    if (!dragging) return;
    theta -= (e.clientX - lastX) * 0.01;
    phi = Math.max(-1.45, Math.min(1.45, phi + (e.clientY - lastY) * 0.01));
    lastX = e.clientX; lastY = e.clientY;
    render();
  });
  window.addEventListener('mouseup', function () { dragging = false; });
  canvas.addEventListener('wheel', function (e) {
    e.preventDefault();
    dist = Math.max(0.4, Math.min(20, dist * Math.exp(e.deltaY * 0.0012)));
    render();
  }, {passive: false});
  var touch = null;
  canvas.addEventListener('touchstart', function (e) {
    touch = e.touches.length === 1 ? {x: e.touches[0].clientX, y: e.touches[0].clientY} : null;
  }, {passive: true});
  canvas.addEventListener('touchmove', function (e) {
    if (!touch || e.touches.length !== 1) return;
    e.preventDefault();
    theta -= (e.touches[0].clientX - touch.x) * 0.01;
    phi = Math.max(-1.45, Math.min(1.45, phi + (e.touches[0].clientY - touch.y) * 0.01));
    touch = {x: e.touches[0].clientX, y: e.touches[0].clientY};
    render();
  }, {passive: false});
  window.addEventListener('resize', render);
  render();
})();
"""


def _obj_mesh(text: str):
    verts = []
    faces = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if parts[0] == "v" and len(parts) >= 4:
            try:
                verts.append((float(parts[1]), float(parts[2]), float(parts[3])))
            except ValueError:
                continue
        elif parts[0] == "f" and len(parts) >= 4:
            idx = []
            for tok in parts[1:]:
                head = tok.split("/")[0]
                try:
                    i = int(head)
                except ValueError:
                    continue
                i = i - 1 if i > 0 else len(verts) + i
                if 0 <= i < len(verts):
                    idx.append(i)
            for k in range(1, len(idx) - 1):
                faces.append((idx[0], idx[k], idx[k + 1]))
                if len(faces) >= _MODEL_MAX_TRIS:
                    break
        if len(faces) >= _MODEL_MAX_TRIS:
            break
    return verts, faces, None


def _stl_mesh(data: bytes):
    if len(data) >= 84:
        n = struct.unpack_from("<I", data, 80)[0]
        if n > 0 and 84 + n * 50 == len(data):
            verts = []
            faces = []
            normals = []
            off = 84
            for _ in range(min(n, _MODEL_MAX_TRIS)):
                nx, ny, nz, ax, ay, az, bx, by, bz, cx, cy, cz = struct.unpack_from("<12f", data, off)
                off += 50
                base = len(verts)
                verts.extend(((ax, ay, az), (bx, by, bz), (cx, cy, cz)))
                faces.append((base, base + 1, base + 2))
                normals.extend(((nx, ny, nz), (nx, ny, nz), (nx, ny, nz)))
            return verts, faces, normals
    text = data.decode("utf-8", "ignore")
    verts = []
    faces = []
    normals = []
    cur = []
    cur_n = (0.0, 0.0, 1.0)
    for raw in text.splitlines():
        parts = raw.strip().split()
        if not parts:
            continue
        if parts[0] == "facet" and len(parts) >= 5 and parts[1] == "normal":
            try:
                cur_n = (float(parts[2]), float(parts[3]), float(parts[4]))
            except ValueError:
                cur_n = (0.0, 0.0, 1.0)
        elif parts[0] == "vertex" and len(parts) >= 4:
            try:
                cur.append((float(parts[1]), float(parts[2]), float(parts[3])))
            except ValueError:
                cur = []
            if len(cur) == 3:
                base = len(verts)
                verts.extend(cur)
                faces.append((base, base + 1, base + 2))
                normals.extend((cur_n, cur_n, cur_n))
                cur = []
                if len(faces) >= _MODEL_MAX_TRIS:
                    break
    return verts, faces, normals


def _mat_mul(a, b):
    return [sum(a[r * 4 + k] * b[k * 4 + c] for k in range(4)) for r in range(4) for c in range(4)]


def _node_matrix(node: dict):
    if "matrix" in node:
        m = node["matrix"]
        return [m[c * 4 + r] for r in range(4) for c in range(4)]
    tx, ty, tz = node.get("translation", [0.0, 0.0, 0.0])
    qx, qy, qz, qw = node.get("rotation", [0.0, 0.0, 0.0, 1.0])
    sx, sy, sz = node.get("scale", [1.0, 1.0, 1.0])
    xx, yy, zz = qx * qx, qy * qy, qz * qz
    xy, xz, yz = qx * qy, qx * qz, qy * qz
    wx, wy, wz = qw * qx, qw * qy, qw * qz
    return [
        (1 - 2 * (yy + zz)) * sx, (2 * (xy + wz)) * sx, (2 * (xz - wy)) * sx, 0.0,
        (2 * (xy - wz)) * sy, (1 - 2 * (xx + zz)) * sy, (2 * (yz + wx)) * sy, 0.0,
        (2 * (xz + wy)) * sz, (2 * (yz - wx)) * sz, (1 - 2 * (xx + yy)) * sz, 0.0,
        tx, ty, tz, 1.0,
    ]


def _apply_matrix(m, p):
    x, y, z = p
    return (
        m[0] * x + m[1] * y + m[2] * z + m[3],
        m[4] * x + m[5] * y + m[6] * z + m[7],
        m[8] * x + m[9] * y + m[10] * z + m[11],
    )


def _apply_dir(m, n):
    x, y, z = n
    return (m[0] * x + m[1] * y + m[2] * z, m[4] * x + m[5] * y + m[6] * z, m[8] * x + m[9] * y + m[10] * z)


def _accessor_data(doc: dict, buffers: list, idx: int):
    acc = doc["accessors"][idx]
    bv = doc["bufferViews"][acc["bufferView"]]
    buf = buffers[bv.get("buffer", 0)]
    ncomp = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}.get(acc["type"], 1)
    fmt = {5120: "b", 5121: "B", 5122: "h", 5123: "H", 5125: "I", 5126: "f"}[acc["componentType"]]
    size = struct.calcsize(fmt)
    stride = bv.get("byteStride") or size * ncomp
    start = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
    out = []
    for i in range(acc["count"]):
        vals = struct.unpack_from("<" + fmt * ncomp, buf, start + i * stride)
        out.append(vals if ncomp > 1 else vals[0])
    return out


def _gltf_mesh(doc: dict, base_dir: str, bin_chunk: Optional[bytes] = None):
    buffers = []
    for b in doc.get("buffers", []):
        uri = b.get("uri")
        if uri is None and bin_chunk is not None:
            buffers.append(bin_chunk)
        elif uri and uri.startswith("data:"):
            buffers.append(base64.b64decode(uri.split(",", 1)[1]))
        elif uri:
            from urllib.parse import unquote

            with open(os.path.join(base_dir, unquote(uri)), "rb") as f:
                buffers.append(f.read())
        else:
            buffers.append(b"")
    verts = []
    faces = []
    normals = []

    def add_primitive(prim, m):
        attrs = prim.get("attributes", {})
        if "POSITION" not in attrs or prim.get("mode", 4) != 4:
            return
        pos = _accessor_data(doc, buffers, attrs["POSITION"])
        nor = _accessor_data(doc, buffers, attrs["NORMAL"]) if "NORMAL" in attrs else None
        idx = _accessor_data(doc, buffers, prim["indices"]) if "indices" in prim else list(range(len(pos)))
        base = len(verts)
        for i, p in enumerate(pos):
            verts.append(_apply_matrix(m, p))
            if nor is not None:
                n = _apply_dir(m, nor[i])
                ln = math.sqrt(n[0] ** 2 + n[1] ** 2 + n[2] ** 2) or 1.0
                normals.append((n[0] / ln, n[1] / ln, n[2] / ln))
        for k in range(0, len(idx) - 2, 3):
            faces.append((base + idx[k], base + idx[k + 1], base + idx[k + 2]))
            if len(faces) >= _MODEL_MAX_TRIS:
                break

    def walk(node_idx, parent_m):
        node = doc["nodes"][node_idx]
        m = _mat_mul(parent_m, _node_matrix(node))
        if "mesh" in node:
            for prim in doc["meshes"][node["mesh"]].get("primitives", []):
                add_primitive(prim, m)
        for c in node.get("children", []):
            walk(c, m)

    ident = [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]
    scenes = doc.get("scenes") or []
    if scenes:
        for n in scenes[doc.get("scene", 0)].get("nodes", []):
            walk(n, ident)
    else:
        for i in range(len(doc.get("nodes", []))):
            walk(i, ident)
    return verts, faces, (normals if normals else None)


def _glb_mesh(data: bytes):
    if len(data) < 12 or data[:4] != b"glTF":
        return None
    off = 12
    doc = None
    bin_chunk = None
    while off + 8 <= len(data):
        clen, ctype = struct.unpack_from("<II", data, off)
        chunk = data[off + 8 : off + 8 + clen]
        if ctype == 0x4E4F534A:
            doc = json.loads(chunk.decode("utf-8"))
        elif ctype == 0x004E4942:
            bin_chunk = chunk
        off += 8 + clen
    if doc is None:
        return None
    return _gltf_mesh(doc, "", bin_chunk)


def _compute_normals(verts, faces):
    normals = [[0.0, 0.0, 0.0] for _ in verts]
    for a, b, c in faces:
        ax, ay, az = verts[a]
        bx, by, bz = verts[b]
        cx, cy, cz = verts[c]
        ux, uy, uz = bx - ax, by - ay, bz - az
        vx, vy, vz = cx - ax, cy - ay, cz - az
        nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        for i in (a, b, c):
            normals[i][0] += nx
            normals[i][1] += ny
            normals[i][2] += nz
    out = []
    for nx, ny, nz in normals:
        ln = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
        out.append((nx / ln, ny / ln, nz / ln))
    return out


def _b64_floats(values) -> str:
    import array

    return base64.b64encode(array.array("f", values).tobytes()).decode("ascii")


def _b64_uints(values) -> str:
    import array

    return base64.b64encode(array.array("I", values).tobytes()).decode("ascii")


def _model_document(path: str, *, is_dark: bool = True, text_color=None, secondary=None) -> str:
    ext = os.path.splitext(path)[1].lower()
    try:
        if os.path.getsize(path) > _MODEL_MAX_BYTES:
            raise ValueError(f"模型文件过大（>{_MODEL_MAX_BYTES // (1024 * 1024)}MB），请用默认程序打开")
        with open(path, "rb") as f:
            data = f.read()
        if ext == ".obj":
            verts, faces, normals = _obj_mesh(_decode_bytes(data))
        elif ext == ".stl":
            verts, faces, normals = _stl_mesh(data)
        elif ext == ".glb":
            res = _glb_mesh(data)
            if not res:
                raise ValueError("GLB 解析失败")
            verts, faces, normals = res
        else:
            res = _gltf_mesh(json.loads(_decode_bytes(data)), os.path.dirname(path))
            verts, faces, normals = res
        if not verts or not faces:
            raise ValueError("模型为空或格式不受支持")
        if normals is None or len(normals) != len(verts):
            normals = _compute_normals(verts, faces)
        positions = []
        for x, y, z in verts:
            positions.extend((x, y, z))
        nrm = []
        for nx, ny, nz in normals:
            nrm.extend((nx, ny, nz))
        indices = []
        for a, b, c in faces[:_MODEL_MAX_TRIS]:
            indices.extend((a, b, c))
    except Exception as e:  # noqa: BLE001 — 模型解析失败统一提示
        return _media_page(
            f'<div class="model-error">无法渲染 3D 模型：{_html_escape(str(e))}</div>',
            is_dark=is_dark,
            text_color=text_color,
            secondary=secondary,
            extra_css="body{display:flex;align-items:center;justify-content:center;}.model-error{opacity:.75;}",
        )
    accent = QColor(122, 162, 247) if is_dark else QColor(40, 100, 200)
    js = (
        _MODEL_JS.replace("@ACCENT_R@", f"{accent.red() / 255:.4f}")
        .replace("@ACCENT_G@", f"{accent.green() / 255:.4f}")
        .replace("@ACCENT_B@", f"{accent.blue() / 255:.4f}")
    )
    body = (
        "<canvas></canvas>"
        '<div class="model-hint">拖动旋转 · 滚轮缩放</div>'
        f'<script id="model-data" data-model="{ext.lstrip(".")}" '
        f'data-positions="{_b64_floats(positions)}" data-normals="{_b64_floats(nrm)}" '
        f'data-indices="{_b64_uints(indices)}"></script>'
    )
    css = (
        "html,body{overflow:hidden;}"
        "canvas{width:100vw;height:100vh;display:block;touch-action:none;cursor:grab;}"
        ".model-hint{position:fixed;left:0;right:0;bottom:10px;text-align:center;font-size:12px;"
        "opacity:.55;pointer-events:none;}"
    )
    return _media_page(body, is_dark=is_dark, text_color=text_color, secondary=secondary, extra_css=css, script=js)


# ── 思维导图（.mm / .opml / .xmind，无第三方依赖）──

def _mindmap_from_mm(text: str):
    root = _ET.fromstring(text)
    node = root.find("node")
    if node is None:
        return None

    def walk(el):
        return {
            "text": el.get("TEXT") or el.get("text") or "",
            "children": [walk(c) for c in el.findall("node")],
        }

    return walk(node)


def _mindmap_from_opml(text: str):
    root = _ET.fromstring(text)
    body = root.find("body")
    if body is None:
        return None
    outline = body.find("outline")
    if outline is None:
        return None

    def walk(el):
        return {
            "text": el.get("text") or "",
            "children": [walk(c) for c in el.findall("outline")],
        }

    return walk(outline)


def _mindmap_from_xmind(path: str):
    with zipfile.ZipFile(path) as zf:
        names = set(zf.namelist())
        if "content.json" in names:
            if zf.getinfo("content.json").file_size > _MINDMAP_MAX_BYTES:
                raise ValueError("思维导图内容过大，请用默认程序打开")
            sheets = json.loads(zf.read("content.json").decode("utf-8"))
            if not sheets:
                return None
            root_topic = sheets[0].get("rootTopic") or {}

            def walk(topic):
                children = topic.get("children") or {}
                kids = list(children.get("attached") or []) + list(children.get("detached") or [])
                return {"text": topic.get("title") or "", "children": [walk(c) for c in kids]}

            return walk(root_topic)
        if "content.xml" in names:
            root = _ET.fromstring(zf.read("content.xml"))
            topic = root.find(".//sheet/topic")
            if topic is None:
                return None

            def walk(el):
                title = el.findtext("title") or ""
                kids = el.findall("children/topics/topic")
                return {"text": title, "children": [walk(c) for c in kids]}

            return walk(topic)
    return None


def _mindmap_tree_html(node: dict, depth: int = 0, counter: Optional[list] = None) -> str:
    if counter is None:
        counter = [0]
    counter[0] += 1
    if counter[0] > 3000:
        return ""
    cls = "mm-node mm-root" if depth == 0 else "mm-node"
    text = _html_escape(str(node.get("text") or ""))
    children = node.get("children") or []
    inner = "".join(_mindmap_tree_html(c, depth + 1, counter) for c in children)
    sub = f"<ul>{inner}</ul>" if inner else ""
    return f'<li><span class="{cls}">{text}</span>{sub}</li>'


def _mindmap_document(path: str, *, is_dark: bool = True, text_color=None, secondary=None) -> str:
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext != ".xmind" and os.path.getsize(path) > _MINDMAP_MAX_BYTES:
            raise ValueError(f"思维导图文件过大（>{_MINDMAP_MAX_BYTES // (1024 * 1024)}MB），请用默认程序打开")
        if ext == ".xmind":
            tree = _mindmap_from_xmind(path)
        else:
            with open(path, "rb") as f:
                text = _decode_bytes(f.read())
            tree = _mindmap_from_opml(text) if ext == ".opml" else _mindmap_from_mm(text)
        if not tree:
            raise ValueError("思维导图内容为空或格式不受支持")
        body = f'<div class="mindmap"><ul class="mm-tree">{_mindmap_tree_html(tree)}</ul></div>'
    except Exception as e:  # noqa: BLE001
        return _media_page(
            f'<div class="model-error">无法渲染思维导图：{_html_escape(str(e))}</div>',
            is_dark=is_dark,
            text_color=text_color,
            secondary=secondary,
            extra_css="body{display:flex;align-items:center;justify-content:center;}.model-error{opacity:.75;}",
        )
    _text, sec = _default_theme_colors(is_dark, text_color, secondary)
    line = "rgba(255,255,255,0.20)" if is_dark else "rgba(0,0,0,0.18)"
    node_bg = "rgba(255,255,255,0.06)" if is_dark else "rgba(0,0,0,0.04)"
    css = (
        ".mindmap{padding:20px 28px;display:flex;align-items:center;min-height:100vh;box-sizing:border-box;}"
        ".mm-tree,.mm-tree ul{list-style:none;margin:0;padding:0;}"
        ".mm-tree{display:flex;flex-direction:column;justify-content:center;}"
        ".mm-tree li{position:relative;display:flex;align-items:center;padding:4px 0 4px 28px;}"
        ".mm-tree > li{padding-left:0;}"
        ".mm-tree li::before{content:'';position:absolute;left:0;top:50%;width:28px;border-top:1px solid " + line + ";}"
        ".mm-tree > li::before{display:none;}"
        ".mm-tree li::after{content:'';position:absolute;left:0;top:0;bottom:0;border-left:1px solid " + line + ";}"
        ".mm-tree > li::after{display:none;}"
        ".mm-tree li:first-child::after{top:50%;}"
        ".mm-tree li:last-child::after{bottom:50%;}"
        ".mm-tree li:only-child::after{display:none;}"
        ".mm-tree li > ul{margin-left:28px;display:flex;flex-direction:column;justify-content:center;position:relative;}"
        ".mm-tree li > ul::before{content:'';position:absolute;left:-28px;top:50%;width:28px;border-top:1px solid " + line + ";}"
        ".mm-node{display:inline-block;padding:4px 10px;border-radius:8px;border:1px solid " + line + ";background:" + node_bg + ";white-space:nowrap;}"
        ".mm-root{border-color:transparent;font-weight:600;}"
    )
    return _media_page(body, is_dark=is_dark, text_color=text_color, secondary=secondary, extra_css=css)


def build_media_document(path: str, *, is_dark: bool = True, text_color=None, secondary=None) -> Tuple[str, str]:
    """媒体类文件 → (完整 HTML 文档, kind)；不支持的返回 ("", "")"""
    ext = os.path.splitext(path)[1].lower()
    if ext in _GIF_EXTS:
        return _gif_document(path, is_dark=is_dark, text_color=text_color, secondary=secondary), "gif"
    if ext in _VIDEO_EXTS:
        return _video_document(path, is_dark=is_dark, text_color=text_color, secondary=secondary), "video"
    if ext in _AUDIO_EXTS:
        return _audio_document(path, is_dark=is_dark, text_color=text_color, secondary=secondary), "audio"
    if ext in _MODEL_EXTS:
        return _model_document(path, is_dark=is_dark, text_color=text_color, secondary=secondary), "model"
    if ext in _MINDMAP_EXTS:
        return _mindmap_document(path, is_dark=is_dark, text_color=text_color, secondary=secondary), "mindmap"
    return "", ""


# ── SVG / CSV / JSON 渲染文档（三态渲染态）──

def _svg_document(text: str, *, is_dark: bool = True) -> str:
    """SVG 文本 → 可预览 HTML（居中自适应 + 统一滚动条变量 + 链接拦截）"""
    body = (text or "").strip()
    body = re.sub(r"^\s*<\?xml[^>]*\?>\s*", "", body)
    body = re.sub(r"^\s*<!DOCTYPE[^>]*>\s*", "", body, flags=re.IGNORECASE)
    css = (
        _scrollbar_vars_css(is_dark)
        + "html,body{margin:0;padding:0;background:transparent;}"
        "body{display:flex;align-items:center;justify-content:center;min-height:100vh;padding:12px;box-sizing:border-box;}"
        "svg{max-width:100%;max-height:calc(100vh - 24px);height:auto;}"
    )
    scripts = (
        '<script src="qrc:///qtwebchannel/qwebchannel.js"></script>'
        f"<script>{_MD_JS}</script>"
    )
    return (
        '<!doctype html><html><head><meta charset="utf-8">'
        f"<style>{css}</style></head><body>{body}{scripts}</body></html>"
    )


def _csv_document(
    text: str,
    *,
    is_dark: bool,
    text_color: QColor,
    secondary: QColor,
    accent: QColor,
    border: QColor,
    font_family: str,
    font_size: int,
    delimiter: str = ",",
) -> Optional[str]:
    """CSV/TSV → HTML 表格（首行表头，限 1000 行 × 60 列）"""
    try:
        rows = list(csv.reader(text.splitlines(), delimiter=delimiter))
    except Exception:
        return None
    rows = [r for r in rows if r]
    if not rows:
        return None
    truncated = len(rows) > 1000
    if truncated:
        rows = rows[:1000]
    max_cols = max(len(r) for r in rows)
    if max_cols > 60:
        rows = [r[:60] for r in rows]
        max_cols = 60
    border_rgba = f"rgba({border.red()},{border.green()},{border.blue()},90)"
    family = (font_family or "Microsoft YaHei").replace("'", "")
    head = "".join(f"<th>{_html_escape(c)}</th>" for c in rows[0])
    body_rows = []
    for row in rows[1:]:
        cells = list(row) + [""] * (max_cols - len(row))
        body_rows.append("<tr>" + "".join(f"<td>{_html_escape(c)}</td>" for c in cells) + "</tr>")
    note = '<div class="csv-note">仅显示前 1000 行</div>' if truncated else ""
    body = f'<div class="csv-wrap"><table><thead><tr>{head}</tr></thead><tbody>{"".join(body_rows)}</tbody></table>{note}</div>'
    th_bg = "rgba(255,255,255,0.08)" if is_dark else "rgba(0,0,0,0.045)"
    stripe = "rgba(255,255,255,0.03)" if is_dark else "rgba(0,0,0,0.02)"
    css = (
        _scrollbar_vars_css(is_dark)
        + "html,body{margin:0;padding:0;background:transparent;}"
        + f"body{{color:{text_color.name()};font-family:'{family}',-apple-system,'PingFang SC','Microsoft YaHei',sans-serif;font-size:{int(font_size)}px;}}"
        + ".csv-wrap{padding:12px 14px 24px;}"
        + "table{border-collapse:collapse;width:100%;}"
        + f"th,td{{border:1px solid {border_rgba};padding:6px 10px;text-align:left;vertical-align:top;overflow-wrap:anywhere;white-space:pre-wrap;}}"
        + f"th{{background:{th_bg};font-weight:600;position:sticky;top:0;}}"
        + f"tr:nth-child(even) td{{background:{stripe};}}"
        + f".csv-note{{margin-top:8px;color:{secondary.name()};font-size:12px;}}"
    )
    return (
        '<!doctype html><html><head><meta charset="utf-8">'
        f"<style>{css}</style></head><body>{body}</body></html>"
    )


def _json_document(
    text: str,
    *,
    is_dark: bool,
    text_color: QColor,
    secondary: QColor,
    accent: QColor,
    border: QColor,
    font_family: str,
    font_size: int,
) -> Optional[str]:
    """JSON → 可折叠 HTML 树（details/summary，无 JS；限 5000 节点）"""
    try:
        data = json.loads(text)
    except Exception:
        return None
    colors = {
        "str": "#98c379" if is_dark else "#2e7d32",
        "num": "#d19a66" if is_dark else "#b35c00",
        "bool": "#c678dd" if is_dark else "#8e24aa",
    }
    counter = [0]
    max_nodes = 5000

    def render_container(left: str, items: list[str], right: str) -> str:
        # 展开时右括号与左括号同级，折叠时由 summary 补上省略号和右括号。
        return (
            f'<details open><summary class="j-punct" data-close="{right}">{left}</summary>'
            f'<div class="j-children">{"".join(items)}</div>'
            f'<div class="j-punct">{right}</div></details>'
        )

    def render(value) -> str:
        counter[0] += 1
        if counter[0] > max_nodes:
            return '<span class="j-null">…</span>'
        if isinstance(value, dict):
            if not value:
                return '<span class="j-punct">{}</span>'
            items = []
            for k, v in value.items():
                if counter[0] > max_nodes:
                    items.append('<div class="j-row"><span class="j-null">…</span></div>')
                    break
                items.append(
                    f'<div class="j-row"><span class="j-key">{_html_escape(str(k))}</span>'
                    f'<span class="j-punct">: </span>{render(v)}</div>'
                )
            return render_container("{", items, "}")
        if isinstance(value, list):
            if not value:
                return '<span class="j-punct">[]</span>'
            items = []
            for v in value:
                if counter[0] > max_nodes:
                    items.append('<div class="j-row"><span class="j-null">…</span></div>')
                    break
                items.append(f'<div class="j-row">{render(v)}</div>')
            return render_container("[", items, "]")
        if isinstance(value, bool):
            return f'<span class="j-bool">{"true" if value else "false"}</span>'
        if value is None:
            return '<span class="j-null">null</span>'
        if isinstance(value, (int, float)):
            return f'<span class="j-num">{_html_escape(str(value))}</span>'
        return f'<span class="j-str">&quot;{_html_escape(str(value))}&quot;</span>'

    body = f'<div class="json-tree">{render(data)}</div>'
    border_rgba = f"rgba({border.red()},{border.green()},{border.blue()},70)"
    css = (
        _scrollbar_vars_css(is_dark)
        + "html,body{margin:0;padding:0;background:transparent;}"
        + f"body{{color:{text_color.name()};}}"
        + ".json-tree{padding:12px 16px 24px;font-family:'SF Mono','Cascadia Mono',Menlo,Consolas,monospace;"
        + f"font-size:{max(11, int(font_size) - 1)}px;line-height:1.55;}}"
        + ".j-children{margin-left:14px;padding-left:10px;border-left:1px solid " + border_rgba + ";}"
        + "summary{cursor:pointer;list-style:none;outline:none;}"
        + "summary::-webkit-details-marker{display:none;}"
        + 'details:not([open])>summary::after{content:"…" attr(data-close);}'
        + ".j-row{white-space:pre-wrap;overflow-wrap:anywhere;}"
        + f".j-key{{color:{accent.name()};}}"
        + f".j-punct{{color:{secondary.name()};}}"
        + f".j-str{{color:{colors['str']};}}"
        + f".j-num{{color:{colors['num']};}}"
        + f".j-bool{{color:{colors['bool']};}}"
        + f".j-null{{color:{secondary.name()};}}"
    )
    return (
        '<!doctype html><html><head><meta charset="utf-8">'
        f"<style>{css}</style></head><body>{body}</body></html>"
    )


def request_browser(url: QUrl) -> bool:
    if url.isLocalFile() and not url.toLocalFile().lower().endswith((".htm", ".html", ".xhtml")):
        return False
    if url.scheme() not in ("http", "https", "file"):
        return False
    try:
        handler = caps_for("browser.open", surface="ui")
        return bool(handler and handler(url.toString(QUrl.FullyEncoded)))
    except (PermissionError, RuntimeError):
        return False


class _MdLinkBridge(QObject):
    """markdown 渲染页的链接桥：JS 拦截 <a> 点击后交给宿主打开"""

    def __init__(self, page, parent=None):
        super().__init__(parent)
        self._page = page

    @pyqtSlot(str)
    def openLink(self, href: str) -> None:
        self._page._open_md_link(href)


def video_poster(path, *, max_side):
    return use("service.qt_frontend:video_poster")(path, max_side=max_side)


class _SceneVideoView(QGraphicsView):
    """在普通 Qt 视口绘制视频，不创建原生视频子窗口。"""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        scene = QGraphicsScene(self)
        self.setScene(scene)
        self.output = QGraphicsVideoItem()
        scene.addItem(self.output)
        self.setFrameShape(QFrame.NoFrame)
        self.setBackgroundBrush(QBrush(Qt.black))
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

    def resizeEvent(self, event):  # noqa: N802 (Qt 命名)
        super().resizeEvent(event)
        size = self.viewport().size()
        self.setSceneRect(0, 0, size.width(), size.height())
        self.output.setSize(QSizeF(size))


class _MediaPlayerView(QWidget):
    """视频/音频播放器（QtMultimedia）：播放/暂停、进度、时间、音量、错误提示

    Servo 宿主未链接 GStreamer，本地文档的 <video>/<audio> 无法加载媒体；
    改用系统媒体后端（macOS AVFoundation）直接播放本地文件。
    """

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._path = ""
        self._kind = ""
        self._stopped = True
        self._duration = 0
        self._seeking = False
        self._player = None
        self._video_attached = False
        self._muted = False
        self._poster_tasks = None
        self._poster_job = None
        self._poster_generation = 0
        self._pending_video = QTimer(self)
        self._pending_video.setSingleShot(True)
        self._pending_video.timeout.connect(self._set_media)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._video_host = QWidget(self)
        vh = QStackedLayout(self._video_host)
        vh.setStackingMode(QStackedLayout.StackAll)
        vh.setContentsMargins(0, 0, 0, 0)
        self._poster = VideoCover(self._video_host)
        self._video = None
        self._video_output = None
        try:
            if sys.platform in ("win32", "darwin"):
                # QVideoWidget 会把祖先和兄弟控件转成原生窗口，干扰主界面的鼠标命中。
                if QGraphicsVideoItem is not None:
                    self._video = _SceneVideoView(self._video_host)
                    self._video_output = self._video.output
            elif QVideoWidget is not None:
                self._video = self._video_output = QVideoWidget(self._video_host)
        except Exception:
            self._video = self._video_output = None
        self._video_click_target = self._video.viewport() if isinstance(self._video, _SceneVideoView) else self._video
        if self._video is not None:
            self._video.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
            self._video_click_target.installEventFilter(self)
            vh.addWidget(self._video)
            if isinstance(self._video, _SceneVideoView):
                self._video_output.nativeSizeChanged.connect(self._on_video_size)
        vh.addWidget(self._poster)
        vh.setCurrentWidget(self._poster)
        self._poster.installEventFilter(self)
        self._poster.hide()

        self._audio_card = QFrame(self)
        self._audio_card.setObjectName("media-audio-card")
        ac = QVBoxLayout(self._audio_card)
        ac.setContentsMargins(20, 18, 20, 18)
        ac.setSpacing(8)
        self._audio_title = QLabel("", self._audio_card)
        self._audio_title.setAlignment(Qt.AlignCenter)
        ac.addWidget(self._audio_title)

        self._error_label = QLabel("", self)
        self._error_label.setAlignment(Qt.AlignCenter)
        self._error_label.setWordWrap(True)

        self._controls = QFrame(self)
        self._controls.setObjectName("media-controls")
        row = QHBoxLayout(self._controls)
        row.setContentsMargins(10, 6, 10, 6)
        row.setSpacing(8)
        self._play_btn = QToolButton(self._controls)
        self._play_btn.setAutoRaise(True)
        self._play_btn.setFixedSize(28, 28)
        self._play_btn.clicked.connect(self._toggle_play)
        self._slider = QSlider(Qt.Horizontal, self._controls)
        self._slider.setRange(0, 0)
        self._slider.sliderPressed.connect(self._on_slider_pressed)
        self._slider.sliderMoved.connect(self._on_slider_moved)
        self._slider.sliderReleased.connect(self._on_slider_released)
        self._time_label = QLabel("00:00 / 00:00", self._controls)
        self._time_label.setObjectName("media-time")
        self._mute_btn = QToolButton(self._controls)
        self._mute_btn.setAutoRaise(True)
        self._mute_btn.setFixedSize(26, 26)
        self._mute_btn.clicked.connect(self._toggle_mute)
        self._volume = QSlider(Qt.Horizontal, self._controls)
        self._volume.setRange(0, 100)
        self._volume.setValue(80)
        self._volume.setFixedWidth(80)
        self._volume.valueChanged.connect(self._on_volume)
        row.addWidget(self._play_btn)
        row.addWidget(self._slider, 1)
        row.addWidget(self._time_label)
        row.addWidget(self._mute_btn)
        row.addWidget(self._volume)

        layout.addWidget(self._video_host, 1)
        layout.addWidget(self._audio_card, 1)
        layout.addWidget(self._error_label, 1)
        layout.addWidget(self._controls)

        self._video_host.setVisible(False)
        self._audio_card.setVisible(False)
        self._error_label.setVisible(False)
        self._controls.setVisible(False)
        self._set_icons()

    # ── 公开接口 ──

    def load(self, path: str, kind: str) -> None:
        if not self._stopped:
            self.stop()
        self._path = path
        self._kind = kind
        self._pending_video.stop()
        self._stopped = False
        self._error_label.setVisible(False)
        video_mode = kind == "video"
        self._video_host.setVisible(video_mode and self._video is not None)
        self._audio_card.setVisible(not video_mode)
        self._controls.setVisible(True)
        self._audio_title.setText(os.path.basename(path) or path)
        self._slider.setRange(0, 0)
        self._slider.setValue(0)
        self._duration = 0
        self._time_label.setText("00:00 / 00:00")
        try:
            if os.path.getsize(path) == 0:
                self._show_error("文件为空（0 字节），请等待写入完成后刷新预览，或重新生成文件")
                return
        except OSError as exc:
            self._show_error(f"无法读取媒体文件：{exc}")
            return
        player = self._ensure_player()
        if player is None or (video_mode and self._video is None):
            self._show_error("当前环境不支持媒体播放，请用默认程序打开")
            return
        try:
            player.stop()
            # 同一个页面可从视频切到音频；音频不能继承旧的视频输出。
            if self._video_attached != video_mode:
                output = self._video_output if video_mode else None
                if video_mode and sys.platform == "win32" and isinstance(self._video, _SceneVideoView):
                    # QGraphicsVideoItem 首绘才连接表面。封面遮挡时 DirectShow 会因无输出而报 InvalidMedia。
                    output = output.videoSurface()
                player.setVideoOutput(output)
                self._video_attached = video_mode
            # Windows 后端刚开始解码就同步卸载可能卡住，合并同一轮事件里的视频切换。
            if video_mode and sys.platform == "win32":
                self._pending_video.start(0)
            else:
                self._set_media()
        except Exception as e:  # noqa: BLE001
            self._show_error(f"媒体加载失败：{e}")
            return
        if video_mode:
            self._show_poster()
        self._set_icons()

    def _set_media(self) -> None:
        try:
            self._player.setMedia(QMediaContent(QUrl.fromLocalFile(self._path)))
        except Exception as e:  # noqa: BLE001
            self._show_error(f"媒体加载失败：{e}")

    def _show_poster(self) -> None:
        self._poster.set_playing(False)
        self._poster.show()
        self._poster.raise_()
        if not self._poster.image.isNull() or self._poster_job is not None:
            return
        path, generation = self._path, self._poster_generation

        def accept(image):
            if generation == self._poster_generation:
                self._poster_job = None
                self._poster.set_image(image)  # 开播后只更新图像，不重新盖住画面

        try:
            if self._poster_tasks is None:
                pool = pool_for("file-tree", surface="ui", host=self.window())
                if pool is None:
                    return
                self._poster_tasks = pool.branch("task.background", owner=self)
            self._poster_job = self._poster_tasks["task.background"](
                lambda _: read_cover(path, video_poster),
                name="file-tree-video-poster",
                on_done=accept,
                on_error=lambda _: accept(QImage()),
            )
        except (KeyError, PermissionError, RuntimeError) as exc:
            logger.debug(f"[FilePreview] 无法加载视频封面，保留播放入口: {exc}")

    def _on_video_size(self, size) -> None:
        # AVFoundation 的 PlayingState 早于视频表面就绪，不能在按钮点击时就撤封面。
        if not size.isEmpty() and self._player and self._player.state() != QMediaPlayer.StoppedState:
            self._poster.hide()

    def stop(self) -> None:
        """取消待加载视频与封面，卸下媒体。重新显示时按文件版本取缓存。"""
        self._pending_video.stop()
        self._stopped = True
        self._poster_generation += 1
        if self._poster_job is not None:
            self._poster_job.cancel()
            self._poster_job = None
        self._poster.hide()
        self._poster.set_image(QImage())
        player = self._player
        if player is not None:
            try:
                player.stop()
                player.setMedia(QMediaContent())
                if self._video_attached and sys.platform == "darwin":
                    # Qt5 AVFoundation 卸下视频后复用播放器会出现进度在走、表面却不再激活。
                    self._muted = player.isMuted()
                    player.blockSignals(True)
                    player.setVideoOutput(None)
                    player.deleteLater()
                    self._player = None
                    self._video_attached = False
            except RuntimeError:
                pass

    def is_stopped(self) -> bool:
        return self._stopped

    def apply_theme(self, colors: dict) -> None:
        colors = colors or {}
        text = colors.get("text", QColor(220, 220, 220))
        sec = colors.get("text_secondary", QColor(150, 150, 150))
        accent = colors.get("accent", QColor(80, 150, 220))
        border = colors.get("border", QColor(255, 255, 255, 30))
        is_dark = bool(colors.get("is_dark", True))
        border_css = f"rgba({border.red()},{border.green()},{border.blue()},90)"
        card_bg = "rgba(255,255,255,0.06)" if is_dark else "rgba(0,0,0,0.04)"
        self.setStyleSheet(
            f"#media-controls {{ background: transparent; border-top: 1px solid {border_css}; }}"
            f"#media-audio-card {{ background: {card_bg}; border: 1px solid {border_css}; border-radius: 12px; }}"
            f"QLabel {{ color: {text.name()}; background: transparent; }}"
            f"#media-time {{ color: {sec.name()}; }}"
            "QToolButton { background: transparent; border: none; }"
            "QSlider::groove:horizontal { height: 4px; background: rgba(128,128,128,0.35); border-radius: 2px; }"
            f"QSlider::sub-page:horizontal {{ background: {accent.name()}; border-radius: 2px; }}"
            f"QSlider::handle:horizontal {{ width: 12px; height: 12px; margin: -4px 0; border-radius: 6px; background: {accent.name()}; }}"
        )

    # ── 播放器内部 ──

    def _ensure_player(self):
        if self._player is not None:
            return self._player
        if not _HAS_MULTIMEDIA:
            return None
        try:
            if isinstance(self._video, _SceneVideoView):
                player = QMediaPlayer(self, QMediaPlayer.VideoSurface)
            else:
                player = QMediaPlayer(self)
        except Exception:
            return None
        player.positionChanged.connect(self._on_position)
        player.durationChanged.connect(self._on_duration)
        player.mediaStatusChanged.connect(self._on_status)
        player.error.connect(self._on_error)
        player.stateChanged.connect(self._on_state)
        player.setVolume(self._volume.value())
        player.setMuted(self._muted)
        self._player = player
        return player

    def _error_text(self) -> str:
        if self._kind == "audio":
            return "此音频格式无法由当前运行环境播放，请用默认程序打开"
        return "此视频格式无法由当前运行环境播放，请用默认程序打开"

    def _show_error(self, message: str) -> None:
        if not message:
            return
        self._error_label.setText(message)
        self._error_label.setVisible(True)
        self._video_host.setVisible(False)
        self._audio_card.setVisible(False)
        self._controls.setVisible(False)

    def _hide_error(self) -> None:
        if not self._error_label.isVisible():
            return
        self._error_label.setVisible(False)
        video_mode = self._kind == "video"
        self._video_host.setVisible(video_mode and self._video is not None)
        self._audio_card.setVisible(not video_mode)
        self._controls.setVisible(True)

    @staticmethod
    def _format_time(ms: int) -> str:
        total = max(0, int(ms)) // 1000
        return f"{total // 60:02d}:{total % 60:02d}"

    def _update_time(self, pos: int, dur: int) -> None:
        self._time_label.setText(f"{self._format_time(pos)} / {self._format_time(dur)}")

    def _set_icons(self) -> None:
        st = self.style()
        playing = self._player is not None and self._player.state() == QMediaPlayer.PlayingState
        self._play_btn.setIcon(st.standardIcon(QStyle.SP_MediaPause if playing else QStyle.SP_MediaPlay))
        muted = self._player is not None and self._player.isMuted()
        self._mute_btn.setIcon(st.standardIcon(QStyle.SP_MediaVolumeMuted if muted else QStyle.SP_MediaVolume))

    def _toggle_play(self) -> None:
        player = self._player
        if player is None:
            return
        if player.state() == QMediaPlayer.PlayingState:
            player.pause()
        else:
            player.play()

    def _toggle_mute(self) -> None:
        player = self._player
        if player is None:
            return
        player.setMuted(not player.isMuted())
        self._set_icons()

    def _on_volume(self, value: int) -> None:
        if self._player is not None:
            self._player.setVolume(int(value))

    def _on_position(self, ms: int) -> None:
        # QVideoWidget 没有 nativeSizeChanged；等播放时钟实际走动后再移除覆盖层。
        if ms > 0 and not isinstance(self._video, _SceneVideoView) and self._player:
            if self._player.state() == QMediaPlayer.PlayingState:
                self._poster.hide()
        if not self._seeking:
            self._slider.setValue(int(ms))
        self._update_time(ms, self._duration)

    def _on_duration(self, ms: int) -> None:
        self._duration = int(ms)
        self._slider.setRange(0, max(0, self._duration))
        pos = self._player.position() if self._player is not None else 0
        self._update_time(pos, self._duration)

    def _on_slider_pressed(self) -> None:
        self._seeking = True

    def _on_slider_moved(self, ms: int) -> None:
        self._update_time(ms, self._duration)

    def _on_slider_released(self) -> None:
        self._seeking = False
        if self._player is not None:
            self._player.setPosition(self._slider.value())

    def _on_state(self, state) -> None:
        self._set_icons()
        if self._kind == "video" and not self._poster.isHidden():
            self._poster.set_playing(state == QMediaPlayer.PlayingState)
            if isinstance(self._video, _SceneVideoView):
                self._on_video_size(self._video_output.nativeSize())

    def _on_status(self, status) -> None:
        if status == QMediaPlayer.InvalidMedia:
            self._show_error(self._error_text())
        elif status in (QMediaPlayer.LoadedMedia, QMediaPlayer.BufferedMedia, QMediaPlayer.BufferingMedia):
            self._hide_error()
        elif status == QMediaPlayer.EndOfMedia:
            if self._kind == "video" and not self._stopped:
                self._show_poster()
            self._slider.setValue(0)
            self._update_time(0, self._duration)
            self._set_icons()

    def _on_error(self, err) -> None:
        try:
            if int(err) == int(QMediaPlayer.NoError):
                return
        except Exception:
            pass
        self._show_error(self._error_text())

    def eventFilter(self, obj, event):  # noqa: N802 (Qt 命名)
        if (
            (obj is self._video_click_target or obj is self._poster)
            and event.type() == QEvent.MouseButtonRelease
            and event.button() == Qt.LeftButton
        ):
            self._toggle_play()
            return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event):  # noqa: N802 (Qt 命名)
        if event.key() in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter):
            self._toggle_play()
            event.accept()
            return
        super().keyPressEvent(event)


class _SpeakerColors(QSyntaxHighlighter):
    def __init__(self, document, page):
        super().__init__(document)
        self._user = QColor("#2DD4BF" if page._is_dark else "#0D9488")
        self._assistant = page._accent_color

    def highlightBlock(self, text):
        if text.startswith(("用户: ", "助手: ")):
            fmt = QTextCharFormat()
            fmt.setFontWeight(QFont.DemiBold)
            fmt.setForeground(self._user if text.startswith("用户:") else self._assistant)
            self.setFormat(0, 3, fmt)


class FilePreviewPage(QWidget):
    """卡片内预览页：顶栏（返回 + 文件名 + 视图开关 + 打开方式）+ 内容区"""

    back_requested = pyqtSignal()
    open_with_requested = pyqtSignal(str)  # 展开程序列表（参数为当前文件路径）
    open_default_requested = pyqtSignal(str)  # 用系统默认程序直接打开
    context_menu_requested = pyqtSignal(QPoint)  # 代码区右键（全局坐标）

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._path = ""
        self._kind = ""
        self._readonly_id = ""
        self._readonly_source = ""
        self._md_mode = "render"  # markdown 三态：render / source_hl / source_plain
        self._md_text = ""
        self._md_skipped = ""
        self._md_source_loaded = False
        self._md_render_key: Tuple = ()
        self._md_token = 0
        # markdown 渲染态：插件 WebView（Servo）优先，加载失败/不可用时回退 QTextBrowser
        self._md_web = None
        self._md_web_ok = False
        self._md_web_disabled = False
        self._md_web_released = False  # 隐藏时已释放 WebView，再次显示需重渲染
        self._md_channel = None
        self._md_bridge = None
        self._font_family = self.font().family()
        self._font_size = 14
        self._text_color = QColor(220, 220, 220)
        self._secondary_color = QColor(150, 150, 150)
        self._accent_color = QColor(80, 150, 220)
        self._border_color = QColor(255, 255, 255, 30)
        self._is_dark = True
        self._has_opener_icon = False
        self._opener_ext = None
        self._opener_job = None
        self._opener_tasks = None
        self._opener_timer = QTimer(self)
        self._opener_timer.setSingleShot(True)
        self._opener_timer.timeout.connect(self._query_current_opener)
        self._zoom_label_enabled = False  # 卡片内页默认不显示百分比（窄栏让给文件名）
        # ── 编辑 / 查找状态 ──
        self._text_meta: dict = {}
        self._edit_mode = False
        self._edit_allowed = True
        self._find_ranges: list[tuple[int, int]] = []
        self._find_window = (0, 0)
        self._find_truncated = False
        self._find_index = -1
        self.prompt_unsaved: Optional[Callable[[str], int]] = None  # 返回 QMessageBox 标准按钮
        self.prompt_overwrite: Optional[Callable[[str], bool]] = None
        self._find_timer = QTimer(self)
        self._find_timer.setSingleShot(True)
        self._find_timer.setInterval(180)
        self._find_timer.timeout.connect(self._refresh_find)
        self._setup_ui()

    # ── 公开接口 ──

    def current_path(self) -> str:
        return self._path

    def current_kind(self) -> str:
        return self._kind

    def release_image(self) -> None:
        """文件被替换或预览关闭时释放解码像素。普通窗口隐藏仍保留当前画面。"""
        if self._image_view.has_image():
            self._image_view.set_pixmap(QPixmap())

    def focus_content(self) -> None:
        """把键盘焦点交给当前内容视图，让 ⌘F/⌘E/⌘S 立即可用（快捷预览不调用，保住树上的方向键导航）"""
        if self._kind == "readonly":
            self._md_view.setFocus()
        elif self._kind in _RICH_KINDS and self._content.currentIndex() == _PAGE_MD:
            if self._md_web_ok and self._md_web is not None:
                self._md_web.setFocus()
            else:
                self._md_view.setFocus()
        elif self._kind in _WEB_MEDIA_KINDS:
            if self._md_web_ok and self._md_web is not None:
                self._md_web.setFocus()
        elif self._kind in _PLAYER_KINDS:
            self._media_view.setFocus()
        elif self._kind in _TEXT_KINDS:
            self._code_view.setFocus()

    # ── 差异 / 跳行（工具卡编辑类工具投递）──

    def show_diff(self, diff_text: str, *, prefer_diff_view: bool = False) -> bool:
        """挂上差异并跳到首个变更行；返回是否有可显示的差异

        Args:
            diff_text: 工具结果里的 unified diff 文本
            prefer_diff_view: True = 直接进差异视图（带 +/- 底色与新旧行号），
                False = 留源码视图，只给变更行加底色并跳行
        """
        if self._kind not in _TEXT_KINDS or not diff_text:
            return False
        model = diff_for_path(diff_text, self._path)
        if not model:
            return False
        self._code_view.set_diff(model)
        if prefer_diff_view:
            self._code_view.show_diff()
        self._sync_diff_button()
        self._code_view.jump_to_line(model.first_changed_line())
        return True

    def jump_to_line(self, line: int) -> bool:
        """跳到指定行（1 起）；当前不是文本视图时返回 False"""
        if self._kind not in _TEXT_KINDS or line <= 0:
            return False
        if self._kind in _RICH_KINDS and self._md_mode == "render":
            self._md_mode = "source_hl"
            self._apply_md_mode()
        elif self._content.currentIndex() != _PAGE_TEXT:
            self._content.setCurrentIndex(_PAGE_TEXT)
        self._code_view.jump_to_line(line)
        return True

    def has_diff(self) -> bool:
        return self._code_view.has_diff()

    def _sync_diff_button(self) -> None:
        """差异按钮只在有差异且是文本视图时可见；开/关态用强调色区分"""
        btn = getattr(self, "_diff_btn", None)
        if btn is None:
            return
        available = self._code_view.has_diff() and self._kind in _TEXT_KINDS
        btn.setVisible(available)
        if not available:
            return
        on = self._code_view.diff_mode()
        btn.setIcon(icons.DIFF.icon(color=self._accent_color if on else self._secondary_color))
        btn.setToolTip("差异视图：开（点击回源码）" if on else "差异视图：关（点击看差异）")

    def _begin_load(self, path: str, kind: str) -> None:
        self.release_image()
        self.release_readonly()
        self._reset_edit_state()
        self.close_find(focus=False)
        self._media_view.stop()
        self._text_meta = {}
        self._path = path
        self._kind = kind
        self._md_mode = "render"
        self._md_text = ""
        self._md_skipped = ""
        self._md_source_loaded = False
        # 切到不需要 WebView 的文件：释放旧 WebView（关闭共享 Servo 视图，释放页面内存）
        if self._kind not in _RICH_KINDS and self._kind not in _WEB_MEDIA_KINDS:
            self._release_md_web()
            self._md_web_released = False
        # 新文件：旧差异一律作废（差异属于上一个文件），由调用方随后投递
        self._code_view.reset_source()
        self._sync_diff_button()
        self._set_hint("")
        self._set_zoom_visible(self._kind in _IMAGE_KINDS)
        self._set_text_controls_visible(self._kind in _TEXT_KINDS)
        self._reload_btn.setVisible(bool(path))
        self._open_with_btn.setVisible(bool(path))

    def load_readonly(self, request: dict) -> None:
        """文档、布局和高亮仅存在于本地渲染器。引用正文不解释为 HTML。"""
        self._begin_load("", "readonly")
        self._readonly_id = request["id"]
        title = request["title"]
        self._name_label.setText(title)
        self._name_label.setToolTip(f"<qt>{_html_escape(title)}</qt>")
        self._readonly_status.setText(request.get("status", ""))
        self._readonly_status.show()
        self._readonly_source = request.get("session_id", "")
        self._source_btn.setText("打开原会话")
        self._source_btn.setVisible(bool(self._readonly_source and caps_for("session.focus", surface="ui")))
        document = QTextDocument(self._md_view)
        document.setDefaultFont(self._md_view.font())
        document.setDocumentMargin(18)
        document.setUndoRedoEnabled(False)
        if self._readonly_source:
            document._highlighter = _SpeakerColors(document, self)
        self._replace_md_document(document)
        self.update_readonly(self._readonly_id, request["content"])
        document.contentsChanged.connect(self._refresh_find)
        self._md_stack.setCurrentWidget(self._md_view)
        self._content.setCurrentIndex(_PAGE_MD)

    def update_readonly(self, preview_id: str, content: str) -> bool:
        if self._kind != "readonly" or self._readonly_id != preview_id:
            return False
        document = self._md_view.document()
        document.setPlainText(content)
        cursor = QTextCursor(document)
        cursor.select(QTextCursor.Document)
        fmt = QTextBlockFormat()
        fmt.setLineHeight(145, QTextBlockFormat.ProportionalHeight)
        cursor.mergeBlockFormat(fmt)
        return True

    def release_readonly(self) -> None:
        if self._kind != "readonly":
            return
        self.close_find(focus=False)
        self._readonly_id = ""
        self._readonly_source = ""
        self._source_btn.hide()
        self._readonly_status.hide()
        self._name_label.setText("")
        self._replace_md_document(QTextDocument(self._md_view))
        self._kind = ""

    def _open_source(self) -> None:
        if self._readonly_source and (focus := caps_for("session.focus", surface="ui")):
            focus(session_id=self._readonly_source, reopen=True)

    def load(self, path: str) -> bool:
        """载入文件并进入对应视图；返回是否载入成功（失败时显示错误提示页）"""
        self._begin_load(path, detect_kind(path))
        name = os.path.basename(path) or path
        self._name_label.setText(name)
        self._name_label.setToolTip(path)
        # 诊断：右上角按钮消失问题取证（定位后移除）
        logger.info(
            f"[FilePreview] load {name!r} kind={self._kind} header_w={self._header.width()} "
            f"wrap={self._wrap_btn.isVisible()} hl={self._highlight_btn.isVisible()} "
            f"reload={self._reload_btn.isVisible()} open_with={self._open_with_btn.isVisible()}"
        )
        # 系统关联按扩展名查询。切换文件类型时先撤下旧应用的图标和提示。
        if os.path.splitext(path)[1].lower() != self._opener_ext:
            if self._opener_ext is not None:
                self._opener_ext = None
                self._set_opener_icon(None)
            if self._opener_job is None:
                self._opener_timer.start(0)

        if self._kind in _PLAYER_KINDS:
            self._media_view.load(path, self._kind)
            self._content.setCurrentIndex(_PAGE_PLAYER)
            return True
        if self._kind in _IMAGE_KINDS:
            try:
                if self._kind == "gif":
                    hint = self._image_view.set_gif(path)
                else:
                    pixmap, hint = read_image(path)
                    self._image_view.set_pixmap(pixmap)
            except Exception as e:  # noqa: BLE001 — 磁盘/解码异常统一转提示
                self._show_message(f"⚠️ {e}")
                return False
            self._content.setCurrentIndex(0)
            self._set_hint(hint)
            return True
        if self._kind in _WEB_MEDIA_KINDS:
            # 模型 / 导图：下一拍生成 HTML 交给 WebView（解析大模型不阻塞点击）
            self._content.setCurrentIndex(_PAGE_MD)
            self._wrap_btn.setVisible(False)
            current = self._md_view.document()
            if current is not None and not current.isEmpty():
                self._replace_md_document(QTextDocument(self._md_view))
            self._clear_md_web()
            self._refresh_control_icons()
            self._md_token += 1
            QTimer.singleShot(0, lambda t=self._md_token: self._render_media_async(t))
            return True
        if self._kind in _TEXT_KINDS:
            try:
                text, hint, meta = read_text_full(path)
            except Exception as e:  # noqa: BLE001
                self._show_message(f"⚠️ {e}")
                return False
            self._base_hint = hint
            self._text_meta = meta
            self._sync_edit_available()
            if self._kind in _RICH_KINDS:
                # 渲染放下一拍：布局 18k 字符的文档要 ~120ms，先让点击有响应。
                # 源码态内容懒加载（切到源码才跑语法分析）。
                self._md_text = text
                self._content.setCurrentIndex(_PAGE_MD)
                self._wrap_btn.setVisible(False)
                current = self._md_view.document()
                if current is not None and not current.isEmpty():
                    self._replace_md_document(QTextDocument(self._md_view))
                # WebView 也清掉上一份文档，避免下一拍渲染前闪现旧文件内容
                self._clear_md_web()
                self._refresh_control_icons()
                self._md_token += 1
                QTimer.singleShot(0, lambda t=self._md_token: self._render_md_async(t))
                return True
            previous_wrap = self._code_view.wrap_enabled()
            language, skipped = self._code_view.set_source(path, text)
            if previous_wrap != self._code_view.wrap_enabled():
                self._refresh_control_icons()
            self._content.setCurrentIndex(_PAGE_TEXT)
            self._sync_highlight_button(language, skipped)
            self._set_hint(self._compose_hint(hint, skipped))
            return True
        self._show_message("该文件类型不支持预览，请用默认程序打开")
        return False

    @staticmethod
    def _compose_hint(base: str, skipped: str) -> str:
        """限流提示 + 高亮降级提示合为一条，避免两行小黄条挤占高度"""
        extra = {
            "too_large": "文件较大，已关闭语法高亮",
            "too_many_lines": "行数过多，已关闭语法高亮",
            "failed": "语法高亮失败，按纯文本显示",
        }.get(skipped, "")
        return "；".join(part for part in (base, extra) if part)

    def set_header_visible(self, visible: bool) -> None:
        """显示/隐藏顶栏（快捷预览面板只复用内容区，顶栏由树页承担）"""
        self._header.setVisible(bool(visible))

    def set_back_visible(self, visible: bool) -> None:
        """显示/隐藏返回按钮（全局面板把它当关闭入口）"""
        self._back_btn.setVisible(bool(visible))

    def set_back_tip(self, text: str) -> None:
        """返回按钮的提示文案（全局面板里它其实是「关闭预览」）"""
        self._back_btn.setToolTip(text or "返回文件树")

    def set_zoom_label_visible(self, enabled: bool) -> None:
        """百分比标签开关：全局面板开（宽裕），卡片内页关（窄栏优先留给文件名）"""
        self._zoom_label_enabled = bool(enabled)
        self._zoom_label.setVisible(self._zoom_label_enabled and self._kind in _IMAGE_KINDS)

    # ── 缩放（顶栏 / 键盘 / 全局面板共用） ──

    def zoom_to_fit(self) -> None:
        self._image_view.zoom_to_fit()

    def zoom_to_actual(self) -> None:
        self._image_view.zoom_to_actual()

    def zoom_percent(self) -> float:
        return self._image_view.zoom_percent()

    def _on_zoom_changed(self, percent: float) -> None:
        self._zoom_label.setText(f"{max(1, int(round(percent * 100)))}%")

    # ── 引用到输入框 ──

    def quote_payload(self) -> Tuple[str, int, int, str]:
        """当前可引用内容：(路径, 起始行, 结束行, 选中文本)

        行号从 1 起；图片与 markdown 渲染态给 0（渲染后的 block 不对应源码行）。
        无选中时只返回路径，调用侧把整个文件当引用目标。
        """
        path = self._path
        if not path or not self._kind:
            return "", 0, 0, ""
        if self._kind in _TEXT_KINDS:
            source_mode = self._content.currentIndex() == _PAGE_TEXT
            if not source_mode and self._md_web_ok and self._md_web is not None:
                return path, 0, 0, ""  # WebView 渲染态无法同步取选区
            view = self._code_view if source_mode else self._md_view
            cursor = view.textCursor()
            if not cursor.hasSelection():
                return path, 0, 0, ""
            text = cursor.selectedText().replace("\u2029", "\n")
            if not source_mode:
                return path, 0, 0, text
            doc = self._code_view.document()
            first = doc.findBlock(cursor.selectionStart()).blockNumber() + 1
            end_pos = max(cursor.selectionStart(), cursor.selectionEnd() - 1)
            last = doc.findBlock(end_pos).blockNumber() + 1
            return path, first, last, text
        return path, 0, 0, ""

    def reload_current(self) -> bool:
        """文件被外部修改后重读（卡片刷新按钮在预览态走这里）"""
        if self._kind == "readonly":
            return True  # 内存文档没有磁盘版本，刷新不能改变内容或退出预览
        if not self._path or not os.path.isfile(self._path):
            return False
        if not self.confirm_switch():
            return True  # 用户取消：保持现状，不算加载失败（避免调用方回树页）
        self.load(self._path)
        return True

    # ── 编辑 / 保存 ──

    def is_editing(self) -> bool:
        return self._edit_mode

    def has_unsaved_changes(self) -> bool:
        return bool(self._edit_mode and self._code_view.document().isModified())

    def set_edit_allowed(self, allowed: bool) -> None:
        """窄面板（快捷预览）不允许进入编辑"""
        self._edit_allowed = bool(allowed)
        self._sync_edit_available()
        if not self._edit_allowed and self._edit_mode:
            self._exit_edit(restore=True)

    def _sync_edit_available(self) -> None:
        btn = getattr(self, "_edit_btn", None)
        if btn is None:
            return
        text_like = self._kind in _TEXT_KINDS
        btn.setVisible(text_like and self._edit_allowed)
        blocked = self._text_meta.get("truncated") or self._text_meta.get("lossy")
        btn.setEnabled(bool(text_like and self._edit_allowed and not blocked))
        if self._text_meta.get("lossy"):
            btn.setToolTip("文件编码无法无损识别，仅可预览")
        elif self._text_meta.get("truncated"):
            btn.setToolTip("文件过大（仅显示前部分），不可编辑")
        else:
            btn.setToolTip(f"编辑（{_EDIT_KEY_HINT}）")
        if self._edit_mode:
            btn.setChecked(True)

    def _reset_edit_state(self) -> None:
        """load 新文件 / 重载前回到只读态"""
        self._edit_mode = False
        self._code_view.set_editable(False)
        doc = self._code_view.document()
        if doc is not None:
            doc.setModified(False)
        btn = getattr(self, "_edit_btn", None)
        if btn is not None:
            btn.setChecked(False)
            self._save_btn.setVisible(False)
            self._highlight_btn.setEnabled(True)
            self._diff_btn.setEnabled(True)

    def _on_toggle_edit(self, *_args) -> None:
        if self._edit_mode:
            self._request_exit_edit()
        elif not self._enter_edit():
            self._edit_btn.setChecked(False)

    def _enter_edit(self) -> bool:
        if self._kind not in _TEXT_KINDS or not self._edit_allowed or self._text_meta.get("lossy"):
            return False
        if self._text_meta.get("truncated"):
            self._set_hint("文件过大（仅显示前部分），不可编辑")
            return False
        if self._content.currentIndex() == 2:
            return False
        if self._kind in _RICH_KINDS and self._md_mode == "render":
            self._md_mode = "source_hl"
            self._apply_md_mode()
        if self._code_view.has_diff():
            self._code_view.show_source()
            self._code_view.set_diff(None)
            self._sync_diff_button()
        self._edit_mode = True
        self._code_view.set_editable(True)
        self._code_view.document().setModified(False)
        self._edit_btn.setChecked(True)
        self._save_btn.setVisible(True)
        self._save_btn.setEnabled(False)
        self._highlight_btn.setEnabled(False)
        self._diff_btn.setEnabled(False)
        self._set_hint(f"编辑中 · {_SAVE_KEY_HINT} 保存")
        self._refresh_control_icons()
        return True

    def _exit_edit(self, restore: bool = False) -> None:
        """退出编辑态；restore=True 从磁盘重读（放弃修改）"""
        self._edit_mode = False
        self._code_view.set_editable(False)
        self._code_view.document().setModified(False)
        self._edit_btn.setChecked(False)
        self._edit_btn.setEnabled(True)
        self._save_btn.setVisible(False)
        self._highlight_btn.setEnabled(True)
        self._diff_btn.setEnabled(True)
        self._sync_edit_available()
        if restore:
            if self._path:
                self.load(self._path)
        else:
            self._code_view.refresh_highlight()
        self._refresh_control_icons()

    def _request_exit_edit(self) -> None:
        if not self.has_unsaved_changes():
            self._exit_edit(restore=True)
            return
        action = self._ask_unsaved()
        if action == QMessageBox.Cancel:
            self._edit_btn.setChecked(True)
            return
        if action == QMessageBox.Yes:
            if self.save_current():
                self._exit_edit(restore=False)
            else:
                self._edit_btn.setChecked(True)
            return
        self._exit_edit(restore=True)

    def confirm_switch(self) -> bool:
        """切换文件 / 关闭 / 重载前的未保存确认；返回 False 表示用户取消"""
        if not self.has_unsaved_changes():
            return True
        action = self._ask_unsaved()
        if action == QMessageBox.Cancel:
            return False
        if action == QMessageBox.Yes:
            if not self.save_current():
                return False
            self._exit_edit(restore=False)
            return True
        self._exit_edit(restore=True)
        return True

    def _ask_unsaved(self) -> int:
        text = (
            f"{os.path.basename(self._path)} 有未保存的修改。\n\n"
            "是：保存　否：不保存　取消：继续编辑"
        )
        callback = self.prompt_unsaved
        if callable(callback):
            try:
                return int(callback(text))
            except Exception as e:
                logger.warning(f"[FilePreview] 未保存确认回调异常，退回原生对话框: {e}")
        return QMessageBox.question(
            self,
            "未保存的修改",
            text,
            QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel,
            QMessageBox.Yes,
        )

    def _ask_overwrite(self) -> bool:
        text = f"{os.path.basename(self._path)} 已在磁盘上被修改。\n\n是否覆盖磁盘上的内容？"
        callback = self.prompt_overwrite
        if callable(callback):
            try:
                return bool(callback(text))
            except Exception as e:
                logger.warning(f"[FilePreview] 覆盖确认回调异常，退回原生对话框: {e}")
        return (
            QMessageBox.question(
                self, "文件已被修改", text, QMessageBox.Yes | QMessageBox.No, QMessageBox.No
            )
            == QMessageBox.Yes
        )

    def save_current(self) -> bool:
        """把编辑内容按原编码/原行尾写回磁盘；成功返回 True"""
        if not self._edit_mode or not self._path or self._kind not in _TEXT_KINDS:
            return False
        if self._text_meta.get("truncated"):
            self._set_hint("文件过大（仅显示前部分），不可编辑")
            return False
        path, meta = self._path, self._text_meta
        if meta.get("lossy"):
            return False
        try:
            version = _disk_version(path)
        except OSError as e:
            self._set_hint(f"保存失败：{e}")
            return False
        if version != meta.get("version"):
            if not self._ask_overwrite():
                return False
            # 对话框的嵌套事件循环可能已切换页面或重新载入同一路径。
            if self._text_meta is not meta or self._path != path or not self._edit_mode:
                return False
        plain = self._code_view.document().toRawText().replace("\u2029", "\n")
        text = _restore_line_endings(self._code_view._source_text, plain, meta.get("eol", "\n"))
        encoding = meta.get("encoding", "utf-8")
        try:
            payload = text.encode(encoding)
        except (UnicodeEncodeError, LookupError) as e:
            self._set_hint(f"保存失败：无法按原编码 {encoding} 写回（{e}）")
            return False
        try:
            _commit_text(path, payload, version)
        except OSError as e:
            self._set_hint(f"保存失败：{e}")
            return False
        try:
            st = os.stat(self._path)
            self._text_meta["version"] = _file_version(st, payload[:TEXT_MAX_BYTES + 1])
            self._text_meta["mtime_ns"] = st.st_mtime_ns
            self._text_meta["size"] = st.st_size
        except OSError:
            pass
        self._code_view._source_text = text
        self._code_view.document().setModified(False)
        if self._kind in _RICH_KINDS:
            self._md_text = text
            self._md_source_loaded = True
        self._save_btn.setEnabled(False)
        self._set_hint("已保存")
        self._refresh_control_icons()
        return True

    def _on_document_changed(self) -> None:
        """编辑态内容变化：更新保存按钮状态并防抖重算查找匹配"""
        if not self._edit_mode:
            return
        changed = bool(self._code_view.document().isModified() and self._path)
        if self._save_btn.isEnabled() != changed:
            self._save_btn.setEnabled(changed)
            self._refresh_control_icons()  # 保存按钮由灰变亮
        if not self._find_bar.isHidden():
            self._find_timer.start()

    # ── 文件内查找 ──

    def _on_find_shortcut(self) -> None:
        """⌘F：查找栏未开则打开；已开则关闭（toggle）"""
        if self._find_bar.isHidden():
            self.open_find()
        else:
            self.close_find()

    def _find_view(self):
        return self._md_view if self._kind == "readonly" else self._code_view

    def open_find(self) -> None:
        if self._kind != "readonly" and self._kind not in _TEXT_KINDS:
            return
        if self._content.currentIndex() == 2:
            return  # 错误提示页
        if self._kind in _RICH_KINDS and self._md_mode == "render":
            self._md_mode = "source_hl"
            self._apply_md_mode()
        if self._kind != "readonly" and self._content.currentIndex() != _PAGE_TEXT:
            self._content.setCurrentIndex(_PAGE_TEXT)
        self._find_bar.open_bar()
        self._refresh_find()

    def close_find(self, focus: bool = True) -> None:
        self._find_timer.stop()
        self._find_bar.hide()
        self._find_ranges = []
        self._find_index = -1
        self._find_view().setExtraSelections([])
        if focus:
            self._find_view().setFocus()

    def keyPressEvent(self, event):  # noqa: N802 (Qt 命名)
        """查找栏打开时，焦点在内容区按 Esc 也能关闭（否则事件继续冒泡）"""
        if event.key() == Qt.Key_Escape and not self._find_bar.isHidden():
            self.close_find()
            event.accept()
            return
        super().keyPressEvent(event)

    def _on_find_query_changed(self, _text: str) -> None:
        self._find_index = -1
        self._refresh_find()

    def _find_tint(self, current: bool) -> QColor:
        tint = QColor(self._accent_color)
        # 原生选区还会叠一层底色。浅色强调色在深色主题里降低透明度，保留字色对比。
        active_alpha = 65 if self._is_dark and tint.lightness() > 185 else 110
        tint.setAlpha(active_alpha if current else 45)
        return tint

    def _scroll_find(self, *_args) -> None:
        if len(self._find_ranges) > 128 and not self._find_timer.isActive():
            self._show_find_highlights()

    def _find_cursor(self, index: int) -> QTextCursor:
        start, end = self._find_ranges[index]
        cursor = QTextCursor(self._find_view().document())
        cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.KeepAnchor)
        return cursor

    def _find_visible_span(self) -> tuple[int, int]:
        """按屏幕上的位置取范围。单行日志可能比视口宽几百倍，换行后也仍只有一个块。"""
        view = self._code_view
        viewport = view.viewport().rect()
        first = view.firstVisibleBlock()
        # 复用长行的字形排版，重排与编辑仍由 Qt 负责失效。普通行不占用缓存。
        if first.length() >= _AUTO_WRAP_CHARS:
            first.layout().setCacheEnabled(True)
        last = view.cursorForPosition(viewport.bottomRight()).block()
        left, right = first.position(), last.position() + last.length()
        if view.wrap_enabled() or first == last:
            # 未换行时视口底部可能全是空白，用首行中部的纵坐标，避免 Qt 返回文档末尾。
            y = min(view.fontMetrics().height() // 2, viewport.bottom())
            bottom = viewport.bottom() if view.wrap_enabled() else y
            left = view.cursorForPosition(QPoint(0, y)).position()
            right = view.cursorForPosition(QPoint(viewport.right(), bottom)).position()
            left, right = sorted((left, right))
        hits = self._find_ranges
        # 左边界可能落在某个命中内部。
        return max(0, bisect_left(hits, (left,)) - 1), bisect_left(hits, (right + 1,))

    def _visible_columns(self):
        # 多行横向滚动时，各行可见的命中并不连续。用每行实际布局定位左右边界。
        view = self._code_view
        hits = self._find_ranges
        viewport = view.viewport().rect()
        offset = view.contentOffset()
        block = view.firstVisibleBlock()
        while block.isValid() and block.position() < hits[-1][1]:
            rect = view.blockBoundingGeometry(block).translated(offset)
            if rect.top() > viewport.bottom():
                break
            y = int(rect.center().y())
            left = view.cursorForPosition(QPoint(0, y)).position()
            right = view.cursorForPosition(QPoint(viewport.right(), y)).position()
            left, right = sorted((left, right))
            lo = max(bisect_left(hits, (block.position(),)), bisect_left(hits, (left,)) - 1)
            yield from range(lo, bisect_left(hits, (right + 1,)))
            block = block.next()

    def _show_find_highlights(self, *, force: bool = False) -> None:
        hits = self._find_ranges
        view = self._find_view()
        # 编辑后到防抖重算前，旧坐标可能已经在文档之外。
        if self._find_timer.isActive() or (hits and hits[-1][1] >= view.document().characterCount()):
            return
        indices = range(len(hits))
        if view is self._code_view and len(hits) > 128:
            lo, hi = self._find_visible_span()
            if not view.wrap_enabled() and hi - lo > 128:
                self._find_window = (0, 0)
                indices = self._visible_columns()
            else:
                if not force and self._find_window[0] <= lo and hi <= self._find_window[1]:
                    return
                self._find_window = max(0, lo - 8), min(len(hits), hi + 8)
                indices = range(*self._find_window)
        current, normal = self._find_tint(True), self._find_tint(False)
        selections = []
        for i in indices:
            selection = QTextEdit.ExtraSelection()
            selection.cursor = self._find_cursor(i)
            selection.format.setBackground(current if i == self._find_index else normal)
            selections.append(selection)
        view.setExtraSelections(selections)

    def _refresh_find(self) -> None:
        if self._find_bar.isHidden():
            return
        self._find_timer.stop()
        query = self._find_bar.query()
        doc = self._find_view().document()
        self._find_truncated = False
        ranges = []
        if query and doc is not None:
            # 与 QTextDocument.find 一样按字面量忽略大小写，NBSP 当普通空格。
            # Qt 正则直接返回 UTF-16 偏移，避免逐命中重复扫描长行、提前排版屏外游标。
            literal = QRegularExpression(QRegularExpression.escape(query), QRegularExpression.CaseInsensitiveOption)
            matches = literal.globalMatch(doc.toRawText().replace("\u00a0", " "))
            while matches.hasNext() and len(ranges) < _FIND_MAX_HITS:
                match = matches.next()
                ranges.append((match.capturedStart(), match.capturedEnd()))
            self._find_truncated = matches.hasNext()
        self._find_ranges = ranges
        if not ranges:
            self._find_index = -1
        elif self._find_index < 0 or self._find_index >= len(ranges):
            self._find_index = 0
        self._select_find_match()

    def _step_find(self, step: int) -> None:
        if self._find_timer.isActive():
            self._refresh_find()
        if not self._find_ranges:
            return
        self._find_index = (self._find_index + step) % len(self._find_ranges)
        self._select_find_match()

    def _select_find_match(self) -> None:
        total = len(self._find_ranges)
        self._find_bar.set_count(self._find_index, total, self._find_truncated)
        if not total:
            self._find_view().setExtraSelections([])
            return
        self._find_view().setTextCursor(self._find_cursor(self._find_index))
        self._find_view().ensureCursorVisible()
        self._show_find_highlights(force=True)

    # ── 打开方式（默认程序图标 + 下拉） ──

    def open_with_anchor(self) -> QPoint:
        """分裂按钮右下角的全局坐标（菜单以此右对齐，不会向右溢出窗口）"""
        btn = self._open_with_btn
        return btn.mapToGlobal(QPoint(btn.width(), btn.height()))

    def _query_current_opener(self) -> None:
        self._refresh_opener_icon(self._path)

    def _refresh_opener_icon(self, path: str) -> None:
        """应用目录、plist 和注册表查询走受管后台任务，图标仍在 Qt 主线程创建。"""
        if not path or path != self._path or self._opener_job is not None:
            return
        from .openwith import preview_opener

        ext = os.path.splitext(path)[1].lower()
        if ext == self._opener_ext:
            return
        try:
            if self._opener_tasks is None:
                pool = pool_for("file-tree", surface="ui", host=self.window())
                if pool is None:
                    return
                self._opener_tasks = pool.branch("task.background", owner=self)
            self._opener_job = self._opener_tasks["task.background"](
                lambda _: preview_opener(path),
                name="file-tree-default-opener",
                on_done=lambda result: self._accept_opener(ext, *result),
                on_error=lambda _: self._accept_opener(ext, None),
            )
        except (KeyError, PermissionError, RuntimeError) as exc:
            logger.debug(f"[FilePreview] 未取得默认应用，保留通用图标: {exc}")

    def _accept_opener(self, ext: str, opener, image=None) -> None:
        self._opener_job = None
        # 首次扫描可能较慢，期间连切多个文件只补查最终类型，不并发重复扫描。
        if ext != os.path.splitext(self._path)[1].lower():
            self._opener_timer.start(0)
            return
        self._opener_ext = ext
        self._set_opener_icon(opener, image)

    def _set_opener_icon(self, opener, image=None) -> None:
        from .openwith import icon_for_exe

        icon = icon_for_exe(opener.exe, image=image) if opener is not None else QIcon()
        self._has_opener_icon = not icon.isNull()
        if not self._has_opener_icon:
            icon = icons.APPLICATION.icon(color=self._secondary_color)
        self._open_with_btn.set_icon(icon)
        self._open_with_btn.set_tooltip(f"用 {opener.label} 打开" if opener else "用默认程序打开")

    def set_colors(
        self,
        colors: dict,
        font_family: str = "",
        font_size: int = 0,
        scrollbar_qss: str = "",
    ) -> None:
        """应用卡片主题色（字体 / 边框 / 行号 / 选区 / 提示条）"""
        colors = colors or {}
        family = font_family or colors.get("font_family") or self.font().family()
        self._font_family = family
        self._font_size = int(font_size or colors.get("font_size", 14))
        text_color = colors.get("text", QColor(220, 220, 220))
        secondary = colors.get("text_secondary", QColor(150, 150, 150))
        accent = colors.get("accent", QColor(80, 150, 220))
        border = colors.get("border", QColor(255, 255, 255, 30))
        is_dark = colors.get("is_dark", True)
        self._text_color = text_color
        self._secondary_color = secondary
        accent_changed = self._accent_color != accent or self._is_dark != bool(is_dark)
        self._accent_color = accent
        self._border_color = border
        self._is_dark = bool(is_dark)

        selection = QColor(accent)
        selection.setAlpha(70)
        gutter_bg = QColor(255, 255, 255, 14) if is_dark else QColor(0, 0, 0, 10)

        # ★ QSS/QColor 的 8 位 hex 是 #AARRGGBB（实测 #ffffff1e → rgb(255,255,30)），
        # 直接 name()+alpha 拼接会把 alpha 写进蓝通道 → 分隔线变黄/洋红亮线。
        # 主题 border 本身不透明，压到 ~35% 才与卡片顶栏观感一致。
        border_css = f"rgba({border.red()},{border.green()},{border.blue()},90)"
        self._header.setStyleSheet(
            f"#file-preview-header {{ background: transparent;"
            f"  border-bottom: 1px solid {border_css}; }}"
        )
        # 分裂按钮整块 hover 底色：深色下用白 10%，亮色下用黑 7%
        self._open_with_btn.set_hover_color(
            QColor(255, 255, 255, 26) if is_dark else QColor(0, 0, 0, 18)
        )
        self._name_label.setStyleSheet(
            f"color: {text_color.name()}; background: transparent;"
            f"  font-family: '{family}'; font-size: {self._font_size}px;"
        )
        self._readonly_status.setStyleSheet(
            f"color: {secondary.name()}; background: transparent; padding-right: 6px;"
            f"font-family: '{family}'; font-size: {max(11, self._font_size - 2)}px;"
        )
        self._source_btn.setStyleSheet(
            f"QToolButton {{ color: {accent.name()}; background: transparent; border: none;"
            f" padding: 4px 6px; border-radius: 4px; font-family: '{family}';"
            f" font-size: {max(12, self._font_size - 1)}px; }}"
            f"QToolButton:hover, QToolButton:focus {{ background: {gutter_bg.name(QColor.HexArgb)}; }}"
        )
        self._zoom_label.setStyleSheet(
            f"color: {secondary.name()}; background: transparent;"
            f"  font-family: '{family}'; font-size: {max(11, self._font_size - 3)}px;"
        )
        self._hint.setStyleSheet(
            f"color: {'#ffc861' if is_dark else '#8a6d3b'};"
            f"  background: {'rgba(255,193,7,0.12)' if is_dark else 'rgba(255,193,7,0.18)'};"
            f"  border-radius: 4px; padding: 4px 8px;"
            f"  font-family: '{family}'; font-size: {max(11, self._font_size - 3)}px;"
        )
        self._msg_label.setStyleSheet(
            f"color: {secondary.name()}; background: transparent;"
            f"  font-family: '{family}'; font-size: {self._font_size}px;"
        )
        self._code_view.apply_theme(
            text_color=text_color,
            gutter_text=secondary,
            gutter_bg=gutter_bg,
            selection=selection,
            font_pixel_size=max(11, self._font_size - 1),
            extra_qss=scrollbar_qss,
            is_dark=is_dark,
        )
        self._find_bar.apply_theme(text_color, secondary, border, family, self._font_size)
        if accent_changed and self._find_ranges:
            self._show_find_highlights(force=True)
        # markdown 渲染视图：字体/颜色跟主题；文档内联字体是 setMarkdown 时固化的，
        # 主题切换需要重渲染才算真正生效
        self._md_view.setStyleSheet(
            f"QTextBrowser {{ background: transparent; border: none;"
            f"  color: {text_color.name()};"
            f"  font-family: '{family}'; font-size: {self._font_size}px; }}"
            f"{scrollbar_qss}"
        )
        md_palette = self._md_view.palette()
        md_palette.setColor(QPalette.Text, text_color)
        md_palette.setColor(QPalette.WindowText, text_color)
        self._md_view.setPalette(md_palette)
        md_font = QFont(family, self._font_size)
        self._md_view.setFont(md_font)
        self._md_view.document().setDefaultFont(self._md_view.font() if self._kind == "readonly" else md_font)
        # 只有主题/字体真的变了才重渲染：打开新预览时 set_colors 也会走这里，
        # 不加这道判据会把上一个文件白渲染一遍（实测 240ms）
        if self._kind in _RICH_KINDS and self._md_text and self._md_render_key != self._theme_key():
            self._render_rich(self._kind, self._path, self._md_text)
        elif self._kind in _WEB_MEDIA_KINDS and self._path and self._md_render_key != self._theme_key():
            self._render_media(self._path)
        self._media_view.apply_theme(colors)
        self._refresh_control_icons()

    def _refresh_control_icons(self) -> None:
        """顶栏按钮图标按主题着色；开关类按钮用强调色表示「已开启」"""
        accent = self._accent_color
        inactive = self._secondary_color
        self._back_btn.setIcon(icons.LEFT_ARROW.icon(color=inactive))
        try:
            wrapping = self._code_view.wrap_enabled()
            self._wrap_btn.setIcon(icons.WRAP_TEXT.icon(color=accent if wrapping else inactive))
            self._wrap_btn.setToolTip(f"自动换行：{'开' if wrapping else '关'}（点击切换）")
        except Exception:
            pass
        try:
            if self._kind in _RICH_KINDS:
                mode = self._md_mode
                icon = icons.VIEW if mode == "render" else icons.CODE
                self._highlight_btn.setIcon(icon.icon(color=inactive if mode == "source_plain" else accent))
                label = {"html": "HTML", "svg": "SVG", "csv": "CSV", "json": "JSON"}.get(self._kind, "Markdown")
                self._highlight_btn.setToolTip(
                    {
                        "render": f"{label} 渲染（点击看源码）",
                        "source_hl": "源码 · 高亮开（点击切纯文本）",
                        "source_plain": "源码 · 纯文本（点击回渲染）",
                    }[mode]
                )
                self._highlight_btn.setEnabled(True)
            else:
                self._highlight_btn.setIcon(
                    icons.CODE.icon(color=accent if self._code_view.highlight_enabled() else inactive)
                )
            self._edit_btn.setIcon(icons.EDIT.icon(color=accent if self._edit_mode else inactive))
            self._save_btn.setIcon(
                icons.SAVE.icon(color=accent if self._save_btn.isEnabled() else inactive)
            )
            if self._edit_mode:
                self._highlight_btn.setEnabled(False)
                self._diff_btn.setEnabled(False)
            self._reload_btn.setIcon(icons.SYNC.icon(color=inactive))
            self._open_with_btn.set_icon_color(inactive)
            if not self._has_opener_icon:
                # 已取到默认程序图标时不能被主题刷新回通用图标
                self._open_with_btn.set_icon(icons.APPLICATION.icon(color=inactive))
        except Exception:
            pass

    # ── UI ──

    def _setup_ui(self) -> None:
        self.setObjectName("file-preview-page")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._header = QFrame(self)
        self._header.setObjectName("file-preview-header")
        self._header.setFixedHeight(38)
        head = QHBoxLayout(self._header)
        head.setContentsMargins(6, 0, 6, 0)
        head.setSpacing(2)

        self._back_btn = TransparentToolButton(icons.LEFT_ARROW, self._header)
        self._back_btn.setFixedSize(28, 28)
        self._back_btn.setToolTip("返回文件树")
        self._back_btn.clicked.connect(self.back_requested.emit)

        self._name_label = _ElidedLabel("", self._header)
        self._name_label.setMinimumWidth(36)
        self._name_label.setTextFormat(Qt.PlainText)
        self._readonly_status = QLabel(self._header)
        self._readonly_status.setTextFormat(Qt.PlainText)
        self._readonly_status.hide()
        self._source_btn = QToolButton(self._header)
        self._source_btn.setCursor(Qt.PointingHandCursor)
        self._source_btn.setFocusPolicy(Qt.StrongFocus)
        self._source_btn.clicked.connect(self._open_source)
        self._source_btn.hide()

        self._zoom_out_btn = TransparentToolButton(icons.ZOOM_OUT, self._header)
        self._zoom_out_btn.setFixedSize(26, 26)
        self._zoom_out_btn.setToolTip("缩小（滚轮）")
        self._zoom_out_btn.clicked.connect(lambda: self._image_view.zoom_out())

        self._zoom_in_btn = TransparentToolButton(icons.ZOOM_IN, self._header)
        self._zoom_in_btn.setFixedSize(26, 26)
        self._zoom_in_btn.setToolTip("放大（滚轮）")
        self._zoom_in_btn.clicked.connect(lambda: self._image_view.zoom_in())

        self._fit_btn = TransparentToolButton(icons.FIT_PAGE, self._header)
        self._fit_btn.setFixedSize(26, 26)
        self._fit_btn.setToolTip("适应窗口（双击图片 / 0）")
        self._fit_btn.clicked.connect(lambda: self._image_view.zoom_to_fit())

        # 当前显示比例（1:1 = 原图像素）：图片态可见，缩放时实时刷新
        self._zoom_label = QLabel("100%", self._header)
        self._zoom_label.setAlignment(Qt.AlignCenter)
        self._zoom_label.setMinimumWidth(44)
        self._zoom_label.setToolTip("当前显示比例：滚轮缩放，双击在适应/1:1 间切换")

        # ── 文本视图控件（图片态隐藏）──
        self._wrap_btn = TransparentToolButton(self._header)
        self._wrap_btn.setFixedSize(26, 26)
        self._wrap_btn.setIcon(icons.WRAP_TEXT.icon(color=QColor(150, 150, 150)))
        self._wrap_btn.setToolTip("自动换行：关（点击切换）")
        self._wrap_btn.clicked.connect(self._on_toggle_wrap)

        self._highlight_btn = TransparentToolButton(icons.CODE, self._header)
        self._highlight_btn.setFixedSize(26, 26)
        self._highlight_btn.setToolTip("语法高亮：开（点击切换）")
        self._highlight_btn.clicked.connect(self._on_code_button)

        # 差异视图开关：仅在当前文件有差异（编辑类工具投递）时出现
        self._diff_btn = TransparentToolButton(self._header)
        self._diff_btn.setFixedSize(26, 26)
        self._diff_btn.setIcon(icons.DIFF.icon(color=QColor(150, 150, 150)))
        self._diff_btn.setToolTip("差异视图：关（点击看差异）")
        self._diff_btn.clicked.connect(self._on_toggle_diff)
        self._diff_btn.setVisible(False)

        # 编辑 / 保存（仅文本类可见；保存按钮只在编辑态显示）
        self._edit_btn = TransparentToolButton(icons.EDIT, self._header)
        self._edit_btn.setFixedSize(26, 26)
        self._edit_btn.setCheckable(True)
        self._edit_btn.setToolTip(f"编辑（{_EDIT_KEY_HINT}）")
        self._edit_btn.clicked.connect(self._on_toggle_edit)

        self._save_btn = TransparentToolButton(icons.SAVE, self._header)
        self._save_btn.setFixedSize(26, 26)
        self._save_btn.setToolTip(f"保存（{_SAVE_KEY_HINT}）")
        self._save_btn.clicked.connect(self.save_current)
        self._save_btn.setVisible(False)

        # ── 两种视图共用 ──
        self._reload_btn = TransparentToolButton(icons.SYNC, self._header)
        self._reload_btn.setFixedSize(26, 26)
        self._reload_btn.setToolTip("重新加载（文件被外部修改后重读）")
        self._reload_btn.clicked.connect(self.reload_current)

        self._open_with_btn = _SplitButton(self._header)
        self._open_with_btn.set_tooltip("用默认程序打开")
        self._open_with_btn.default_clicked.connect(self._emit_open_default)
        self._open_with_btn.menu_clicked.connect(self._emit_open_with)

        head.addWidget(self._back_btn)
        head.addWidget(self._name_label, 1)
        head.addWidget(self._readonly_status)
        head.addWidget(self._source_btn)
        head.addWidget(self._zoom_label)
        head.addWidget(self._wrap_btn)
        head.addWidget(self._highlight_btn)
        head.addWidget(self._diff_btn)
        head.addWidget(self._edit_btn)
        head.addWidget(self._save_btn)
        head.addWidget(self._zoom_out_btn)
        head.addWidget(self._zoom_in_btn)
        head.addWidget(self._fit_btn)
        head.addWidget(self._reload_btn)
        head.addWidget(self._open_with_btn)

        self._find_bar = _FindBar(self)
        self._find_bar.query_changed.connect(self._on_find_query_changed)
        self._find_bar.step_requested.connect(self._step_find)
        self._find_bar.closed.connect(self.close_find)

        self._hint = QLabel("", self)
        self._hint.setWordWrap(True)
        self._hint.setContentsMargins(10, 4, 10, 4)
        self._hint.setVisible(False)

        self._image_view = _ImageView(self)
        self._image_view.zoom_changed.connect(self._on_zoom_changed)
        self._image_view.context_menu_requested.connect(self.context_menu_requested.emit)
        self._code_view = _CodeView(self)
        self._code_view.context_menu_requested.connect(self.context_menu_requested.emit)
        self._code_view.highlight_ready.connect(self._on_highlight_ready)
        self._code_view.document().contentsChanged.connect(self._on_document_changed)
        self._code_view.verticalScrollBar().valueChanged.connect(self._scroll_find)
        self._code_view.verticalScrollBar().rangeChanged.connect(self._scroll_find)
        self._code_view.horizontalScrollBar().valueChanged.connect(self._scroll_find)
        self._code_view.horizontalScrollBar().rangeChanged.connect(self._scroll_find)

        # 快捷键：⌘/Ctrl+F 查找、⌘/Ctrl+S 保存、⌘/Ctrl+E 编辑切换
        self._find_sc = QShortcut(QKeySequence.Find, self)
        self._find_sc.setContext(Qt.WidgetWithChildrenShortcut)
        self._find_sc.activated.connect(self._on_find_shortcut)
        self._save_sc = QShortcut(QKeySequence.Save, self)
        self._save_sc.setContext(Qt.WidgetWithChildrenShortcut)
        self._save_sc.activated.connect(self.save_current)
        self._edit_sc = QShortcut(QKeySequence(_EDIT_KEY), self)
        self._edit_sc.setContext(Qt.WidgetWithChildrenShortcut)
        self._edit_sc.activated.connect(self._on_toggle_edit)

        # markdown 渲染视图：QTextBrowser（回退路径，只读、无边框、背景交给主题）
        self._md_view = QTextBrowser(self)
        self._md_view.setObjectName("file-preview-md")
        self._md_view.setFrameShape(QFrame.NoFrame)
        self._md_view.setOpenExternalLinks(True)
        self._md_view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._md_view.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        # 渲染态容器：0=QTextBrowser（回退），1=插件 WebView（懒创建）
        self._md_stack = QStackedWidget(self)
        self._md_stack.addWidget(self._md_view)

        self._msg_label = QLabel("", self)
        self._msg_label.setAlignment(Qt.AlignCenter)
        self._msg_label.setWordWrap(True)
        self._msg_page = QWidget(self)
        msg_layout = QVBoxLayout(self._msg_page)
        msg_layout.setContentsMargins(16, 16, 16, 16)
        msg_layout.addWidget(self._msg_label)

        self._content = QStackedWidget(self)
        self._content.addWidget(self._image_view)  # 0: 图片
        self._content.addWidget(self._code_view)  # 1: 文本
        self._content.addWidget(self._msg_page)  # 2: 提示
        self._content.addWidget(self._md_stack)  # 3: markdown 渲染
        self._media_view = _MediaPlayerView(self)
        self._content.addWidget(self._media_view)  # 4: 视频/音频播放器

        layout.addWidget(self._header)
        layout.addWidget(self._find_bar)
        layout.addWidget(self._hint)
        layout.addWidget(self._content, 1)

        self._set_zoom_visible(False)
        self._set_text_controls_visible(False)
        self._refresh_control_icons()

    def _set_zoom_visible(self, visible: bool) -> None:
        for btn in (self._zoom_out_btn, self._zoom_in_btn, self._fit_btn):
            btn.setVisible(visible)
        self._zoom_label.setVisible(bool(visible) and self._zoom_label_enabled)

    def _set_text_controls_visible(self, visible: bool) -> None:
        self._wrap_btn.setVisible(visible)
        self._highlight_btn.setVisible(visible)
        self._edit_btn.setVisible(visible and self._edit_allowed)

    def _emit_open_with(self) -> None:
        if self._path:
            self.open_with_requested.emit(self._path)

    def _emit_open_default(self) -> None:
        if self._path:
            self.open_default_requested.emit(self._path)

    # ── 文本操作（右键菜单复用） ──

    def has_selection(self) -> bool:
        return self._code_view.textCursor().hasSelection()

    def copy_selection(self) -> None:
        self._code_view.copy()

    def select_all_text(self) -> None:
        self._code_view.selectAll()

    def toggle_wrap(self) -> None:
        self._on_toggle_wrap()

    def toggle_highlight(self) -> None:
        self._on_code_button()

    def wrap_enabled(self) -> bool:
        return self._code_view.wrap_enabled()

    def highlight_enabled(self) -> bool:
        return self._code_view.highlight_enabled()

    # ── 视图开关 ──

    def _on_toggle_wrap(self) -> None:
        self._code_view.set_wrap(not self._code_view.wrap_enabled())
        self._scroll_find()
        self._refresh_control_icons()

    def _on_toggle_highlight(self) -> None:
        enabled = not self._code_view.highlight_enabled()
        language, skipped = self._code_view.set_highlight_enabled(enabled)
        self._sync_highlight_button(language, skipped)
        self._refresh_control_icons()

    def _on_toggle_diff(self) -> None:
        """差异视图开关：差异 ⇄ 源码（切回源码时停在首个变更行）"""
        if not self._code_view.has_diff():
            return
        if self._code_view.diff_mode():
            self._code_view.show_source()
            model = self._code_view._diff_model
            if model is not None:
                self._code_view.jump_to_line(model.first_changed_line())
        else:
            self._code_view.show_diff()
        self._sync_diff_button()
        self._refresh_find()
        self._refresh_control_icons()

    # ── markdown 三态 ──

    def _on_code_button(self) -> None:
        """顶栏 CODE 按钮：markdown 循环三态，其余文件仍是高亮开关"""
        if self._kind in _RICH_KINDS:
            self._md_mode = _MD_CYCLE[self._md_mode]
            self._apply_md_mode()
            return
        self._on_toggle_highlight()

    def _apply_md_mode(self) -> None:
        """按三态切换内容页：渲染 / 源码高亮 / 源码纯文本"""
        if self._kind not in _RICH_KINDS:
            return
        if self._md_mode == "render":
            self._content.setCurrentIndex(_PAGE_MD)
            self._wrap_btn.setVisible(False)
            self._set_hint(getattr(self, "_base_hint", ""))
        else:
            # 源码内容懒加载：渲染态不预先跑语法分析（打开 md 常是看文档）
            if not self._md_source_loaded:
                language, skipped = self._code_view.set_source(self._path, self._md_text)
                self._md_skipped = skipped
                self._md_source_loaded = True
            self._code_view.set_highlight_enabled(self._md_mode == "source_hl")
            self._content.setCurrentIndex(_PAGE_TEXT)
            self._wrap_btn.setVisible(True)
            self._wrap_btn.setToolTip(
                f"自动换行：{'开' if self._code_view.wrap_enabled() else '关'}（点击切换）"
            )
            self._set_hint(self._compose_hint(getattr(self, "_base_hint", ""), self._md_skipped))
        self._refresh_control_icons()

    def _render_md_async(self, token: int) -> None:
        """下一拍执行的实际渲染（token 防快速切文件时旧任务覆盖新内容）"""
        if token != self._md_token or self._kind not in _RICH_KINDS or not self._md_text:
            return
        self._render_rich(self._kind, self._path, self._md_text)
        self._apply_md_mode()

    def _clear_md_web(self) -> None:
        """清掉 WebView 上一份文档，避免下一拍渲染前闪现旧内容"""
        if self._md_web is not None and self._md_web_ok:
            self._md_web_ok = False
            try:
                self._md_web.setHtml("")
            except Exception:
                pass

    def _release_md_web(self) -> None:
        """销毁 WebView（关闭共享 Servo 视图并释放页面内存）；下次显示时重建"""
        web = self._md_web
        if web is None:
            return
        self._md_web = None
        self._md_web_ok = False
        self._md_web_released = True
        self._md_channel = None
        self._md_bridge = None
        try:
            self._md_stack.removeWidget(web)
            web.hide()
            web.deleteLater()
        except Exception:
            pass

    def hideEvent(self, event):  # noqa: N802 (Qt 命名)
        super().hideEvent(event)
        # 预览页隐藏（返回树页 / 切走页签 / 快捷预览关闭）：释放 Servo 页面内存与媒体解码器
        self._media_view.stop()
        self._release_md_web()

    def showEvent(self, event):  # noqa: N802 (Qt 命名)
        super().showEvent(event)
        if self._kind in _PLAYER_KINDS and self._path and self._media_view.is_stopped():
            self._media_view.load(self._path, self._kind)
        if not self._md_web_released or self._md_web is not None or self._md_web_disabled:
            return
        self._md_web_released = False
        if self._kind in _RICH_KINDS and self._md_text:
            self._render_rich(self._kind, self._path, self._md_text)
        elif self._kind in _WEB_MEDIA_KINDS and self._path:
            self._render_media(self._path)

    def _render_media_async(self, token: int) -> None:
        """下一拍渲染模型/导图（token 防快速切文件）"""
        if token != self._md_token or self._kind not in _WEB_MEDIA_KINDS or not self._path:
            return
        self._render_media(self._path)

    def _render_media(self, path: str) -> None:
        """媒体/模型/思维导图：生成 HTML 交给插件 WebView（无 Qt 回退）"""
        html, _kind = build_media_document(
            path,
            is_dark=bool(self._is_dark),
            text_color=self._text_color,
            secondary=self._secondary_color,
        )
        if not html:
            self._show_message("该文件类型不支持预览，请用默认程序打开")
            return
        web = self._ensure_md_web()
        if web is None:
            self._show_message("⚠️ 该文件需要 Servo 渲染（当前环境不可用），请用默认程序打开")
            return
        self._md_stack.setCurrentWidget(web)
        self._md_web_ok = True
        self._md_web_released = False
        self._md_render_key = self._theme_key()
        web.setHtml(html, QUrl.fromLocalFile(os.path.dirname(path) + os.sep))

    def _theme_key(self) -> Tuple:
        """影响渲染产出外观的主题要素（判断是否需要重渲染）"""
        return (
            bool(self._is_dark),
            self._text_color.name(),
            self._font_size,
            self._font_family,
        )

    def _ensure_md_web(self):
        """懒创建渲染 WebView（插件 WebView → Servo）；不可用返回 None"""
        if self._md_web is not None:
            return self._md_web
        if self._md_web_disabled:
            return None
        try:
            from PyQt5.QtWebChannel import QWebChannel

            from drifox_zero.sdk import WebView

            web = WebView(self._md_stack)
            if callable(enable_preview := getattr(web, "setViewportResizePreview", None)):
                enable_preview(True)
            web.setAttribute(Qt.WA_TranslucentBackground, True)
            channel = QWebChannel(web)
            bridge = _MdLinkBridge(self, web)
            channel.registerObject("preview", bridge)
            web.page().setWebChannel(channel)
            web.loadFinished.connect(self._on_md_web_load_finished)
            self._md_channel = channel
            self._md_bridge = bridge
            self._md_web = web
            self._md_stack.addWidget(web)
        except Exception as e:  # noqa: BLE001 — 缺 Servo 宿主/接口变化时回退 Qt
            logger.warning(f"[FilePreview] markdown WebView 不可用，回退 Qt 渲染: {e}")
            self._md_web_disabled = True
            return None
        return self._md_web

    def _on_md_web_load_finished(self, ok: bool) -> None:
        """WebView 加载失败（缺 Servo 宿主/进程启动失败）→ 回退 Qt 或提示"""
        # 快速切回预览时，已排队销毁的旧 WebView 仍可能发出失败信号。
        if ok or not self._md_web_ok or self.sender() is not self._md_web:
            return
        self._md_web_ok = False
        self._md_web_disabled = True
        if self._kind in _WEB_MEDIA_KINDS:
            self._show_message("⚠️ 当前环境无法用 Servo 渲染该文件，请用默认程序打开")
            return
        if self._kind not in _RICH_KINDS or not self._md_text:
            return
        if self._md_web is not None and self._md_stack.currentWidget() is self._md_web:
            self._render_rich_qt(self._kind, self._path, self._md_text)

    def _open_md_link(self, href: str) -> None:
        """网页和本地 HTML 请求浏览器，其他目标保留系统打开方式"""
        href = (href or "").strip()
        if not href or href.startswith("#"):
            return
        url = QUrl(href)
        if url.scheme() in ("http", "https", "mailto", "file"):
            if not request_browser(url):
                QDesktopServices.openUrl(url)
            return
        base = os.path.dirname(self._path)
        target = os.path.normpath(os.path.join(base, href.split("#", 1)[0]))
        if os.path.exists(target):
            local = QUrl.fromLocalFile(target)
            local.setFragment(url.fragment())
            if not request_browser(local):
                QDesktopServices.openUrl(local)

    def _render_rich(self, kind: str, path: str, text: str) -> None:
        """渲染 markdown/HTML/SVG/CSV/JSON：优先插件 WebView，失败回退 QTextBrowser"""
        self._md_text = text
        web = self._ensure_md_web()
        if web is not None:
            html = self._build_rich_html(kind, path, text)
            if html:
                self._md_stack.setCurrentWidget(web)
                self._md_web_ok = True
                self._md_web_released = False
                web.setHtml(html, QUrl.fromLocalFile(os.path.dirname(path) + os.sep))
                self._md_render_key = self._theme_key()
                return
        self._render_rich_qt(kind, path, text)

    def _build_rich_html(self, kind: str, path: str, text: str) -> Optional[str]:
        """三态渲染类型的 HTML 生成分发"""
        if kind == "html":
            return _html_preview_document(text, is_dark=bool(self._is_dark))
        if kind == "svg":
            return _svg_document(text, is_dark=bool(self._is_dark))
        if kind == "csv":
            return _csv_document(
                text,
                is_dark=bool(self._is_dark),
                text_color=self._text_color,
                secondary=self._secondary_color,
                accent=self._accent_color,
                border=self._border_color,
                font_family=self._font_family,
                font_size=self._font_size,
                delimiter="\t" if path.lower().endswith(".tsv") else ",",
            )
        if kind == "json":
            return _json_document(
                text,
                is_dark=bool(self._is_dark),
                text_color=self._text_color,
                secondary=self._secondary_color,
                accent=self._accent_color,
                border=self._border_color,
                font_family=self._font_family,
                font_size=self._font_size,
            )
        return _markdown_html(
            text,
            is_dark=bool(self._is_dark),
            text_color=self._text_color,
            secondary=self._secondary_color,
            accent=self._accent_color,
            border=self._border_color,
            font_family=self._font_family,
            font_size=self._font_size,
        )

    def _render_rich_qt(self, kind: str, path: str, text: str) -> None:
        """QTextBrowser 回退分发"""
        if kind == "markdown":
            self._render_markdown_qt(path, text)
            return
        if kind == "html":
            self._render_html_qt(path, text)
            return
        if kind == "svg":
            url = QUrl.fromLocalFile(path).toString()
            self._render_html_qt(path, f'<img src="{url}">')
            return
        html = self._build_rich_html(kind, path, text)
        if html:
            self._render_html_qt(path, html)
        else:
            self._render_html_qt(path, f"<pre>{_html_escape(text)}</pre>")

    def _render_html_qt(self, path: str, text: str) -> None:
        """QTextBrowser 回退渲染 HTML"""
        self._md_text = text
        self._md_stack.setCurrentWidget(self._md_view)
        doc = QTextDocument(self._md_view)
        doc.setDefaultFont(self._md_view.font())
        doc.setBaseUrl(QUrl.fromLocalFile(os.path.dirname(path) + os.sep))
        doc.setHtml(text)
        self._replace_md_document(doc)
        self._md_render_key = self._theme_key()

    def _render_markdown_qt(self, path: str, text: str) -> None:
        """QTextBrowser 回退渲染：setMarkdown，并补 Qt 不生成的代码块/引用底色

        ★ 先在未挂到视图上的 QTextDocument 里渲染完、改完块格式，最后
        setDocument 一次挂载。直接在 QTextBrowser.document() 上逐块
        setBlockFormat，每次修改都会触发一次重排（实测 424 块的 30KB
        文档 3.7ms → 243ms），差了两个量级。
        """
        self._md_text = text
        self._md_stack.setCurrentWidget(self._md_view)
        doc = QTextDocument(self._md_view)
        doc.setDefaultFont(self._md_view.font())
        # 相对路径图片靠 baseUrl 解析（QTextBrowser 的资源查找起点）
        doc.setBaseUrl(QUrl.fromLocalFile(os.path.dirname(path) + os.sep))
        doc.setMarkdown(text)
        self._apply_md_block_style(doc)
        self._replace_md_document(doc)
        self._md_render_key = self._theme_key()

    def _replace_md_document(self, document: QTextDocument) -> None:
        # QTextBrowser 只负责销毁内部默认文档；以视图为 parent 的自建文档由本页释放。
        previous = self._md_view.document()
        if previous is not None and previous.parent() is self._md_view:
            previous.deleteLater()
        self._md_view.setDocument(document)

    def _apply_md_block_style(self, doc: QTextDocument) -> None:
        """给等宽块（代码）与缩进块（引用）加底色

        QTextMarkdownImporter 不生成 ``<pre>`` / ``<blockquote>``：代码块只有
        Courier 字体，引用只有左右 40px 缩进，深色主题下与正文完全糊在一起。
        QTextBlockFormat 不支持边框，因此只加底色（代码块额外缩进一档）。
        """
        code_bg = QColor(255, 255, 255, 20) if self._is_dark else QColor(0, 0, 0, 14)
        quote_bg = QColor(255, 255, 255, 12) if self._is_dark else QColor(0, 0, 0, 8)
        cursor = QTextCursor(doc)
        cursor.beginEditBlock()
        block = doc.begin()
        while block.isValid():
            fmt = block.blockFormat()
            if self._block_is_code(block):
                fmt.setBackground(QBrush(code_bg))
                if int(fmt.leftMargin()) < 8:
                    fmt.setLeftMargin(8)
                    fmt.setRightMargin(max(8, int(fmt.rightMargin())))
                cursor.setPosition(block.position())
                cursor.setBlockFormat(fmt)
            elif int(fmt.leftMargin()) >= 30:
                fmt.setBackground(QBrush(quote_bg))
                cursor.setPosition(block.position())
                cursor.setBlockFormat(fmt)
            block = block.next()
        cursor.endEditBlock()

    @staticmethod
    def _block_is_code(block) -> bool:
        """块内全部非空 fragment 都是等宽字体 → 代码块"""
        seen = False
        it = block.begin()
        while not it.atEnd():
            frag = it.fragment()
            if frag.isValid() and frag.text().strip():
                seen = True
                family = (frag.charFormat().fontFamily() or "").lower()
                if "courier" not in family and "mono" not in family:
                    return False
            it += 1
        return seen

    def _on_highlight_ready(self, language: str, skipped: str) -> None:
        """异步上色完成：补上语言名与降级提示（markdown 渲染态不抢提示位）"""
        if self._kind in _RICH_KINDS:
            self._md_skipped = skipped
            if self._md_mode != "render":
                self._set_hint(self._compose_hint(getattr(self, "_base_hint", ""), skipped))
            return
        self._sync_highlight_button(language, skipped)
        self._set_hint(self._compose_hint(getattr(self, "_base_hint", ""), skipped))

    def _sync_highlight_button(self, language: str, skipped: str) -> None:
        """高亮按钮的可用性与悬停说明：无词法器 / 被限流时置灰"""
        if not self._code_view.highlight_enabled():
            # 用户手动关闭：保持可点（用于重新开启）
            self._highlight_btn.setEnabled(True)
            self._highlight_btn.setToolTip("语法高亮：关（点击开启）")
            return
        reasons = {
            "unknown": "该文件类型无语法高亮",
            "too_large": "文件过大，已关闭语法高亮",
            "too_many_lines": "行数过多，已关闭语法高亮",
            "failed": "语法高亮失败",
        }
        if skipped in reasons:
            self._highlight_btn.setEnabled(False)
            self._highlight_btn.setToolTip(reasons[skipped])
            return
        self._highlight_btn.setEnabled(True)
        self._highlight_btn.setToolTip(f"语法高亮：{language or '开'}（点击关闭）")

    def _set_hint(self, text: str) -> None:
        self._hint.setText(text or "")
        self._hint.setVisible(bool(text))

    def _show_message(self, text: str) -> None:
        self._msg_label.setText(text)
        self._content.setCurrentIndex(2)


class QuickPreviewPanel(QWidget):
    """树页下方的快捷预览面板（无顶栏，随树选中项切换内容）

    复用 ``FilePreviewPage`` 的渲染链路（文本高亮 / 图片自适应缩放 / markdown），
    自身不持有选中状态：由卡片在选中变化时投递路径，面板只负责渲染与提示。
    """

    context_menu_requested = pyqtSignal(QPoint)  # 内容区右键（全局坐标）

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("file-tree-quick-preview")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setMinimumHeight(96)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._page: Optional[FilePreviewPage] = None
        self._page_theme = None

        self._tip = QLabel("", self)
        self._tip.setObjectName("file-tree-quick-tip")
        self._tip.setAlignment(Qt.AlignCenter)
        self._tip.setWordWrap(True)

        self._stack = QStackedWidget(self)
        self._stack.addWidget(self._tip)
        layout.addWidget(self._stack, 1)

        self._path = ""

    # ── 公开接口 ──

    def current_path(self) -> str:
        return self._path

    def page(self) -> FilePreviewPage:
        """首次访问时构建内容页，目录与空选区只需要提示标签。"""
        if self._page is None:
            page = FilePreviewPage(self)
            page.set_header_visible(False)
            page.set_edit_allowed(False)  # 快捷预览随树选中切换，不适合进入编辑
            page.context_menu_requested.connect(self.context_menu_requested.emit)
            if self._page_theme is not None:
                page.set_colors(*self._page_theme)
            self._stack.insertWidget(0, page)
            self._page = page
        return self._page

    def show_path(self, path: str) -> bool:
        """载入并显示文件内容；返回是否成功（失败原因由内容区自解释）"""
        self._path = path or ""
        if not self._path:
            self.show_hint("未选择文件")
            return False
        if not detect_kind(self._path):
            self.show_hint("该文件类型不支持预览，双击可用系统程序打开")
            return False
        page = self.page()
        self._stack.setCurrentWidget(page)
        ok = page.load(self._path)
        if not ok:
            self._path = ""  # 读失败（超大/损坏/二进制）：不留下过期路径
        return ok

    def show_hint(self, text: str) -> None:
        self._path = ""
        self._tip.setText(text or "")
        self._stack.setCurrentWidget(self._tip)
        if self._page is not None:
            self._page.release_image()

    def clear(self) -> None:
        self.show_hint("")

    def reload_if_current(self, path: str) -> None:
        """文件被外部修改后重读（当前预览的正是它才动作）"""
        current = self._path
        if not current or not path:
            return
        if os.path.normcase(os.path.normpath(path)) != os.path.normcase(
            os.path.normpath(current)
        ):
            return
        self.show_path(current)

    def set_colors(
        self,
        colors: dict,
        font_family: str = "",
        font_size: int = 0,
        scrollbar_qss: str = "",
    ) -> None:
        """应用卡片主题色（内容区转发给预览页；顶部分隔线由 splitter handle 绘制）"""
        colors = colors or {}
        self._page_theme = (colors, font_family, font_size, scrollbar_qss)
        if self._page is not None:
            self._page.set_colors(*self._page_theme)
        family = font_family or colors.get("font_family") or self.font().family()
        size = int(font_size or colors.get("font_size", 14))
        secondary = colors.get("text_secondary", QColor(150, 150, 150))
        self.setStyleSheet("#file-tree-quick-preview { background: transparent; }")
        self._tip.setStyleSheet(
            f"#file-tree-quick-tip {{ color: {secondary.name()}; background: transparent;"
            f"  font-family: '{family}'; font-size: {size}px; }}"
        )
