# -*- coding: utf-8 -*-
"""消息卡片「引用到对话框」回归测试。

覆盖：
- SendableTextEdit.insert_quote 的引用块格式（逐行 ``> `` 前缀、空行、末尾空行）
- 空白内容不写入
- 已有草稿时以空行分隔追加到末尾，光标落在引用块之后
- 卡片 actionRequested("quote") 经 main_widget._on_code_action 落到输入框
"""
from types import SimpleNamespace

import pytest
from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit


@pytest.fixture()
def editor(qapp):
    ed = SendableTextEdit()
    yield ed
    ed.deleteLater()


def test_insert_quote_formats_markdown_block(editor):
    assert editor.insert_quote("第一行\n\n第三行") is True
    assert editor.toPlainText() == "> 第一行\n>\n> 第三行\n\n"


def test_insert_quote_skips_blank_text(editor):
    assert editor.insert_quote("   \n\n") is False
    assert editor.toPlainText() == ""


def test_insert_quote_appends_after_draft(editor):
    """引用不打断草稿：空行分隔追加到末尾，光标留在引用块之后继续提问。"""
    editor.setPlainText("问题草稿")
    assert editor.insert_quote("引用内容") is True
    assert editor.toPlainText() == "问题草稿\n\n> 引用内容\n\n"
    assert editor.textCursor().atEnd()


def test_insert_quote_ignores_cursor_position(editor):
    """光标停在草稿中间时仍追加到末尾，避免把引用插进句子内部。"""
    editor.setPlainText("前半句\n后半句")
    cursor = editor.textCursor()
    cursor.setPosition(2)
    editor.setTextCursor(cursor)
    assert editor.insert_quote("引用") is True
    assert editor.toPlainText() == "前半句\n后半句\n\n> 引用\n\n"


def test_quote_action_reaches_input_area(qapp):
    """卡片右键「引用到对话框」→ _on_code_action("quote") → 输入框引用块。"""
    import plugins.qt_frontend.main_widget as mw

    inst = mw.OpenAIChatToolWindow.__new__(mw.OpenAIChatToolWindow)
    inst.input_area = SendableTextEdit()
    try:
        mw.OpenAIChatToolWindow._on_code_action(inst, "被引用的回复", "quote")
        assert inst.input_area.toPlainText() == "> 被引用的回复\n\n"
    finally:
        inst.input_area.deleteLater()


# ── 卡片右键菜单接线（mock QMenu，不创建 WebEngine）─────────────────


class _FakeSignal:
    def __init__(self):
        self._slots = []

    def connect(self, slot, *args):
        self._slots.append(slot)


class _FakeAction:
    def __init__(self, label):
        self.label = label
        self.enabled = True
        self.triggered = _FakeSignal()

    def setEnabled(self, enabled):
        self.enabled = bool(enabled)


class _FakeMenu:
    def __init__(self, parent=None):
        self.actions = []
        self.aboutToHide = _FakeSignal()

    def setStyleSheet(self, _):
        pass

    def addAction(self, *args):
        action = _FakeAction(args[-1])
        self.actions.append(action)
        return action

    def addSeparator(self):
        pass

    def popup(self, _pos):
        pass

    def close(self):
        pass

    def deleteLater(self):
        pass


class _FakeViewer:
    def __init__(self, role, selected="", full_text="全文"):
        self._role = role
        self._selected = selected
        self._full_text = full_text
        self.emitted = []
        self.codeActionRequested = SimpleNamespace(
            emit=lambda text, action: self.emitted.append((text, action))
        )

    def page(self):
        return type("_Page", (), {"selectedText": lambda _self: self._selected})()

    def get_plain_text(self):
        return self._full_text

    def _card_role(self):
        return self._role

    def _resolve_window_id(self):
        return None

    def parent(self):
        return None

    def _copy_to_clipboard(self, copy_selection=True):
        pass

    def _export_message(self):
        pass

    def _inject_plugin_context_actions(self, menu, context):
        pass

    def mapToGlobal(self, pos):
        return pos


def _open_card_menu(monkeypatch, viewer):
    from plugins.qt_frontend.widgets import card_viewers

    menu = _FakeMenu()
    monkeypatch.setattr(card_viewers, "ActionMenu", lambda _parent: menu)
    card_viewers.CodeWebViewer._show_context_menu(viewer, None)
    return menu


def _quote_action(menu):
    for action in menu.actions:
        if "引用" in action.label:
            return action
    return None


def test_menu_quote_prefers_selection(qapp, monkeypatch):
    viewer = _FakeViewer("assistant", selected="选中的段落\u2029第二行")
    menu = _open_card_menu(monkeypatch, viewer)
    action = _quote_action(menu)
    assert action is not None
    assert action.label == "引用选中内容到对话框"
    action.triggered._slots[0](False)
    assert viewer.emitted == [("选中的段落\n第二行", "quote")]


def test_menu_quote_falls_back_to_full_text(qapp, monkeypatch):
    viewer = _FakeViewer("assistant", full_text="整条回复")
    menu = _open_card_menu(monkeypatch, viewer)
    action = _quote_action(menu)
    assert action.label == "引用整条回复到对话框"
    action.triggered._slots[0](False)
    assert viewer.emitted == [("整条回复", "quote")]


def test_menu_quote_hidden_for_welcome_card(qapp, monkeypatch):
    viewer = _FakeViewer("welcome", full_text="欢迎页")
    menu = _open_card_menu(monkeypatch, viewer)
    assert _quote_action(menu) is None


def test_menu_quote_disabled_when_empty(qapp, monkeypatch):
    viewer = _FakeViewer("assistant", full_text="   ")
    menu = _open_card_menu(monkeypatch, viewer)
    action = _quote_action(menu)
    assert action is not None and action.enabled is False


@pytest.mark.parametrize(
    ("selection", "expected"),
    [("    first()\u2029    second()  ", "    first()\n    second()  "), ("", "整条回复")],
    ids=["indented-selection", "whole-reply"],
)
def test_context_menu_copy_uses_selection_at_open(qtbot, selection, expected):
    from PyQt5.QtCore import QPoint
    from PyQt5.QtWidgets import QApplication

    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

    view = CodeWebViewer()
    qtbot.addWidget(view)
    view._markdown_text = "整条回复"
    view.page()._selected_text = selection
    view._show_context_menu(QPoint(0, 0))
    menu = view._current_context_menu
    try:
        view.page()._selected_text = "菜单打开之后的选区"
        next(action for action in menu.actions() if action.text() == "复制").trigger()
        assert QApplication.clipboard().text() == expected
    finally:
        menu.close()
        view.shutdownRenderer()
