"""分享弹窗选区、预览与导出范围。"""

import json
from unittest.mock import Mock

import pytest
from PyQt5.QtCore import Qt

from plugins.qt_frontend.widgets.cards.floating import share_card as ui


def test_full_markdown_preserves_sections_and_metadata():
    messages = [
        {"role": "user", "content": "问题", "timestamp": "2026-12-10 09:00:00"},
        {"role": "tool", "name": "search", "content": "结果"},
    ]
    text = ui._export_markdown(messages, {"title": "标题", "project": "DriFox", "message_count": 1})
    assert text == (
        "# 对话分享 — 标题\n\n> 项目：DriFox　共 1 轮\n\n"
        "## 👤 User   — 12-10 09:00\n\n问题\n\n---\n\n## 🔧 Tool: search\n\n结果\n\n---"
    )
    assert ui._export_markdown(messages).startswith("# 对话分享 — 问题\n\n## 👤 User")


@pytest.fixture
def dialog(qtbot):
    card = ui.ShareCardContent()
    qtbot.addWidget(card)
    card.resize(800, 720)
    card._show_info = Mock()
    card.set_messages(
        {
            "title": "不应带出未选标题",
            "project": "未选项目",
            "messages": [
                {"role": "user", "content": "内部路径", "_hook_event": "SessionStart"},
                {"role": "user", "content": "收到提醒", "_hook_event": "SessionSend", "_turn_id": "reminder"},
                {"role": "user", "content": "内部指令", "_hook_injected": True, "_turn_id": "hidden"},
                {"role": "assistant", "content": "确认收到"},
                {"role": "user", "content": "第二个问题"},
                {
                    "role": "assistant",
                    "content": [
                        {"type": "reasoning", "content": "思考详情"},
                        {"type": "text", "text": "所选回答"},
                    ],
                },
                {"role": "tool", "content": "工具详情"},
                {"role": "system", "content": "系统消息"},
                {"role": "user", "content": "最后一问"},
                {"role": "assistant", "content": "最后回答"},
            ],
        }
    )
    card.show()
    return card


@pytest.mark.parametrize("fmt", ["markdown", "html"])
def test_subset_and_details(dialog, qtbot, fmt):
    card = dialog
    assert card._selected() == [0, 1, 2]
    all_text = card._render(card._snapshot(fmt), fmt)
    assert "收到提醒" in all_text and "确认收到" in all_text
    assert "内部路径" not in all_text and "内部指令" not in all_text
    card._all.click()
    assert not card._selected() and not card._upload_btn.isEnabled() and not card._copy_btn.isEnabled()
    rect = card._list.visualRect(card._model.index(1))
    qtbot.mouseClick(card._list.viewport(), Qt.LeftButton, pos=rect.center())
    assert card._selected() == [1] and card._all.checkState() == Qt.PartiallyChecked
    record = card._snapshot(fmt)
    text = card._render(record, fmt)
    assert "第二个问题" in text and "所选回答" in text
    assert not any(
        term in text for term in ("内部路径", "收到提醒", "最后一问", "思考详情", "工具详情", "未选", "系统消息")
    )
    card._details.click()
    card._preview_toggle.click()
    text = card._render(card._snapshot(fmt), fmt)
    assert "工具详情" in text and "思考详情" in text and "系统消息" not in text
    preview = card._preview_content.toPlainText()
    assert "工具详情" in preview and "所选回答" in preview and "最后回答" not in preview
    assert not card._details.isEnabled() and not card._all.isEnabled()
    card._preview_toggle.click()
    card._all.click()
    assert card._selected() == [0, 1, 2]
    card._last.click()
    assert card._selected() == [2]
    full = json.loads(card._render(card._snapshot("json"), "json"))
    assert full == card._record


def test_preview_is_incremental_and_preserves_selection(dialog, qtbot):
    messages = [{"role": "user", "content": str(i) + "答" * 800} for i in range(120)]
    dialog.set_messages({"messages": messages})
    dialog._list.scrollToBottom()
    bar = dialog._list.verticalScrollBar()
    assert bar.value() > 0
    dialog._preview_toggle.click()
    preview = dialog._preview_content
    assert len(preview.toPlainText()) < 9000
    scroll = preview.verticalScrollBar()
    for _ in range(24):
        scroll.setValue(scroll.maximum())
        if "119答" in preview.toPlainText():
            break
    assert "119答" in preview.toPlainText()
    dialog._preview_toggle.click()
    assert bar.value() == bar.maximum() and len(dialog._selected()) == 120


