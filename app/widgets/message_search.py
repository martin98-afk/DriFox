# -*- coding: utf-8 -*-
"""消息列表搜索条与高亮所需的轻量文本工具。"""

from __future__ import annotations

import json
from bisect import bisect_right
from typing import Any, cast

from PyQt5.QtCore import QEvent, QRectF, Qt, QTimer, QVariantAnimation, pyqtSignal
from PyQt5.QtGui import QKeyEvent, QPainter
from PyQt5.QtWidgets import QFrame, QHBoxLayout, QLabel, QLineEdit, QSizePolicy

from app.utils.design_tokens import Animations, Colors, font_size_css, qcolor_from_token
from app.utils.motion import retarget
from app.utils.utils import get_icon
from app.widgets.composer_buttons import ComposerButton


def searchable_message_text(message: dict[str, Any]) -> str:
    """提取消息中可搜索的文本，图片和其他非文本块不参与匹配。"""
    content = message.get("content", "") if isinstance(message, dict) else ""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for block in content:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict) and isinstance(block.get("text"), str):
            parts.append(block["text"])
    return "\n".join(parts)


def count_query_matches(text: str, query: str) -> int:
    """统计不重叠的大小写不敏感命中数。"""
    return str(text or "").casefold().count(query.casefold()) if query else 0


class MessageSearchIndex:
    """每条命中消息只存一个区间。按累计命中数二分定位，工具输出单独计数。"""

    def __init__(self, query: str):
        self._query = query.casefold()
        self._ends: list[int] = []
        self._ranges: list[tuple[int, int, int]] = []

    def add_batch(self, batch_index: int, batch: list) -> None:
        offset = 0
        for message_index, message in enumerate(batch or ()):
            count = searchable_message_text(message).casefold().count(self._query)
            if not count:
                continue
            is_tool = message.get("role") == "tool"
            self._ranges.append((batch_index, message_index, 0 if is_tool else offset))
            self._ends.append(len(self) + count)
            if not is_tool:
                offset += count

    def __len__(self) -> int:
        return self._ends[-1] if self._ends else 0

    def __getitem__(self, index: int) -> tuple[int, int, int]:
        if index < 0:
            index += len(self)
        if not 0 <= index < len(self):
            raise IndexError(index)
        row = bisect_right(self._ends, index)
        batch, message, offset = self._ranges[row]
        return batch, message, offset + index - (self._ends[row - 1] if row else 0)

    def __iter__(self):
        for index in range(len(self)):
            yield self[index]

    def results(self):
        # 常规短查询保留原列表接口，密集命中避免逐个创建三元组。
        return list(self) if len(self) <= 256 else self


def collect_message_search_hits(batches: list, query: str):
    """同步入口，返回按显示顺序可索引的全部命中。"""
    if not query:
        return []
    hits = MessageSearchIndex(query)
    for index, batch in enumerate(batches or ()):
        hits.add_batch(index, batch)
    return hits.results()


class _MatchCount(QLabel):
    """数字立即更新，底部细线显示当前匹配在全部结果中的位置。"""

    def __init__(self, parent):
        super().__init__(parent)
        self._progress = 0.0
        self._slide = QVariantAnimation(self)
        self._slide.valueChanged.connect(self._set_progress)
        self.setMinimumWidth(60)
        self.setFixedHeight(28)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)

    def _set_progress(self, value):
        self._progress = value
        self.update(0, self.height() - 5, self.width(), 5)

    def clear(self):
        self._slide.stop()
        self._progress = 0.0
        super().clear()

    def hideEvent(self, event):
        self._slide.stop()
        super().hideEvent(event)

    def show_match(self, current, total):
        self.setText(f"{current}/{total}")
        target = current / total
        if not retarget(
            self._slide,
            self._progress,
            target,
            epsilon=0.005,
            duration=Animations.HOVER_MS if self.isVisible() else 0,
            curve=Animations.EASE_HOVER,
        ):
            self._set_progress(target)

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self._progress:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        accent = qcolor_from_token(Colors.TEXT_ACCENT)
        track = QRectF(6, self.height() - 4, self.width() - 12, 2)
        accent.setAlpha(38)
        painter.setBrush(accent)
        painter.drawRoundedRect(track, 1, 1)
        accent.setAlpha(220)
        painter.setBrush(accent)
        track.setWidth(max(2, track.width() * self._progress))
        painter.drawRoundedRect(track, 1, 1)
        painter.end()


