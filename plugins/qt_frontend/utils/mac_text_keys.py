# -*- coding: utf-8 -*-
"""macOS 原生文本编辑键：⌘⌫ 删到行首、⌘⌦ 删到行尾、⌃K 删到行尾、⌥⌦ 删下个词
## 症状
mac 上大量输入框按 ⌘⌫ 没反应（QTextEdit/QPlainTextEdit），或只删一个词
（QLineEdit），用户只能退回 Windows 习惯逐字按 ⌫；⌘⌦ 同样无响应。
## 根因
Qt/macOS 默认把 Command 映射为 ``Qt::ControlModifier``（物理 Control →
MetaModifier）。Qt5 的标准键表没有「删到行首/行尾」这两个动作
（无 DeleteStartOfLine），``QTextEdit``/``QPlainTextEdit`` 对
Control+Backspace 直接忽略；``QLineEdit`` 把它当成 Windows 的
Ctrl+Backspace（DeleteStartOfWord）只删一个词。这些都是 Qt 跨平台
默认键表的遗留，与 macOS 原生 NSTextView 语义不符。
## 修法
应用级事件过滤器（仅 macOS 安装），在控件拿到按键之前按 NSTextView 语义
处理（原生语义实测：有选区时任何删除键都只删选区；行边界按**视觉行**，
软换行以 layout 行 fragment 为准，不是段落边界）：
- ⌘⌫：有选区删选区，否则删到当前视觉行首
- ⌘⌦：删到当前视觉行尾
- ⌃K ：删到当前视觉行尾（Cocoa 的 deleteToEndOfLine）
- ⌥⌦：删到下一个词尾（QLineEdit 缺失；文本域 Qt 已正确处理）
只处理可编辑的 ``QLineEdit`` / ``QTextEdit`` / ``QPlainTextEdit``（含子类，
覆盖界面控件与插件内的输入框）。其余按键与平台一律不拦截。
"""

import sys

from PyQt5.QtCore import QEvent, QObject, Qt, QTextBoundaryFinder
from PyQt5.QtGui import QKeyEvent, QTextCursor
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QLineEdit,
    QPlainTextEdit,
    QTextEdit,
)

from .ui_event_guard import install_event_guard

# 文本控件（含子类）：按 NSTextView 语义自行处理
_TEXT_EDITORS = (QLineEdit, QTextEdit, QPlainTextEdit)

# 判定组合键时忽略小键盘等无关修饰位
_MODIFIER_MASK = Qt.ShiftModifier | Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier


def _command_modifier():
    """物理 Command 在 Qt 里的修饰位。

    Qt/macOS 默认交换 Ctrl 与 Meta（``AA_MacDontSwapCtrlAndMeta`` 未设）。
    若应用显式关闭交换，Command 落在 MetaModifier。
    """
    if QApplication.testAttribute(Qt.AA_MacDontSwapCtrlAndMeta):
        return Qt.MetaModifier
    return Qt.ControlModifier


def _control_modifier():
    """物理 Control 在 Qt 里的修饰位（与 Command 相反）。"""
    return Qt.MetaModifier if _command_modifier() == Qt.ControlModifier else Qt.ControlModifier


def _cursor_pos(widget):
    return widget.cursorPosition() if isinstance(widget, QLineEdit) else widget.textCursor().position()


def _visual_line_bounds(widget, pos):
    """返回 pos 所在**视觉行**的 [start, end)。

    Qt 的 ``QTextCursor.StartOfLine`` 是段落边界，软换行时与原生行为不符；
    这里按 block layout 的 line fragment 计算。
    """
    if isinstance(widget, QLineEdit):
        return 0, len(widget.text())
    block = widget.document().findBlock(pos)
    line_start = block.position()
    line_end = block.position() + block.length() - 1  # 不含段落分隔符
    layout = block.layout()
    if layout is not None and layout.lineCount() > 0:
        line = layout.lineForTextPosition(max(0, pos - block.position()))
        if line.isValid():
            line_start = block.position() + line.textStart()
            line_end = line_start + line.textLength()
    return line_start, line_end