def test_preview_keeps_snapshot_and_stale_selection_never_publishes(dialog, monkeypatch):
    record = dict(dialog._record)
    dialog.set_record_provider(lambda: record)
    dialog._last.click()
    dialog._preview_toggle.click()
    record["messages"] = [*record["messages"], {"role": "user", "content": "新消息"}]
    assert "新消息" not in dialog._render(dialog._snapshot("html"), "html")
    dialog._preview_toggle.click()
    worker = Mock()
    monkeypatch.setattr(ui, "_EdgeOneDeployThread", worker)
    dialog._upload_btn.click()
    worker.assert_not_called()
    assert not dialog._selected()
    assert "重新选择" in dialog._show_info.call_args.args[0]


def test_export_menu_separates_full_archive(dialog, monkeypatch):
    clipboard = Mock()
    monkeypatch.setattr(ui.QApplication, "clipboard", lambda: clipboard)
    dialog._last.click()

    def select(menu, pos):
        items = {a.text(): a for a in menu.actions()}
        assert not items["完整会话 · 含内部上下文"].isEnabled()
        items["复制 HTML 源码"].trigger()
        html = clipboard.setText.call_args.args[0]
        assert "最后一问" in html and "收到提醒" not in html
        items["复制完整 JSON"].trigger()
        assert json.loads(clipboard.setText.call_args.args[0]) == dialog._record

    monkeypatch.setattr(ui.ActionMenu, "exec_once", select)
    dialog._save_btn.click()


def test_extension_added_before_replacement_confirmation(qtbot, monkeypatch, tmp_path):
    from PyQt5.QtWidgets import QMessageBox

    card = ui.ShareCardContent()
    qtbot.addWidget(card)
    card.set_messages({"messages": [{"role": "user", "content": "示例"}]})
    dest = tmp_path / "对话"
    monkeypatch.setattr(ui.QFileDialog, "getSaveFileName", lambda *_: (str(dest), ""))
    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(ui, "_session_export_notice", Mock())
    reveal = Mock()
    monkeypatch.setattr(ui.subprocess, "Popen", reveal)
    monkeypatch.setattr(ui.sys, "platform", "darwin")
    card._on_save_file()
    target = dest.with_suffix(".md")
    assert "示例" in target.read_text()
    reveal.assert_called_once_with(["open", "-R", str(target)])
    cancel = Mock(return_value=QMessageBox.No)
    monkeypatch.setattr(QMessageBox, "question", cancel)
    card.set_messages({"messages": [{"role": "user", "content": "新对话"}]})
    card._on_save_file()
    cancel.assert_called_once()
    assert "示例" in target.read_text() and not dest.exists()


def test_save_cancelled_if_dialog_switched_sessions(dialog, monkeypatch, tmp_path):
    destination = tmp_path / "example.md"

    def choose_path(*_):
        dialog.set_messages({"session_id": "new", "messages": [{"role": "user", "content": "新对话"}]})
        return str(destination), ""

    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(ui.QFileDialog, "getSaveFileName", choose_path)
    monkeypatch.setattr(ui.subprocess, "Popen", Mock())
    dialog._on_save_file()
    assert not destination.exists()
    assert "重新保存" in dialog._show_info.call_args.args[0]


def test_narrow_controls_and_long_title(dialog, qtbot):
    dialog.set_messages({"title": "很长的标题" * 50, "messages": [{"role": "user", "content": "正文"}] * 8})
    dialog.resize(360, 440)
    qtbot.waitUntil(lambda: dialog.widget.width() < 350)
    for button in (dialog._all, dialog._last, dialog._preview_toggle, dialog._upload_btn, dialog._save_btn):
        assert dialog.widget.rect().contains(button.geometry())
        assert button.width() >= button.sizeHint().width()
    assert dialog._list.height() >= dialog._list.sizeHintForRow(0)
    assert dialog._all.geometry().right() < dialog._last.geometry().left()
    assert dialog._last.geometry().right() < dialog._preview_toggle.geometry().left()
