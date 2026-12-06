"""发送前模型输入的目录与正文检查器。"""

from __future__ import annotations

import json
import time

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .field_inspector import FieldInspector
from .inspector_tabs import InspectorTabs
from .trace_models import content_to_text
from .turn_list_widget import unified_scrollbar

_ROLE = {
    "system": "系统提示",
    "developer": "开发者指令",
    "user": "用户消息",
    "assistant": "助手消息",
    "tool": "工具结果",
}
_SECTIONS = {"instructions": "系统指令", "system": "系统提示", "messages": "消息", "input": "输入", "tools": "工具定义"}
_PROTOCOLS = {
    "openai_chat": "Chat Completions",
    "openai_responses": "Responses API",
    "anthropic_messages": "Anthropic Messages",
}


def _readable(value):
    if isinstance(value, list):
        return content_to_text(value)
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


class RequestInspector(QWidget):
    PAGE = 100

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("requestWorkspace")
        self.setAttribute(Qt.WA_StyledBackground)
        self._sample = None
        self._source_key = None
        self._history_item = None
        self._active = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        header = QFrame()
        header.setObjectName("requestHead")
        line = QHBoxLayout(header)
        line.setContentsMargins(20, 12, 20, 12)
        mark = QLabel("{ }")
        mark.setObjectName("requestMark")
        mark.setFixedSize(38, 38)
        mark.setAlignment(Qt.AlignCenter)
        line.addWidget(mark)
        model_col = QVBoxLayout()
        model_col.setSpacing(2)
        self._model = QLabel("等待模型请求")
        self._model.setTextFormat(Qt.PlainText)
        self._model.setObjectName("requestModel")
        self._model.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        model_col.addWidget(self._model)
        self._counts = QLabel()
        model_col.addWidget(self._counts)
        line.addLayout(model_col, 1)
        self._protocol = QLabel()
        self._protocol.setObjectName("protocol")
        line.addWidget(self._protocol, 0, Qt.AlignVCenter)
        self._time = QLabel()
        line.addWidget(self._time)
        outer.addWidget(header)

        self._split = QSplitter(Qt.Horizontal)
        self._split.setHandleWidth(1)
        self._nav = QTreeWidget()
        self._nav.setHeaderHidden(True)
        self._nav.setMinimumWidth(130)
        self._nav.setUniformRowHeights(True)
        self._nav.setIndentation(13)
        self._nav.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._nav.currentItemChanged.connect(self._selected)
        self._nav.itemExpanded.connect(self._expand)
        self._split.addWidget(self._nav)
        panel = self._reader = QFrame()
        panel.setObjectName("requestReader")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(8)
        self._source = QLabel()
        self._source.setObjectName("requestSource")
        layout.addWidget(self._source)
        titlebar = QHBoxLayout()
        self._title = QLabel()
        self._title.setTextFormat(Qt.PlainText)
        self._title.setObjectName("readerTitle")
        self._title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        titlebar.addWidget(self._title, 1)
        copy = self._copy_btn = QPushButton("复制内容")
        copy.setCursor(Qt.PointingHandCursor)
        copy.clicked.connect(self._copy)
        titlebar.addWidget(copy)
        layout.addLayout(titlebar)
        self._tabs = InspectorTabs()
        self._tabs.addTab("内容")
        self._tabs.addTab("字段")
        layout.addWidget(self._tabs)
        self._pages = QStackedWidget()
        self._text = QPlainTextEdit()
        self._text.setReadOnly(True)
        self._text.setUndoRedoEnabled(False)
        self._fields = FieldInspector()
        self._pages.addWidget(self._text)
        self._pages.addWidget(self._fields)
        layout.addWidget(self._pages)
        self._tabs.currentChanged.connect(self._render)
        self._split.addWidget(panel)
        self._split.setSizes([290, 700])
        self._split.setChildrenCollapsible(False)
        self._split.setStretchFactor(1, 1)
        outer.addWidget(self._split, 1)
        self._empty = QLabel("发送下一条消息后，可在这里检查模型输入。")
        self._empty.setAlignment(Qt.AlignCenter)
        self._empty.setWordWrap(True)
        outer.addWidget(self._empty, 1)
        self._split.hide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        orientation = Qt.Vertical if self.width() < 600 else Qt.Horizontal
        if self._split.orientation() != orientation:
            self._split.setOrientation(orientation)
            self._split.setSizes([160, 340] if orientation == Qt.Vertical else [290, 700])

    def set_palette(self, pal):
        fs = pal.font_px
        surface = pal.card_bg.name()
        self.setStyleSheet(
            f"#requestWorkspace {{background: {surface}; border: 1px solid {pal.q('line', 25)}; border-radius: 10px;}}"
            f"QWidget {{font-family: '{pal.font_family}'; font-size: {fs}px; color: {pal.q('text')};}}"
            "QFrame#requestHead {background: #1c2b43; border-top-left-radius: 10px; border-top-right-radius: 10px;}"
            f"QFrame#requestHead QLabel {{color: #c7d7ec; font-size: {max(11, fs - 2)}px;}}"
            f"QLabel#requestModel {{color: #f3f7ff; font-size: {fs + 5}px; font-weight: 600;}}"
            "QLabel#protocol {background: #334762; color: #dceaff; padding: 4px 9px; border-radius: 5px;}"
            f"QTreeWidget {{background: {pal.q('line', 6)}; border: none; outline: none; padding: 8px;}}"
            f"QTreeWidget::item {{height: {fs + 19}px; padding-left: 4px; border: 0;}}"
            f"QTreeWidget::item:selected {{background: {pal.q('accent', 33)}; color: {pal.q('text')}; border-radius: 4px;}}"
            f"QSplitter::handle {{background: {pal.q('line', 25)};}}" + unified_scrollbar(6)
        )
        self._model.setStyleSheet(
            f"color: #f4f7ff; font-size: {fs + 7}px; font-family: '{pal.font_family}'; font-weight: 600;"
        )
        self.findChild(QLabel, "requestMark").setStyleSheet(
            "color: #a7cbff; background: #304866; border-radius: 8px; font: bold 17px Consolas;"
        )
        self._reader.setStyleSheet(f"QWidget {{color: {pal.q('text')}; font: {fs}px '{pal.font_family}';}}")
        self._source.setStyleSheet(f"color: {pal.q('text_muted')}; font: {max(11, fs - 1)}px Consolas;")
        self._title.setStyleSheet(f"color: {pal.q('text')}; font: 600 {fs + 6}px '{pal.font_family}';")
        self._copy_btn.setStyleSheet(
            f"QPushButton {{color: {pal.q('text_secondary')}; background: {pal.q('line', 8)}; border: 1px solid {pal.q('line', 30)}; border-radius: 6px; padding: 4px 10px; font-size: {fs - 1}px;}} QPushButton:hover {{background: {pal.q('accent', 25)};}}"
        )
        self._tabs.set_palette(pal)
        self._text.setStyleSheet(
            f"QPlainTextEdit {{color: {pal.q('text')}; background: transparent; border: none; padding: 8px 1px; font: {fs + 1}px '{pal.font_family}';}}"
            + unified_scrollbar(6)
        )
        self._fields.set_palette(pal)

    def set_sample(self, sample, source_key=None):
        if sample is self._sample and source_key == self._source_key:
            return
        reset = sample is None or self._source_key != source_key
        self._source_key = source_key
        self._sample = sample
        if reset:
            self._active = self._history_item = None
            self._nav.clear()
            self._text.clear()
            self._fields.set_fields(None, "")
            self._source.clear()
            self._title.clear()
        self._empty.setVisible(sample is None)
        self._split.setVisible(sample is not None)
        if sample is None:
            self._model.setText("等待模型请求")
            self._counts.clear()
            self._protocol.clear()
            self._time.clear()
            return

        protocol, ts, body = sample
        self._model.setText(str(body.get("model") or "模型输入"))
        inputs = body.get("messages", body.get("input"))
        counts = []
        if isinstance(inputs, list):
            counts.append(f"{len(inputs)} 条输入")
        if isinstance(body.get("tools"), list):
            counts.append(f"{len(body['tools'])} 个工具")
        self._counts.setText("   ·   ".join(counts))
        self._protocol.setText(_PROTOCOLS.get(protocol, protocol))
        self._time.setText(time.strftime("%H:%M:%S", time.localtime(ts)))
        # 请求中的位置可能因上下文裁剪而移动。先保存读者看到的值，再更新目录节点。
        previous = self._active
        selection = None
        if previous is not None:
            selection = (previous.section, previous.index, previous.value, previous.protocol, previous.title)
        bar = self._nav.verticalScrollBar()
        scroll = bar.value()
        with QSignalBlocker(self._nav):
            groups = self._sync_groups(body, protocol)
            target = self._restore_entry(selection, groups, protocol) if selection else None
            if target is None:
                target = self._initial_entry(groups)
            if target is not None:
                self._nav.setCurrentItem(target)
        self._active = target
        if target is not None:
            self._source.setText(target.path)
            self._title.setText(target.title)
            if selection:
                # 仍在阅读同一值：保留正文文档和字段节点，只校正它们的路径。
                if self._tabs.currentIndex() == 1:
                    self._fields.rebase_source(target.path)
                bar.setValue(scroll)
            else:
                self._render()

    def _sync_groups(self, body, protocol):
        root = self._nav.invisibleRootItem()
        groups = {}
        for i in range(root.childCount()):
            item = root.child(i)
            if item is not self._history_item:
                groups[item.section] = item
        sections = [key for key in body if key != "model"] or (["model"] if "model" in body else [])
        for key in groups.keys() - set(sections):
            root.removeChild(groups.pop(key))
        for pos, key in enumerate(sections):
            value = body[key]
            group = groups.get(key)
            if group is None:
                group = groups[key] = QTreeWidgetItem()
                root.insertChild(pos, group)
                group.section, group.index, group.path = key, None, key
                group.limit = self.PAGE if key in ("messages", "input") else 0
                group.more = None
                group.setExpanded(bool(group.limit))
            group.protocol, group.value = protocol, value
            group.title = _SECTIONS.get(key, "模型" if key == "model" else key)
            group.setText(0, f"{group.title}    {len(value)}" if isinstance(value, list) else group.title)
            group.setChildIndicatorPolicy(
                QTreeWidgetItem.ShowIndicator
                if isinstance(value, list) and value
                else QTreeWidgetItem.DontShowIndicator
            )
            self._sync_children(group)
        return {key: groups[key] for key in sections}

    def _sync_children(self, group):
        entries = group.value if isinstance(group.value, list) else []
        count = min(group.limit, len(entries))
        loaded = group.childCount() - int(group.more is not None)
        for idx in range(loaded - 1, count - 1, -1):
            group.takeChild(idx)
        for idx in range(count):
            value = entries[idx]
            if idx < loaded:
                child = group.child(idx)
                if child.value == value and child.protocol == group.protocol:
                    continue
            else:
                child = QTreeWidgetItem()
                group.insertChild(idx, child)
            child.section, child.index, child.protocol = group.section, idx, group.protocol
            child.path, child.value = f"{group.section}[{idx}]", value
            child.title = self._entry_title(value, group.section)
            hint = ""
            if isinstance(value, dict):
                content = value.get("content")
                if isinstance(content, list) and content and isinstance(content[0], dict):
                    content = content[0].get("text")
                if isinstance(content, str) and content.strip():
                    hint = "  ·  " + content[:48].strip().replace("\n", " ")
            child.setText(0, f"{idx + 1:02d}    {child.title}{hint}")
            child.setToolTip(0, child.text(0))
        if 0 < count < len(entries) and group.more is None:
            group.more = QTreeWidgetItem(group, ["展开更多"])
        elif count == len(entries) and group.more is not None:
            group.removeChild(group.more)
            group.more = None

    def _restore_entry(self, selection, groups, protocol):
        section, index, value, original_protocol, title = selection
        group = groups.get(section)
        target = None
        if group is not None and protocol == original_protocol:
            if index is None and group.value == value:
                target = group
            elif index is not None and isinstance(group.value, list):
                entries = group.value
                if index >= len(entries) or entries[index] != value:
                    index = next((i for i, entry in enumerate(entries) if entry == value), None)
                if index is not None:
                    if index >= group.limit:
                        group.limit = (index // self.PAGE + 1) * self.PAGE
                        self._sync_children(group)
                    target = group.child(index)
        if target is not None:
            self._discard_history()
            return target
        if self._history_item is None:
            item = self._history_item = QTreeWidgetItem(self._nav, [f"历史选中项  ·  {title}"])
            item.section, item.index, item.value, item.protocol, item.title = selection
            origin = section if item.index is None else f"{section}[{item.index}]"
            item.path = f"历史请求 · {origin}"
        return self._history_item

    def _discard_history(self):
        if self._history_item is not None:
            self._nav.invisibleRootItem().removeChild(self._history_item)
            self._history_item = None

    def _initial_entry(self, groups):
        for key in ("messages", "input"):
            group = groups.get(key)
            if group is not None and isinstance(group.value, list):
                for idx in reversed(range(min(group.limit, len(group.value)))):
                    value = group.value[idx]
                    if isinstance(value, dict) and value.get("role") == "user":
                        return group.child(idx)
        first = next(iter(groups.values()), None)
        if first is not None and isinstance(first.value, list) and first.value:
            first.setExpanded(True)
            self._expand(first)
            return first.child(0)
        return first

    def _expand(self, item):
        if getattr(item, "limit", None) == 0:
            item.limit = self.PAGE
            self._sync_children(item)

    @staticmethod
    def _entry_title(value, key):
        if not isinstance(value, dict):
            return "文本" if isinstance(value, str) else "内容"
        fn = value.get("function")
        if key == "tools" or value.get("type") == "function_call":
            return str((fn.get("name") if isinstance(fn, dict) else None) or value.get("name") or "工具")
        role = value.get("role", "")
        return _ROLE.get(role) or str(value.get("type") or "内容")

    def _selected(self, item, _previous):
        if item is None:
            return
        parent = item.parent()
        if parent is not None and item is parent.more:
            start = parent.limit
            parent.limit += self.PAGE
            with QSignalBlocker(self._nav):
                self._sync_children(parent)
                child = parent.child(start)
                self._nav.setCurrentItem(child)
            self._selected(child, None)
            return
        if hasattr(item, "limit") and isinstance(item.value, list) and item.value:
            item.setExpanded(True)
            self._expand(item)
            self._nav.setCurrentItem(item.child(0))
            return
        if item is not self._history_item:
            self._discard_history()
        self._active = item
        self._source.setText(item.path)
        self._title.setText(getattr(item, "title", item.text(0)))
        self._render()

    def _render(self):
        if self._active is None:
            return
        value = self._active.value
        self._copy_btn.setText("复制字段" if self._tabs.currentIndex() == 1 else "复制内容")
        if self._tabs.currentIndex() == 1:
            fields = value if isinstance(value, dict) else {"value": value}
            self._fields.set_fields(fields, self._active.path)
            self._pages.setCurrentWidget(self._fields)
        else:
            content = value.get("content") if isinstance(value, dict) else None
            self._text.setPlainText(_readable(content if content else value))
            self._pages.setCurrentWidget(self._text)

    def _copy(self):
        if self._active is not None:
            text = self._text.toPlainText() if self._tabs.currentIndex() == 0 else _readable(self._active.value)
            QApplication.clipboard().setText(text)
