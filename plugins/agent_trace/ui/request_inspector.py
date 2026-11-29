"""发送前模型输入的目录与正文检查器。"""

from __future__ import annotations

import json

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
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

    def set_sample(self, sample):
        if sample is self._sample:
            return
        self._sample = sample
        self._active = None
        self._nav.clear()
        self._text.clear()
        self._fields.set_fields(None, "")
        self._empty.setVisible(sample is None)
        self._split.setVisible(sample is not None)
        if not sample:
            self._model.setText("等待模型请求")
            self._counts.clear()
            self._protocol.clear()
            self._time.clear()
            return
        import time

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
        focus = None
        first = None
        for key, value in body.items():
            if key == "model":
                continue
            group = QTreeWidgetItem(self._nav, [_SECTIONS.get(key, key)])
            group.path, group.value = key, value
            if isinstance(value, list) and value:
                group.setText(0, f"{group.text(0)}    {len(value)}")
                group.next_index = 0
                group.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
                if key in ("messages", "input") or first is None and key != "tools":
                    group.setExpanded(True)
                    for i in range(group.childCount()):
                        child = group.child(i)
                        obj = getattr(child, "value", None)
                        if isinstance(obj, dict) and obj.get("role") == "user":
                            focus = child
                    first = first or group.child(0)
            else:
                first = first or group
        target = focus or first or self._nav.topLevelItem(0)
        if target:
            self._nav.setCurrentItem(target)
        elif "model" in body:
            item = QTreeWidgetItem(self._nav, ["模型"])
            item.path, item.value = "model", body["model"]
            self._nav.setCurrentItem(item)

    def _expand(self, item):
        if not hasattr(item, "next_index") or item.childCount():
            return
        entries = item.value
        start = item.next_index
        for idx in range(start, min(start + self.PAGE, len(entries))):
            value = entries[idx]
            title = self._entry_title(value, item.path)
            hint = ""
            if isinstance(value, dict):
                content = value.get("content")
                if isinstance(content, list) and content and isinstance(content[0], dict):
                    content = content[0].get("text")
                if isinstance(content, str):
                    hint = "  ·  " + content[:48].strip().replace("\n", " ") if content.strip() else ""
            child = QTreeWidgetItem(item, [f"{idx + 1:02d}    {title}{hint}"])
            child.setToolTip(0, child.text(0))
            child.path, child.value, child.title = f"{item.path}[{idx}]", value, title
        if start + self.PAGE < len(entries):
            more = QTreeWidgetItem(item, ["展开更多"])
            more.path, more.value, more.next_index = item.path, entries, start + self.PAGE
            more.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)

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
        if hasattr(item, "next_index") and item.value:
            item.setExpanded(True)
            if item.childCount():
                self._nav.setCurrentItem(item.child(0))
            return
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