class MessageSearchBar(QFrame):
    """聊天消息列表上方的浮动搜索条。"""

    queryChanged = pyqtSignal(str)
    nextRequested = pyqtSignal()
    previousRequested = pyqtSignal()
    closed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("messageSearchBar")
        # QOpenGLWidget/Servo 共享纹理可能盖住普通 QWidget 子项。作为宿主拥有的
        # Tool 窗口显示，确保搜索栏始终浮在消息卡片渲染表面之上。
        self.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(42)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(5)

        self.input = QLineEdit(self)
        self.input.setPlaceholderText("搜索当前会话消息")
        self.input.setAccessibleName("搜索当前会话消息")
        self.input.addAction(get_icon("Search"), QLineEdit.LeadingPosition)
        self.input.setClearButtonEnabled(True)
        self.input.setObjectName("messageSearchInput")
        # 搜索命中要遍历全部消息并对每张卡片执行 runJavaScript，按 200ms 防抖
        # 合并快速输入；清空、关闭与窗口隐藏时立即取消/执行，避免残留查询。
        self._search_debounce = QTimer(self)
        self._search_debounce.setSingleShot(True)
        self._search_debounce.setInterval(200)
        self._search_debounce.timeout.connect(self._emit_debounced_query)
        self.input.textChanged.connect(self._on_input_text_changed)
        self._work_timer = QTimer(self)
        self._work_timer.setSingleShot(True)
        self._work_timer.timeout.connect(self._step)
        self._work = None
        self.submitting = False
        self.direction = 1
        self.input.returnPressed.connect(lambda: self._navigate(1))
        self.input.installEventFilter(self)
        layout.addWidget(self.input, 1)

        self.result_label = _MatchCount(self)
        layout.addWidget(self.result_label)

        def button(name, hint, action):
            control = ComposerButton(self)
            control.setToolTip(hint)
            control.setAccessibleName(name)
            control.clicked.connect(action)
            layout.addWidget(control)
            return control

        self.previous_button = button("上一个匹配", "上一个匹配（Shift+Enter）", lambda: self._navigate(-1))
        self.next_button = button("下一个匹配", "下一个匹配（Enter）", lambda: self._navigate(1))
        self.close_button = button("关闭搜索", "关闭搜索（Esc）", self._on_closed)
        self.refresh_theme()
        self.hide()

    def _cancel_work(self):
        self._work_timer.stop()
        self._work = None

    def run_search(self, steps):
        self._cancel_work()
        self._work = steps
        self._step()

    def _step(self):
        work = self._work
        if work is None:
            return
        more = next(work, False)
        if self._work is not work:
            return
        if more:
            self.result_label.setText("查找中…")
            self._work_timer.start(1)
        else:
            self._work = None

    def _navigate(self, direction):
        self.direction = direction
        if self._search_debounce.isActive():
            # 同步提交时由下方信号定位一次。跨帧搜索则在完成时使用最后一次方向。
            self._search_debounce.stop()
            self.submitting = True
            try:
                self._emit_debounced_query()
            finally:
                self.submitting = False
        if self._work is None:
            (self.nextRequested if direction > 0 else self.previousRequested).emit()

    def _on_input_text_changed(self, text: str):
        self._cancel_work()
        self.direction = 1
        self.result_label.clear()
        if not text.strip():
            # 清空立即同步，避免高亮残留 200ms
            self._search_debounce.stop()
            self.queryChanged.emit("")
        else:
            self._search_debounce.start()

    def _emit_debounced_query(self):
        self.queryChanged.emit(self.input.text())

    def hideEvent(self, a0):
        self._search_debounce.stop()
        self._cancel_work()
        super().hideEvent(a0)

    def eventFilter(self, a0, a1):
        if a0 is self.input and a1 is not None and a1.type() == QEvent.Type.KeyPress:
            event = cast(QKeyEvent, a1)
            if event.key() == Qt.Key.Key_Escape:
                self._on_closed()
                return True
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and bool(
                event.modifiers() & Qt.KeyboardModifier.ShiftModifier
            ):
                self._navigate(-1)
                return True
        return super().eventFilter(a0, a1)

    def _on_closed(self):
        self._search_debounce.stop()
        self._cancel_work()
        self.closed.emit()

    def reset_search(self):
        self.hide()
        self._search_debounce.stop()
        self._cancel_work()
        self.result_label.clear()
        blocked = self.input.blockSignals(True)
        try:
            self.input.clear()
        finally:
            self.input.blockSignals(blocked)

    def show_search(self, query: str = "") -> None:
        self.show()
        self._search_debounce.stop()
        self.result_label.clear()
        self.input.setText(query)
        self.input.setFocus()
        self.input.selectAll()

    def set_result_count(self, count: int, current: int | None = None) -> None:
        if count and current is not None:
            self.result_label.show_match(current, count)
        else:
            self.result_label.clear()
            self.result_label.setText(f"{count} 处命中" if count else "未找到")

    def refresh_theme(self) -> None:
        self.close_button.setIcon(get_icon("关闭"))
        self.next_button.setIcon(get_icon("展开"))
        self.previous_button.setIcon(get_icon("折叠"))
        self.setStyleSheet(
            f"QFrame#messageSearchBar {{ background: {Colors.CARD_BG.format(alpha=245)}; "
            f"border: 1px solid {Colors.BORDER}; border-radius: 9px; }}"
            f"QLineEdit#messageSearchInput {{ color: {Colors.TEXT_PRIMARY}; "
            f"background: {Colors.CARD_BG_DIM}; border: 1px solid {Colors.BORDER}; "
            f"border-radius: 8px; padding: 4px 6px; {font_size_css(13)} }}"
            f"QLineEdit#messageSearchInput:focus {{ border-color: {Colors.TEXT_ACCENT}; }}"
            f"QLabel {{ color: {Colors.TEXT_SECONDARY}; background: transparent; {font_size_css(12)} }}"
        )


