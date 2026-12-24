# -*- coding: utf-8 -*-
"""消息列表搜索条与高亮所需的轻量文本工具。"""

from __future__ import annotations

import json
from typing import Any, cast

from PyQt5.QtCore import QEvent, QTimer, pyqtSignal, Qt
from PyQt5.QtGui import QKeyEvent
from PyQt5.QtWidgets import QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy

from app.utils.design_tokens import Colors, font_size_css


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


def collect_message_search_hits(batches: list, query: str) -> list[tuple[int, int, int]]:
    """返回批次、消息下标及卡片正文内的匹配序号。每个工具结果独立计数。"""
    if not query:
        return []
    hits = []
    for batch_index, batch in enumerate(batches or []):
        offset = 0
        for message_index, message in enumerate(batch or []):
            count = count_query_matches(searchable_message_text(message), query)
            is_tool = message.get("role") == "tool"
            start = 0 if is_tool else offset
            hits.extend((batch_index, message_index, start + i) for i in range(count))
            if not is_tool:
                offset += count
    return hits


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
        self.input.setClearButtonEnabled(True)
        self.input.setObjectName("messageSearchInput")
        # 搜索命中要遍历全部消息并对每张卡片执行 runJavaScript，按 200ms 防抖
        # 合并快速输入；清空、关闭与窗口隐藏时立即取消/执行，避免残留查询。
        self._search_debounce = QTimer(self)
        self._search_debounce.setSingleShot(True)
        self._search_debounce.setInterval(200)
        self._search_debounce.timeout.connect(self._emit_debounced_query)
        self.input.textChanged.connect(self._on_input_text_changed)
        self.input.returnPressed.connect(self.nextRequested)
        self.input.installEventFilter(self)
        layout.addWidget(self.input, 1)

        self.result_label = QLabel("", self)
        self.result_label.setMinimumWidth(60)
        self.result_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.result_label)

        self.previous_button = QPushButton("↑", self)
        self.previous_button.setToolTip("上一个匹配（Shift+Enter）")
        self.previous_button.setFixedSize(28, 28)
        self.previous_button.clicked.connect(self.previousRequested)
        layout.addWidget(self.previous_button)

        self.next_button = QPushButton("↓", self)
        self.next_button.setToolTip("下一个匹配（Enter）")
        self.next_button.setFixedSize(28, 28)
        self.next_button.clicked.connect(self.nextRequested)
        layout.addWidget(self.next_button)

        self.close_button = QPushButton("×", self)
        self.close_button.setToolTip("关闭搜索（Esc）")
        self.close_button.setFixedSize(28, 28)
        self.close_button.clicked.connect(self._on_closed)
        layout.addWidget(self.close_button)

        self.refresh_theme()
        self.hide()

    def _on_input_text_changed(self, text: str):
        if not text:
            # 清空立即同步，避免高亮残留 200ms
            self._search_debounce.stop()
            self.queryChanged.emit("")
        else:
            self._search_debounce.start()

    def _emit_debounced_query(self):
        self.queryChanged.emit(self.input.text())

    def hideEvent(self, a0):
        self._search_debounce.stop()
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
                self.previousRequested.emit()
                return True
        return super().eventFilter(a0, a1)

    def _on_closed(self):
        self._search_debounce.stop()
        self.closed.emit()

    def show_search(self, query: str = "") -> None:
        self.show()
        self._search_debounce.stop()
        self.input.setText(query)
        self.input.setFocus()
        self.input.selectAll()

    def set_result_count(self, count: int, current: int | None = None) -> None:
        if not count:
            self.result_label.setText("未找到")
        elif current is not None:
            self.result_label.setText(f"{current}/{count}")
        else:
            self.result_label.setText(f"{count} 处命中")

    def refresh_theme(self) -> None:
        self.setStyleSheet(
            f"QFrame#messageSearchBar {{ background: {Colors.CARD_BG.format(alpha=245)}; "
            f"border: 1px solid {Colors.BORDER}; border-radius: 9px; }}"
            f"QLineEdit#messageSearchInput {{ color: {Colors.TEXT_PRIMARY}; "
            f"background: {Colors.CARD_BG_DIM}; border: 1px solid {Colors.BORDER}; "
            f"border-radius: 6px; padding: 4px 8px; {font_size_css(13)} }}"
            f"QLabel {{ color: {Colors.TEXT_SECONDARY}; {font_size_css(12)} }}"
            "QPushButton { border: none; border-radius: 5px; padding: 0; }"
            f"QPushButton:hover {{ background: {Colors.HOVER_BG}; }}"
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
    let count = 0, active = null, match = re.exec(text);
    for (const {node, start, eligible} of parts) {
        const end = start + node.length;
        if (!match) break;
        if (match.index >= end) continue;
        const fragment = document.createDocumentFragment();
        let pos = 0;
        while (match && match.index < end) {
            const from = Math.max(0, match.index - start);
            const to = Math.min(node.length, re.lastIndex - start);
            if (from > pos) fragment.append(node.data.slice(pos, from));
            const mark = document.createElement('mark');
            mark.className = 'dfx-find-hit';
            mark.textContent = node.data.slice(from, to);
            mark.style.background = eligible && count === index ? '#ffad42' : '#ffe08a';
            mark.style.color = '#1f2937';
            if (eligible && count === index) {
                mark.dataset.dfxFindActive = 'true';
                if (!active) active = mark;
            }
            fragment.append(mark);
            pos = to;
            if (re.lastIndex > end) break;
            if (eligible) count++;
            match = re.exec(text);
        }
        if (pos < node.length) fragment.append(node.data.slice(pos));
        node.replaceWith(fragment);
    }
    if (!active) return null;
    reveal(active);
    active.scrollIntoView?.({block: 'center'});
    return active.getBoundingClientRect().top;
})"""
