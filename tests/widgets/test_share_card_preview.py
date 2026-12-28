"""预览只取首段，完整导出保留格式。检查切换中间帧和关闭动效。"""

import json

import pytest

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.cards.floating import share_card as ui


@pytest.mark.parametrize("size", [0, 399, 400, 401, 5000])
def test_preview_boundary(size):
    text = "你" * size
    assert ui._preview_prefix([text[:196], text[196:400], text[400:]]) == text[:400] + ("…" if size > 400 else "")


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


@pytest.mark.parametrize("fmt", ["json", "markdown"])
def test_preview_reads_only_what_it_displays(qtbot, fmt):
    class Tail(dict):
        def get(self, *args, **kwargs):
            raise AssertionError("预览越过可见片段")

        def items(self):
            raise AssertionError("JSON 预览触及末条")

    card = ui.ShareCardContent()
    qtbot.addWidget(card)
    messages = [{"role": "user", "content": "问题与答案" * 250}, Tail(role="tool", content="尾部")]
    record = {"title": "摘要", "messages": messages}
    card.set_messages(record)
    card._select_format(fmt)
    card._preview_toggle.click()
    messages[1] = dict(messages[1])
    full = card._get_export_text()
    assert "尾部" in full and card._preview_content.text() == full[:400] + "…"
    if fmt == "json":
        assert json.loads(full) == record


def test_format_switch_retargets_and_respects_motion(qapp, qtbot, monkeypatch):
    card = ui.ShareCardContent()
    qtbot.addWidget(card)
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    card.resize(460, 300)
    buttons = card._format_btns
    control = card._format_indicator
    card._select_format("json")
    card.show()
    qapp.processEvents()
    assert control.indicator.geometry() == buttons["json"].geometry()
    buttons["html"].click()
    assert control.running
    control._anim.setCurrentTime(control._anim.duration() // 3)
    middle = control.indicator.geometry()
    assert buttons["json"].x() < middle.x() < buttons["html"].x()
    buttons["markdown"].click()
    assert control.indicator.geometry() == middle
    card.hide()
    assert not control.running
    card.resize(530, 320)
    card.show()
    qtbot.waitUntil(lambda: control.indicator.geometry() == buttons["markdown"].geometry())
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    buttons["html"].click()
    assert not control.running and control.indicator.geometry() == buttons["html"].geometry()
    assert buttons["html"].isChecked() and card._upload_btn.isVisible()


def test_new_format_starts_at_top_and_same_content_preserves_position(qapp, qtbot):
    card = ui.ShareCardContent()
    qtbot.addWidget(card)
    card.set_messages({"messages": [{"role": "user", "content": "内容"}] * 40})
    card._preview_toggle.click()
    card.resize(460, 315)
    card.show()
    bar = card._preview_area.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 0)
    bar.setValue(bar.maximum())
    card._format_btns["json"].click()
    assert bar.value() == bar.maximum() > 0
    card._format_btns["markdown"].click()
    qapp.processEvents()
    assert bar.value() == 0 and bar.maximum() > 0


def test_hidden_notifications_excluded_from_share_but_retained_in_backup(qtbot):
    messages = [
        {"role": "user", "content": "内部路径", "_hook_event": "SessionStart"},
        {"role": "user", "content": "收到提醒", "_hook_event": "SessionSend", "_turn_id": "reminder"},
        {"role": "user", "content": "内部指令", "_hook_injected": True, "_turn_id": "hidden"},
        {"role": "assistant", "content": "确认收到"},
    ]
    card = ui.ShareCardContent()
    qtbot.addWidget(card)
    card.set_messages({"messages": messages})
    assert card._title.text() == "收到提醒"
    card._preview_toggle.setChecked(True)
    for fmt in ("markdown", "html"):
        card._select_format(fmt)
        preview = card._preview_content.text()
        text = card._get_export_text()
        assert "收到提醒" in preview and "内部路径" not in preview
        assert "内部路径" not in text and "内部指令" not in text
        assert "收到提醒" in text and "确认收到" in text
    card._select_format("json")
    assert json.loads(card._get_export_text())["messages"] == messages


def test_extension_added_before_replacement_confirmation(qtbot, monkeypatch, tmp_path):
    from unittest.mock import Mock

    from PyQt5.QtWidgets import QMessageBox

    card = ui.ShareCardContent()
    qtbot.addWidget(card)
    card.set_messages({"messages": [{"role": "user", "content": "示例"}]})
    card._select_format("markdown")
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
