"""欢迎页与助手中心写入草稿，使用真实输入框和插件能力池。"""

import sys
from importlib import import_module
from pathlib import Path

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QPushButton

pytestmark = pytest.mark.ui


@pytest.fixture
def assistant(ui_app, qtbot):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    chat._create_new_session()
    registry = UIPluginRegistry.get_instance()
    owner = "assistant_hub"
    loaded = registry.is_loaded(owner)
    assert registry.ensure_plugin_loaded(owner, Path(__file__).resolve().parents[2] / "plugins" / owner)
    chat.input_area.clear()
    try:
        yield registry, chat
    finally:
        chat.input_area.clear()
        if not loaded:
            registry.unload_plugin(owner)


def test_restored_command_never_selects_first_completion(assistant, qtbot):
    _, chat = assistant
    area = chat.input_area
    queries = []
    area.slashTriggered.connect(queries.append)
    try:
        area.insertPlainText("/")
        area.setPlainText("/assistant-creator 创建助手\n请先询问我的需求")
        qtbot.wait(80)
        assert not queries and not area._slash_throttle_timer.isActive()
        area.clear()
        qtbot.keyClicks(area, "/")
        qtbot.waitUntil(lambda: queries == [""])
        qtbot.keyClick(area, Qt.Key_Escape)
    finally:
        area.slashTriggered.disconnect(queries.append)


def test_assistant_prompt_preserves_drafts(assistant, qtbot, monkeypatch):
    registry, chat = assistant
    area = chat.input_area
    ctx = {"window_id": chat._window_id, "main_widget": chat}

    def trigger(action="new", content=""):
        assert registry.dispatch_welcome_action("assistant-hub-" + action, content, ctx)

    trigger()
    qtbot.wait(100)
    prompt = area.toPlainText()
    assert prompt.startswith("/assistant-creator ") and area.textCursor().atEnd()
    assert not area._slash_throttle_timer.isActive()
    assert not getattr(chat, "_command_card", None) or not chat._command_card.is_card_visible
    area.undo()
    assert area.document().isEmpty()
    draft = "周末的计划 🦊"
    area.insertPlainText(draft)
    card = sys.modules["ui_plugin_assistant_hub.assistant_card"]
    monkeypatch.setattr(card, "_confirm_dialog", lambda *args, **kwargs: False)
    trigger()
    assert area.toPlainText() == draft

    def change_draft(*args, **kwargs):
        area.insertPlainText("！")
        return True

    monkeypatch.setattr(card, "_confirm_dialog", change_draft)
    trigger()
    assert area.toPlainText() == draft + "！"
    monkeypatch.setattr(card, "_confirm_dialog", lambda *args, **kwargs: True)
    for action, content, first in [
        ("new", "", prompt),
        ("organize", "test|memory", "请整理我的全局记忆"),
        ("organize", "test|experience", "请整理我的经验库"),
    ]:
        trigger(action, content)
        assert area.toPlainText().startswith(first)
        area.undo()
        assert area.toPlainText() == draft + "！"
    assert not chat._is_streaming


@pytest.mark.parametrize("inline", [False, True])
def test_undo_keeps_dropped_files_and_inline_mentions(assistant, tmp_path, monkeypatch, inline):
    registry, chat = assistant
    area = chat.input_area
    path = tmp_path / "文件.txt"
    path.touch()
    area.insertPlainText("先保留这段 🦊")
    if inline:
        area.insert_file_mention(str(path))
    chat._on_files_dropped([str(path)])
    original = area.toPlainText()
    # 助手卡在首次触发动作时才导入。只提前加载要替换确认框的模块。
    card = import_module("ui_plugin_assistant_hub.assistant_card")
    monkeypatch.setattr(card, "_confirm_dialog", lambda *args, **kwargs: True)
    try:
        assert registry.dispatch_welcome_action("assistant-hub-new", "", {"window_id": chat._window_id})
        assert area.toPlainText().startswith("/assistant-creator ")
        assert chat._attachments == [str(path)]
        area.undo()
        assert area.toPlainText() == original
        assert chat._attachments == [str(path)]
    finally:
        chat._clear_attachments()


def test_subagent_editor_validation_and_save(assistant, qtbot, ui_app):
    registry, _ = assistant
    registry.toggle_floating_card("assistant_hub")
    card = registry.get_floating_card_widget("assistant_hub")
    try:
        card._pivot.items["subagents"].click()
        assert card._page_stack.currentWidget().isAncestorOf(card._subagent_page)
        page = sys.modules["ui_plugin_assistant_hub.subagent_page"]
        store, core = page._store()
        dlg = page._Editor(store, core, parent=ui_app["tm"])
        qtbot.addWidget(dlg)
        dlg.show()
        save = next(b for b in dlg.findChildren(QPushButton) if b.text() == "保存")
        assert dlg.cb_persona.currentText() == "纯净助手"
        assert dlg.cb_persona.currentData() == "none"
        for field, value in [(dlg.ed_name, "校对员"), (dlg.ed_desc, "检查错别字和标点"), (dlg.ed_steps, "8")]:
            if field is dlg.ed_steps:
                field.setText("0")
            qtbot.mouseClick(save, Qt.LeftButton)
            assert dlg._err.isVisible() and dlg.window().focusWidget() is field
            field.setText(value)
        with qtbot.waitSignal(dlg.saved, timeout=1500):
            qtbot.mouseClick(save, Qt.LeftButton)
        item = next(sa for sa in store.list() if sa.name == "校对员")
        assert item.yuan == "none" and item.steps == 8
        store.delete(item.id)
    finally:
        registry.hide_floating_card_globally("assistant_hub")


def test_subagent_list_scrolls_below_fixed_actions(assistant, qtbot):
    registry, _ = assistant
    registry.toggle_floating_card("assistant_hub")
    card = registry.get_floating_card_widget("assistant_hub")
    store, _ = sys.modules["ui_plugin_assistant_hub.subagent_page"]._store()
    created = []
    try:
        for i in range(12):
            created.append(store.create(name=f"清单测试 {i}", description="整理文档并检查标点"))
        card._pivot.items["subagents"].click()
        page = card._subagent_page
        scroll = page._scroll
        bar = scroll.verticalScrollBar()
        qtbot.waitUntil(lambda: scroll.isVisible() and bar.maximum() > 0)
        assert scroll.height() > card.height() // 2
        top = page.btn_new.mapTo(card, page.btn_new.rect().center())
        last = page.list_box.itemAt(page.list_box.count() - 1).widget()
        bar.setValue(bar.maximum())
        qtbot.waitUntil(lambda: last.visibleRegion().boundingRect().height() == last.height())
        assert last.height() >= last.minimumSizeHint().height()
        assert page.btn_new.mapTo(card, page.btn_new.rect().center()) == top
    finally:
        for item in created:
            store.delete(item.id)
        registry.hide_floating_card_globally("assistant_hub")
