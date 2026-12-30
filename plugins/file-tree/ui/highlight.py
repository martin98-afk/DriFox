# -*- coding: utf-8 -*-
"""语法高亮 — 按文件类型做词法着色（pygments 驱动，缺失时自动降级）

为什么全文 lex 再按行分桶，而不是在 QSyntaxHighlighter 回调里逐块分析：
- QSyntaxHighlighter 是逐 block 回调的，把 pygments 的状态机拆进回调要自己维护
  lexer 状态栈，跨行结构（三引号、模板字符串、嵌套注释）极易错位
- 预览显示上限 TEXT_MAX_LINES（20000 行）与本模块的限流阈值解耦：超过
  HIGHLIGHT_MAX_BYTES / HIGHLIGHT_MAX_LINES 只关高亮、文本照常显示，
  所以放大显示上限不会让高亮跟着变贵


配色：暗色取 One Dark，亮色取 Solarized Light，跟随卡片主题切换。
"""

import os
from functools import lru_cache
from time import perf_counter
from typing import Callable, Dict, List, Optional, Tuple

from PyQt5.QtCore import QTimer
from PyQt5.QtGui import QColor, QFont, QSyntaxHighlighter, QTextCharFormat, QTextDocument

# ── 限流阈值 ──────────────────────────────────────────────

HIGHLIGHT_MAX_BYTES = 256 * 1024  # 超过只显示纯文本
HIGHLIGHT_MAX_LINES = 4000

# ── 配色表 ────────────────────────────────────────────────

# 样式键 → (暗色, 亮色, 粗体, 斜体)
_PALETTE: Dict[str, Tuple[str, str, bool, bool]] = {
    "keyword": ("#c678dd", "#a626a4", False, False),
    "string": ("#98c379", "#50a14f", False, False),
    "comment": ("#7f848e", "#a0a1a7", False, True),
    "number": ("#d19a66", "#986801", False, False),
    "function": ("#61afef", "#4078f2", False, False),
    "class": ("#e5c07b", "#c18401", False, False),
    "builtin": ("#56b6c2", "#0184bc", False, False),
    "operator": ("#56b6c2", "#0184bc", False, False),
    "error": ("#e06c75", "#e45649", True, False),
}

# ── token → 样式键 ────────────────────────────────────────


@lru_cache(maxsize=256)
def _style_of(ttype) -> str:
    """pygments token 类型 → 样式键（空串表示沿用默认文字色）"""
    try:
        from pygments.token import Token
    except ImportError:
        return ""
    try:
        if ttype in Token.Comment:
            return "comment"
        # Decorator / Attribute / Class / Namespace / Tag 归一类（黄），
        # 语义上都是「名字」，不需要四套颜色
        if (
            ttype in Token.Name.Class
            or ttype in Token.Name.Namespace
            or ttype in Token.Name.Decorator
            or ttype in Token.Name.Attribute
        ):
            return "class"
        if ttype in Token.Name.Tag:
            return "keyword"
        if ttype in Token.Name.Function:
            return "function"
        if ttype in Token.Name.Builtin:
            return "builtin"
        if ttype in Token.Literal.String:
            return "string"
        if ttype in Token.Literal.Number:
            return "number"
        if ttype in Token.Keyword:
            return "keyword"
        if ttype in Token.Operator:
            return "operator"
        if ttype in Token.Error:
            return "error"
    except TypeError:  # 非 pygments token（理论上不会出现）
        return ""
    return ""


# ── 词法器探测 ────────────────────────────────────────────


def find_lexer(path: str):
    """按文件名找 pygments 词法器，返回 ``(lexer, 语言名)``；找不到返回 ``(None, "")``"""
    try:
        from pygments.lexers import get_lexer_for_filename
        from pygments.util import ClassNotFound
    except ImportError:
        return None, ""
    name = os.path.basename(path or "")
    if not name:
        return None, ""
    try:
        lexer = get_lexer_for_filename(name)
    except ClassNotFound:
        return None, ""
    except Exception:  # 词法器内部正则冲突等，一律当「没有」
        return None, ""
    try:
        label = lexer.name or (lexer.aliases[0] if lexer.aliases else "")
    except Exception:
        label = ""
    return lexer, label


# ── 分桶 ──────────────────────────────────────────────────


