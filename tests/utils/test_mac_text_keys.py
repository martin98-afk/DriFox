# -*- coding: utf-8 -*-
"""macOS 原生文本编辑键守卫单测

覆盖 Qt5 在 cocoa 上缺失/走偏的三组删除语义：
- ⌘⌫ 删到视觉行首（QTextEdit/QPlainTextEdit 原本无反应，QLineEdit 只删一个词）
- ⌘⌦ 删到视觉行尾（原本无反应）
- ⌃K 删到行尾、⌥⌦ 删下个词（QLineEdit 原本只删一个字符）

原生语义基准来自 NSTextView 实测：有选区时任何删除键只删选区；行边界按
视觉行（软换行的 layout line fragment），不是段落边界。
测试里用 ControlModifier 模拟物理 Command（Qt/macOS 默认交换 Ctrl/Meta），
守卫本身不依赖运行平台，故 Windows CI 也能跑。
"""

import sys

import pytest
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QKeyEvent
from PyQt5.QtWidgets import QLineEdit, QPlainTextEdit, QTextEdit

from plugins.qt_frontend.utils.mac_text_keys import MacTextKeysGuard, install_guard


@pytest.fixture()
def guard(qapp):
    g = MacTextKeysGuard()
    qapp.installEventFilter(g)
    yield g
    qapp.removeEventFilter(g)


def _press(qapp, widget, key, mods=Qt.NoModifier):
    event = QKeyEvent(QEvent.KeyPress, key, mods)
    qapp.sendEvent(widget, event)
    return event


def test_line_edit_cmd_backspace_deletes_to_line_start(qapp, guard):
    edit = QLineEdit()
    edit.setText("aaa bbb ccc")
    edit.setCursorPosition(7)
    _press(qapp, edit, Qt.Key_Backspace, Qt.ControlModifier)
    assert edit.text() == " ccc"
    assert edit.cursorPosition() == 0
    edit.undo()
    assert edit.text() == "aaa bbb ccc"


def test_line_edit_cmd_backspace_deletes_selection_only(qapp, guard):
    edit = QLineEdit()
    edit.setText("aaa bbb ccc")
    edit.setSelection(3, 5)
    _press(qapp, edit, Qt.Key_Backspace, Qt.ControlModifier)
    assert edit.text() == "aaaccc"


def test_line_edit_cmd_delete_deletes_to_line_end(qapp, guard):
    edit = QLineEdit()
    edit.setText("aaa bbb ccc")
    edit.setCursorPosition(7)
    _press(qapp, edit, Qt.Key_Delete, Qt.ControlModifier)
    assert edit.text() == "aaa bbb"
    assert edit.cursorPosition() == 7


def test_text_edit_cmd_backspace_stays_in_current_line(qapp, guard):
    editor = QTextEdit()
    editor.setPlainText("aaa bbb ccc\nddd eee fff")
    cursor = editor.textCursor()
    cursor.setPosition(20)
    editor.setTextCursor(cursor)
    _press(qapp, editor, Qt.Key_Backspace, Qt.ControlModifier)
    assert editor.toPlainText() == "aaa bbb ccc\nfff"
    assert editor.textCursor().position() == 12
    editor.undo()
    assert editor.toPlainText() == "aaa bbb ccc\nddd eee fff"


def test_text_edit_cmd_delete_deletes_to_line_end(qapp, guard):
    editor = QTextEdit()
    editor.setPlainText("aaa bbb ccc\nddd eee fff")
    cursor = editor.textCursor()
    cursor.setPosition(12)
    editor.setTextCursor(cursor)
    _press(qapp, editor, Qt.Key_Delete, Qt.ControlModifier)
    assert editor.toPlainText() == "aaa bbb ccc\n"


def test_plain_text_edit_ctrl_k_kills_to_line_end(qapp, guard):
    editor = QPlainTextEdit()
    editor.setPlainText("aaa bbb ccc\nddd eee fff")
    cursor = editor.textCursor()
    cursor.setPosition(20)
    editor.setTextCursor(cursor)
    _press(qapp, editor, Qt.Key_K, Qt.MetaModifier)
    assert editor.toPlainText() == "aaa bbb ccc\nddd eee "


def test_line_edit_option_delete_deletes_next_word(qapp, guard):
    edit = QLineEdit()
    edit.setText("aaa bbb ccc")
    edit.setCursorPosition(7)
    _press(qapp, edit, Qt.Key_Delete, Qt.AltModifier)
    assert edit.text() == "aaa bbb"