def search_highlight_script(query: str, index: int, tool_call_id: str | int | None = None) -> str:
    return f"{_SEARCH_JS}({json.dumps(query)}, {index}, {json.dumps(tool_call_id)})"


_SEARCH_JS = r"""((q, index, toolId) => {
    const root = document.body;
    if (!root) return null;
    const parents = new Set();
    for (const mark of root.querySelectorAll('mark.dfx-find-hit')) {
        parents.add(mark.parentNode);
        mark.replaceWith(...mark.childNodes);
    }
    parents.forEach(parent => parent.normalize());
    if (!q) return null;

    function reveal(element) {
        const panel = element.closest('.dfx-group-body');
        if (panel && panel.hasAttribute('data-group-hidden')) {
            const button = panel.previousElementSibling;
            const root = document.getElementById('content-placeholder');
            button?.setAttribute('aria-expanded', 'true');
            root?._groupOverrides?.set(button?.dataset.groupStart, true);
            panel.removeAttribute('data-group-hidden');
            if (panel.hasAttribute('data-live')) window._requestLazyToolBodiesIn?.(panel);
        }
        const section = element.closest('#tool-section');
        if (section) {
            section.dataset.collapsed = 'false';
            document.getElementById('tool-separator')?.setAttribute('aria-expanded', 'true');
        }
        for (let el = element; el; el = el.parentElement) {
            if (el.tagName === 'DETAILS') el.open = true;
            if (!el.matches('.cm-collapsible')) continue;
            if (typeof syncExpandedAttrs === 'function') syncExpandedAttrs(el, true);
            else el.dataset.expanded = 'true';
            const body = el.querySelector('.cm-collapsible__body');
            if (body) Object.assign(body.style, {height: 'auto', opacity: '1', overflow: ''});
        }
        if (typeof reportGroupHeightAfterLayout === 'function') reportGroupHeightAfterLayout();
    }

    let target = null;
    if (index >= 0 && toolId !== null) {
        const tools = Array.from(root.querySelectorAll('.tool-block'));
        target = typeof toolId === 'number' ? tools[toolId] : tools.find(el => el.dataset.toolCallId === toolId);
        if (!target) return null;
        reveal(target);
        if (target.dataset.lazyBody === '1') {
            window._requestToolBodyFor?.(target, true);
            return null;
        }
    }

    // 同一个段落内允许跨链接、强调和代码着色节点，块之间不能拼出命中。
    const re = new RegExp(q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'gi');
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    let node, lastBlock, text = '';
    const parts = [];
    while ((node = walker.nextNode())) {
        const parent = node.parentElement;
        if (!parent || parent.closest('script,style,button,textarea,input,summary,.tool-block__header,.args-key,[aria-hidden="true"]')) continue;
        const tool = parent.closest('.tool-block');
        if (tool && tool.querySelector('.result-row') && !parent.closest('.result-row')) continue;
        if (parent.matches('.result-row .args-value') && parent.querySelector('details')) continue;
        const block = parent.closest('p,div,li,td,th,pre,h1,h2,h3,h4,h5,h6,blockquote');
        if (block !== lastBlock) text += '\n';
        lastBlock = block;
        parts.push({node, start: text.length, eligible: tool === target});
        text += node.data;
    }

    // 每个文本节点独立替换，避免 Range.extractContents 拆开链接、丢失事件监听器。
    // 常见单字在长日志里可能出现数万次。仅构造一小段标记，仍逐项计数，
    // 当前项跨越多个内联元素时，保留其所有片段。
    let count = 0, painted = 0, active = null, match = re.exec(text);
    const first = Math.max(0, index - 128);
    for (const {node, start, eligible} of parts) {
        const end = start + node.length;
        if (!match) break;
        if (match.index >= end) continue;
        let fragment = null;
        let pos = 0;
        while (match && match.index < end) {
            const from = Math.max(0, match.index - start);
            const to = Math.min(node.length, re.lastIndex - start);
            const selected = eligible && count === index;
            if (!selected && (painted >= 256 || count < first)) {
                if (re.lastIndex > end) break;
                if (eligible) count++;
                match = re.exec(text);
                continue;
            }
            if (!fragment) fragment = document.createDocumentFragment();
            painted++;
            if (from > pos) fragment.append(node.data.slice(pos, from));
            const mark = document.createElement('mark');
            mark.className = 'dfx-find-hit';
            mark.textContent = node.data.slice(from, to);
            mark.style.background = selected ? '#ffad42' : '#ffe08a';
            mark.style.color = '#1f2937';
            if (selected) {
                mark.dataset.dfxFindActive = 'true';
                if (!active) active = mark;
            }
            fragment.append(mark);
            pos = to;
            if (re.lastIndex > end) break;
            if (eligible) count++;
            match = re.exec(text);
        }
        if (!fragment) continue;
        if (pos < node.length) fragment.append(node.data.slice(pos));
        node.replaceWith(fragment);
    }
    if (!active) return null;
    reveal(active);
    active.scrollIntoView?.({block: 'center'});
    return active.getBoundingClientRect().top;
})"""