def build_spans(
    text: str, lexer, is_cancelled: Optional[Callable[[], bool]] = None
) -> List[List[Tuple[int, int, str]]]:
    """把整段文本 lex 成 ``spans[行号] = [(起, 止, 样式键), ...]``（Qt UTF-16 偏移，不含换行）"""
    line_count = text.count("\n") + 1
    spans: List[List[Tuple[int, int, str]]] = [[] for _ in range(line_count)]
    line = 0
    col = 0
    for index, (ttype, value) in enumerate(lexer.get_tokens(text)):
        if index % 256 == 0 and is_cancelled and is_cancelled():
            return []
        if not value:
            continue
        style = _style_of(ttype)
        parts = value.split("\n")
        for i, part in enumerate(parts):
            if i:
                line += 1
                col = 0
            # Qt 以 UTF-16 计数，表情符号后的关键字不能错一列。
            width = len(part) if part.isascii() else len(part.encode("utf-16-le")) // 2
            if part and style and 0 <= line < line_count:
                spans[line].append((col, col + width, style))
            col += width
    return spans


def analyze(
    path: str, text: str, is_cancelled: Optional[Callable[[], bool]] = None
) -> Tuple[List[List[Tuple[int, int, str]]], str, str]:
    """分析文本，返回 ``(spans, 语言名, 跳过原因)``；跳过原因为空串表示高亮可用"""
    try:
        size = os.path.getsize(path)
    except OSError:
        size = len(text.encode("utf-8", "ignore"))
    if size > HIGHLIGHT_MAX_BYTES:
        return [], "", "too_large"
    if text.count("\n") + 1 > HIGHLIGHT_MAX_LINES:
        return [], "", "too_many_lines"
    lexer, label = find_lexer(path)
    if lexer is None:
        return [], "", "unknown"
    try:
        return build_spans(text, lexer, is_cancelled), label, ""
    except Exception:
        return [], "", "failed"


# ── 高亮器 ────────────────────────────────────────────────


class CodeHighlighter(QSyntaxHighlighter):
    """按预计算 spans 上色的高亮器（不改文本，只 setFormat）"""

    def __init__(self, document: QTextDocument):
        super().__init__(document)
        self._spans: List[List[Tuple[int, int, str]]] = []
        self._formats: Dict[str, QTextCharFormat] = {}
        self._is_dark = True
        self._batch = QTimer(self)
        self._batch.setSingleShot(True)
        self._batch.timeout.connect(self._paint_batch)
        self._next_block = 0
        self._first_block = 0
        self.set_theme(is_dark=True)

    # ── 主题 ──

    def set_theme(self, is_dark: bool = True) -> None:
        if self._formats and self._is_dark == bool(is_dark):
            return
        self._is_dark = bool(is_dark)
        self._formats = {}
        for key, (dark, light, bold, italic) in _PALETTE.items():
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(dark if self._is_dark else light))
            if bold:
                fmt.setFontWeight(QFont.Bold)
            if italic:
                fmt.setFontItalic(True)
            self._formats[key] = fmt
        if self._spans:
            self._repaint()

    # ── 内容 ──

    def clear(self, *, replacing_text: bool = False) -> None:
        self._batch.stop()
        if not self._spans:
            return
        self._spans = []
        # 紧接 setPlainText 会整体替换文档，不必先给旧文件逐行去色。
        if not replacing_text:
            self.rehighlight()

    def set_spans(self, spans: List[List[Tuple[int, int, str]]], first_block: int = 0) -> None:
        if not spans:
            self.clear()
            return
        self._spans = spans
        self._first_block = first_block
        self._repaint()

    def _repaint(self) -> None:
        self._batch.stop()
        if self.document().blockCount() <= 256:
            self.rehighlight()
            return
        self._next_block = 0
        self._paint_batch()

    def _paint_batch(self) -> None:
        # 从当前视口开始，先画屏内行。整批 rehighlight 会阻断大文件的滚动和切换。
        doc = self.document()
        if not self._spans or doc is None:
            return
        total = doc.blockCount()
        deadline = perf_counter() + 0.003
        while self._next_block < total:
            row = (self._first_block + self._next_block) % total
            self.rehighlightBlock(doc.findBlockByNumber(row))
            self._next_block += 1
            if self._next_block < total and perf_counter() >= deadline:
                self._batch.start(1)
                return

    def has_spans(self) -> bool:
        return bool(self._spans)

    # ── 回调 ──

    def highlightBlock(self, text: str) -> None:  # noqa: N802 (Qt 命名)
        if not self._spans:
            return
        block = self.currentBlock()
        if block is None:
            return
        number = block.blockNumber()
        if number < 0 or number >= len(self._spans):
            return
        length_limit = block.length() - 1
        for start, end, style in self._spans[number]:
            fmt = self._formats.get(style)
            if fmt is None or start >= length_limit:
                continue
            length = min(end, length_limit) - start
            if length > 0:
                self.setFormat(start, length, fmt)
