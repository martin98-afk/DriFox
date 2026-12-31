"""用真实输入框覆盖一次补全、一次撤销和同步发出的信号。"""

from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QFocusEvent, QTextCursor
from PyQt5.QtWidgets import QGraphicsDropShadowEffect, QWidget

from plugins.qt_frontend import dependencies
from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit
from plugins.session_backend.core.commands.command_manager import CommandManager


@pytest.fixture
def editor(qtbot, monkeypatch):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    monkeypatch.setattr(CommandManager, "has_command", lambda self, name: name == "check")
    monkeypatch.setattr(dependencies, "base_resources", SimpleNamespace(get_skill_by_name=lambda name: None))
    return edit


@pytest.mark.parametrize(
    ("kind", "prefix", "expanded"),
    [
        ("command", "/che", "/check "),
        ("file", "前🦊 @文", "前🦊 [[文稿.md]] "),
        ("assistant", "前🦊 @助", "前🦊 @助手 "),
        ("session", "前🦊 @会", "前🦊 @会话 "),
    ],
)
def test_confirming_completion_is_one_edit(editor, kind, prefix, expanded):
    editor.insertPlainText(prefix)
    drafts = []
    editor.draftTextChanged.connect(drafts.append)
    if kind == "command":
        editor.insert_command_text("check")
    elif kind == "file":
        editor.insert_file_mention("目录/文稿.md")
    elif kind == "assistant":
        editor.insert_assistant_mention("助手")
    else:
        editor.insert_session_mention("session-id", "会话")
    assert drafts == [expanded]
    assert editor.toPlainText() == expanded and editor.textCursor().atEnd()
    editor.insertPlainText("正文")
    editor.undo()
    assert editor.toPlainText() == expanded
    editor.undo()
    assert editor.toPlainText() == prefix
    editor.redo()
    assert editor.toPlainText() == expanded
    if kind == "file":
        assert editor.inline_file_paths() == ["目录/文稿.md"]
    if kind == "session":
        assert editor.session_references(expanded) == [{"session_id": "session-id", "title": "会话", "start": 3}]


@pytest.mark.parametrize(
    ("name", "registered", "expected", "checked"),
    [
        ("check", "check", ("check", ""), ["check"]),
        ("check-skill", "check-skill", ("check-skill", "skill"), ["check-skill"]),
        ("check-prompt", "check", ("check", "prompt"), ["check-prompt", "check"]),
    ],
)
def test_typing_a_command_resolves_the_name_and_opens_details_once(
    editor, monkeypatch, name, registered, expected, checked
):
    lookups, hints = [], []

    def known(self, token):
        lookups.append(token)
        return token == registered

    monkeypatch.setattr(CommandManager, "has_command", known)
    editor.slashShowHint.connect(lambda command, kind: hints.append((command, kind)))
    editor.insertPlainText(f"/{name} ")
    assert editor._command_mention_at(0) == name
    assert hints == [expected]
    assert lookups == checked


def test_history_cancels_pending_command_lookup(editor, qapp):
    searches = []
    editor.slashTriggered.connect(searches.append)
    editor.load_history(["旧消息"])
    editor.insertPlainText("/che")
    assert editor._slash_throttle_timer.isActive()
    editor._navigate_history(1)
    qapp.processEvents()
    assert editor.toPlainText() == "旧消息"
    assert not searches and editor._slash_trigger_pos == -1
    editor.return_from_history()
    assert editor.toPlainText() == "/che"


def test_forwarded_shortcut_and_combo_signals(editor):
    cleared, changes = [], []
    editor.clearRequested.connect(lambda: cleared.append(True))
    editor.agentChanged.connect(changes.append)
    editor._shortcut_clear.activated.emit()
    editor._agent_combo.currentTextChanged.emit("助手")
    assert cleared == [True] and changes == ["助手"]


def test_focus_uses_host_or_fallback_without_allocating_an_unused_shadow(qtbot, monkeypatch):
    host = QWidget()
    qtbot.addWidget(host)
    card = QWidget(host)
    monkeypatch.setattr(host, "_input_card", card, raising=False)
    edit = SendableTextEdit(card)
    edit.focusInEvent(QFocusEvent(QEvent.Type.FocusIn))
    assert "border: 2px solid" in card.styleSheet()
    edit.focusOutEvent(QFocusEvent(QEvent.Type.FocusOut))
    assert "border: 1px solid" in card.styleSheet()
    changes = []
    monkeypatch.setattr(host, "_apply_bottom_input_stack_style", changes.append, raising=False)
    edit.focusInEvent(QFocusEvent(QEvent.Type.FocusIn))
    edit.focusOutEvent(QFocusEvent(QEvent.Type.FocusOut))
    assert changes == [True, False]
    assert all(effect.parent() is not edit for effect in edit.findChildren(QGraphicsDropShadowEffect))


