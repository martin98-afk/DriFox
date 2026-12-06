"""可展开的消息字段树。字段值按需显示，长数组分批创建 Qt 节点。"""

from __future__ import annotations

import json
from itertools import chain, islice

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QLabel,
    QPlainTextEdit,
    QSizePolicy,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .trace_models import ThemePalette

_PAGE_SIZE = 100


class FieldInspector(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._data = None
        self.setObjectName("traceFields")
        self.setAttribute(Qt.WA_StyledBackground)
        self._path = QLabel(self)
        self._path.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._path.setTextFormat(Qt.PlainText)
        self._path.setMaximumHeight(26)
        self._path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._tree = QTreeWidget()
        self._tree.setColumnCount(2)
        self._tree.setHeaderHidden(True)
        self._tree.setUniformRowHeights(True)
        self._tree.setColumnWidth(0, 145)
        self._tree.setIndentation(16)
        self._tree.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._tree.itemExpanded.connect(self._expand)
        self._tree.currentItemChanged.connect(self._select)
        self._value = QPlainTextEdit()
        self._value.setReadOnly(True)
        self._value.setUndoRedoEnabled(False)
        self._value.hide()
        panes = self._panes = QSplitter(Qt.Vertical)
        panes.setHandleWidth(6)
        panes.addWidget(self._tree)
        panes.addWidget(self._value)
        panes.setStretchFactor(0, 2)
        panes.setStretchFactor(1, 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(13, 10, 13, 10)
        layout.setSpacing(10)
        layout.addWidget(self._path)
        layout.addWidget(panes, 1)

    def set_palette(self, pal: ThemePalette):
        from .turn_list_widget import unified_scrollbar

        self.setStyleSheet(
            f"QWidget#traceFields {{background: {pal.card_bg.name()}; border-radius: 9px;}}"
            f"QTreeWidget, QPlainTextEdit {{background: {pal.q('line', 5)}; color: {pal.q('text')}; "
            f"border: 1px solid {pal.q('line', 22)}; border-radius: 6px; font-family: '{pal.font_family}'; "
            f"font-size: {pal.font_px}px; outline: 0;}}"
            f"QTreeWidget::item {{height: {pal.font_px + 13}px; border: none;}}"
            f"QTreeWidget::item:selected {{background: {pal.q('accent', 35)}; color: {pal.q('text')};}}"
            f"QHeaderView::section {{background: {pal.card_bg.name()}; color: {pal.q('text_muted')}; "
            f"border: 0; border-bottom: 1px solid {pal.q('line', 25)}; padding: 5px; font-size: {pal.font_px - 2}px;}}"
            f"QLabel {{color: {pal.q('accent')}; font-size: {pal.font_px - 1}px;}}"
            f"QPlainTextEdit {{padding: 8px;}} QSplitter::handle {{background: transparent;}}" + unified_scrollbar(6)
        )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._panes.setOrientation(Qt.Horizontal if self.width() >= 720 else Qt.Vertical)

    def set_fields(self, data, source: str):
        if data is self._data and source == getattr(self, "_source", None):
            return
        self._data, self._source = data, source
        self._tree.clear()
        self._value.clear()
        self._path.setText(source)
        self._path.setToolTip(source)
        self._panes.setVisible(data is not None)
        if data is not None:
            root = self._tree.invisibleRootItem()
            primary = ("content", "tool_calls", "arguments", "reasoning_content")
            ordered = chain(
                ((k, data[k]) for k in primary if k in data), ((k, v) for k, v in data.items() if k not in primary)
            )
            self._populate(root, iter(ordered), source)
            for i in range(root.childCount()):
                node = root.child(i)
                if node.text(0) in primary and getattr(node, "value", None):
                    self._tree.setCurrentItem(node)
                    node.setExpanded(isinstance(node.value, (dict, list)))
                    break

    def rebase_source(self, source):
        """同一值在新请求内移动时更新已展开节点的路径，保留编辑器与文字选区。"""
        old = getattr(self, "_source", None)
        if old is None or old == source:
            return
        self._source = source
        stack = [self._tree.invisibleRootItem()]
        while stack:
            parent = stack.pop()
            for i in range(parent.childCount()):
                item = parent.child(i)
                item.path = source + item.path[len(old) :]
                stack.append(item)
        current = self._tree.currentItem()
        path = current.path if current else source
        self._path.setText(path)
        self._path.setToolTip(path)

    def _populate(self, parent, entries, path):
        for key, value in islice(entries, _PAGE_SIZE):
            nested = isinstance(value, (list, dict))
            if nested:
                desc = (value.get("role") or value.get("name") or value.get("type")) if isinstance(value, dict) else ""
                preview = f"{desc}  ·  {len(value)} 项" if desc else f"{len(value)} 项"
            else:
                text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
                preview = text[:96].replace("\n", " ") + ("…" if len(text) > 96 else "")
            item = QTreeWidgetItem(parent, [str(key), preview])
            item.path = f"{path}[{key}]" if isinstance(key, int) else f"{path}.{key}"
            item.value = value
            if nested and value:
                item.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
        # 仅在还有元素时放分页节点，迭代器保留当前位置。
        first = next(entries, None)
        if first is not None:
            more = QTreeWidgetItem(parent, ["展开更多字段", ""])
            more.entries = chain((first,), entries)
            more.path = path
            more.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)

    def _expand(self, item):
        if item.childCount():
            return
        entries = getattr(item, "entries", None)
        if entries is None:
            value = item.value
            entries = iter(value.items()) if isinstance(value, dict) else enumerate(value)
        self._populate(item, entries, item.path)

    def _select(self, item, _previous):
        self._value.clear()
        self._value.hide()
        if item is None:
            return
        self._path.setText(item.path)
        self._path.setToolTip(item.path)
        if hasattr(item, "value"):
            value = item.value
            if isinstance(value, (dict, list)) and value:
                return
            self._value.show()
            self._value.setPlainText(
                value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
            )