def _selection(widget):
    """当前选区 (start, end)；无选区返回 None。"""
    if isinstance(widget, QLineEdit):
        if not widget.hasSelectedText():
            return None
        start = widget.selectionStart()
        return start, start + len(widget.selectedText())
    cursor = widget.textCursor()
    if not cursor.hasSelection():
        return None
    return cursor.selectionStart(), cursor.selectionEnd()


def _remove_range(widget, start, end):
    """删除 [start, end)，保持单步 undo。"""
    if end <= start:
        return
    if isinstance(widget, QLineEdit):
        widget.setSelection(start, end - start)
        widget.del_()
        return
    cursor = widget.textCursor()
    cursor.beginEditBlock()
    cursor.setPosition(start)
    cursor.setPosition(end, QTextCursor.KeepAnchor)
    cursor.removeSelectedText()
    cursor.endEditBlock()
    widget.setTextCursor(cursor)


def _next_word_end(text, pos):
    """pos 之后下一个词尾（跳过词间空白），用 Unicode 词边界。"""
    finder = QTextBoundaryFinder(QTextBoundaryFinder.Word, text)
    finder.setPosition(pos)
    end = finder.toNextBoundary()
    if end < 0:
        return len(text)
    # 起点在空白段：继续跨过空白，把后面的词一起删掉（Cocoa deleteWordForward）
    while 0 < end < len(text) and text[end - 1].isspace():
        finder.setPosition(end)
        nxt = finder.toNextBoundary()
        if nxt < 0:
            return len(text)
        end = nxt
    return end


class MacTextKeysGuard(QObject):
    def eventFilter(self, obj, event):
        if event.type() != QEvent.KeyPress:
            return False
        key = event.key()
        if key not in (Qt.Key_Backspace, Qt.Key_Delete, Qt.Key_K):
            return False
        mods = event.modifiers() & _MODIFIER_MASK
        if not mods:
            return False
        if (
            isinstance(obj, QAbstractItemView)
            and mods == _command_modifier()
            and key == Qt.Key_Backspace
        ):
            # 列表/树/表格：⌘⌫ 转发成 Delete，复用控件（或其父控件）已有的
            # 删除逻辑（模型列表、文件树等）。没有 Delete 处理的列表自然
            # 无变化，不在这里凭空发明删除语义。
            event.accept()
            QApplication.sendEvent(
                obj, QKeyEvent(QEvent.KeyPress, Qt.Key_Delete, Qt.NoModifier)
            )
            return True
        if not isinstance(obj, _TEXT_EDITORS):
            return False
        if obj.isReadOnly():
            return False
        selection = _selection(obj)
        if mods == _command_modifier() and key in (Qt.Key_Backspace, Qt.Key_Delete):
            if selection:
                _remove_range(obj, *selection)
            else:
                pos = _cursor_pos(obj)
                start, end = _visual_line_bounds(obj, pos)
                if key == Qt.Key_Backspace:
                    _remove_range(obj, start, pos)
                else:
                    _remove_range(obj, pos, end)
            event.accept()
            return True
        if mods == _control_modifier() and key == Qt.Key_K:
            if selection:
                _remove_range(obj, *selection)
            else:
                pos = _cursor_pos(obj)
                _, end = _visual_line_bounds(obj, pos)
                _remove_range(obj, pos, end)
            event.accept()
            return True
        if mods == Qt.AltModifier and key == Qt.Key_Delete and isinstance(obj, QLineEdit):
            if selection:
                _remove_range(obj, *selection)
            else:
                pos = obj.cursorPosition()
                _remove_range(obj, pos, _next_word_end(obj.text(), pos))
            event.accept()
            return True
        return False


def install_guard(app=None):
    """安装守卫；仅 macOS 生效，重复安装幂等。"""
    app = app or QApplication.instance()
    if app is None or sys.platform != "darwin":
        return None
    existing = getattr(app, "_drifox_mac_text_keys_guard", None)
    if existing is not None:
        return existing
    guard = MacTextKeysGuard(app)
    install_event_guard(app, QEvent.KeyPress, guard)
    app._drifox_mac_text_keys_guard = guard  # 挂引用，防 GC 后过滤器失效
    return guard