def test_read_only_editor_is_untouched(qapp, guard):
    editor = QTextEdit()
    editor.setReadOnly(True)
    editor.setPlainText("aaa bbb ccc")
    cursor = editor.textCursor()
    cursor.setPosition(7)
    editor.setTextCursor(cursor)
    _press(qapp, editor, Qt.Key_Backspace, Qt.ControlModifier)
    assert editor.toPlainText() == "aaa bbb ccc"


def test_plain_backspace_is_not_intercepted(qapp, guard):
    edit = QLineEdit()
    edit.setText("aaa bbb ccc")
    edit.setCursorPosition(7)
    _press(qapp, edit, Qt.Key_Backspace, Qt.NoModifier)
    assert edit.text() == "aaa bb ccc"
    assert edit.cursorPosition() == 6


def test_visual_line_not_paragraph(qapp, guard):
    """软换行时按视觉行删，不是按段落删。"""
    editor = QTextEdit()
    editor.resize(120, 200)
    editor.setPlainText("aaaa bbbb cccc dddd eeee ffff")
    editor.show()
    qapp.processEvents()
    try:
        block = editor.document().firstBlock()
        layout = block.layout()
        if layout is None or layout.lineCount() < 2:
            pytest.skip("offscreen 布局未产生软换行")
        second = layout.lineAt(1)
        line_start = block.position() + second.textStart()
        pos = line_start + 1
        cursor = editor.textCursor()
        cursor.setPosition(pos)
        editor.setTextCursor(cursor)
        _press(qapp, editor, Qt.Key_Backspace, Qt.ControlModifier)
        text = editor.toPlainText()
        assert text == "aaaa bbbb cccc dddd eeee ffff"[:line_start] + "aaaa bbbb cccc dddd eeee ffff"[pos:]
    finally:
        editor.close()


def test_install_guard_idempotent_and_platform_gated(qapp, monkeypatch):
    from plugins.qt_frontend.utils.ui_event_guard import _EventGuards

    # 使用真实的共享路由，测试结束让 Qt 和 monkeypatch 恢复原有的应用守卫。
    router = _EventGuards(qapp)
    monkeypatch.setattr(qapp, "_drifox_event_guards", router, raising=False)
    monkeypatch.delattr(qapp, "_drifox_mac_text_keys_guard", raising=False)
    qapp.installEventFilter(router)
    try:
        monkeypatch.setattr(sys, "platform", "win32")
        assert install_guard(qapp) is None
        assert not router.handlers
        monkeypatch.setattr(sys, "platform", "darwin")
        first = install_guard(qapp)
        assert first is not None and install_guard(qapp) is first
        assert router.handlers == {QEvent.KeyPress: first.eventFilter}
        edit = QLineEdit("abc def")
        _press(qapp, edit, Qt.Key_Backspace, Qt.ControlModifier)
        assert not edit.text()
    finally:
        qapp.removeEventFilter(router)
        router.deleteLater()
        if installed := getattr(qapp, "_drifox_mac_text_keys_guard", None):
            delattr(qapp, "_drifox_mac_text_keys_guard")
            installed.deleteLater()


def test_list_cmd_backspace_forwards_delete(qapp, guard):
    """列表/树：⌘⌫ 转成 Delete，复用控件（或其父控件）已有的删除逻辑。"""
    from PyQt5.QtWidgets import QListWidget, QVBoxLayout, QWidget

    class _Host(QWidget):
        def __init__(self):
            super().__init__()
            self.seen = []
            layout = QVBoxLayout(self)
            self.list = QListWidget(self)
            layout.addWidget(self.list)

        def keyPressEvent(self, event):
            self.seen.append(event.key())
            super().keyPressEvent(event)

    host = _Host()
    host.list.addItems(["a", "b"])
    host.list.setCurrentRow(0)
    host.list.setFocus()
    _press(qapp, host.list, Qt.Key_Backspace, Qt.ControlModifier)
    assert host.seen == [Qt.Key_Delete]


def test_plain_list_backspace_not_forwarded(qapp, guard):
    from PyQt5.QtWidgets import QListWidget

    widget = QListWidget()
    widget.addItems(["a"])
    widget.setCurrentRow(0)
    _press(qapp, widget, Qt.Key_Backspace, Qt.NoModifier)
    # 裸 ⌫ 不转发，列表内容不变
    assert widget.count() == 1