@pytest.mark.parametrize("key", [Qt.Key.Key_Backspace, Qt.Key.Key_Delete])
def test_unfolding_file_at_emoji_keeps_relative_path_and_caret(editor, qtbot, tmp_path, key):
    editor.mention_workdir = lambda: str(tmp_path)
    editor.insertPlainText("前🦊")
    editor.insert_file_mention(str(tmp_path / "资料🌲.md"))
    cursor = editor.textCursor()
    cursor.movePosition(
        QTextCursor.MoveOperation.Left, QTextCursor.MoveMode.MoveAnchor, 1 if key == Qt.Key.Key_Backspace else 2
    )
    editor.setTextCursor(cursor)
    qtbot.keyClick(editor, key)
    assert editor.toPlainText() == "前🦊 @资料🌲.md "
    before_caret = "前🦊 @资料🌲.md" if key == Qt.Key.Key_Backspace else "前🦊"
    assert editor.textCursor().position() == len(before_caret.encode("utf-16-le")) // 2


def test_plain_backspace_checks_for_an_inline_object_once(editor, monkeypatch, qtbot):
    editor.insertPlainText("abcdef")
    doc = editor.document()
    assert doc is not None
    original = doc.characterAt
    probes = []

    def character_at(pos):
        probes.append(pos)
        return original(pos)

    monkeypatch.setattr(doc, "characterAt", character_at)
    qtbot.keyClick(editor, Qt.Key.Key_Backspace)
    assert editor.toPlainText() == "abcde"
    assert probes.count(5) == 1


def test_file_card_may_close_before_selection_is_written(editor, qtbot):
    from plugins.qt_frontend.widgets.cards.floating.file_mention_card import FileMentionCard

    card = FileMentionCard()
    qtbot.addWidget(card)
    editor.set_file_mention_card(card)
    editor.insertPlainText("前🦊 @相")
    card.dismiss()
    editor.insert_file_mention("项目/相册.txt")
    assert editor.toPlainText() == "前🦊 [[相册.txt]] "
    assert editor._at_trigger_pos == -1
    editor.undo()
    assert editor.toPlainText() == "前🦊 @相"


def test_history_arrows_take_priority_over_switching_when_browsing(editor, qtbot):
    edit_switches = []
    editor.historyUpRequested.connect(lambda: edit_switches.append("up"))
    editor.historyDownRequested.connect(lambda: edit_switches.append("down"))
    editor.load_history(["新消息", {"text": "旧消息", "attachments": []}])
    up, down = Qt.Key.Key_Up, Qt.Key.Key_Down
    control = Qt.KeyboardModifier.ControlModifier
    qtbot.keyClick(editor, up)
    assert editor.toPlainText() == "新消息"
    qtbot.keyClick(editor, up, control)
    assert editor.toPlainText() == "旧消息"
    qtbot.keyClick(editor, down, control)
    qtbot.keyClick(editor, down)
    assert not editor.toPlainText() and not edit_switches
    editor.insertPlainText("正文")
    qtbot.keyClick(editor, up, control)
    qtbot.keyClick(editor, down, control)
    assert edit_switches == ["up", "down"]
    assert editor.toPlainText() == "正文"


def test_reentrant_attachment_removal_keeps_restore_guard(editor):
    paths = ["A.md", "B.md"]
    editor.insertPlainText("前🦊 [[A.md]] [[B.md]] 后")
    removed, syncing = [], []
    editor.attachmentsRemoved.connect(removed.append)

    def remove_first_after_restore(_text):
        if not syncing and editor.inline_file_paths() == paths:
            syncing.append(editor._syncing_attachments)
            editor.remove_mention_objects(paths[0])
            syncing.append(editor._syncing_attachments)

    editor.draftTextChanged.connect(remove_first_after_restore)
    editor.convert_placeholders_to_mentions(paths)
    assert editor.toPlainText() == "前🦊 [[B.md]] 后"
    assert editor.inline_file_paths() == ["B.md"]
    assert syncing == [True, True] and not editor._syncing_attachments
    assert not removed
    editor.clear()
    assert removed == [["B.md"]]
