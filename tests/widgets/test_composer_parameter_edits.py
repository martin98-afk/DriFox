"""测试命令操作只改目标文字，保留 Unicode、引用、光标与原生撤销。"""

import pytest
from PyQt5.QtGui import QInputMethodEvent, QTextCursor

from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit


@pytest.fixture
def editor(qtbot):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.insertPlainText("前🦊 ")
    edit.insert_session_mention("sid", "回看🦊 --verbose [[数据.md]]")
    edit.insert_file_mention("目录/数据.md")
    return edit


def test_completion_after_emoji_and_references(editor):
    prefix = editor.toPlainText()
    editor.insertPlainText("--ver")
    assert editor._plain_offset_from_doc(editor.textCursor().position()) == len(prefix + "--ver")
    editor.insert_parameter_text("--verbose", "flag")
    assert editor.toPlainText() == prefix + "--verbose "
    assert editor.textCursor().atEnd()
    editor.undo()
    assert editor.toPlainText() == prefix + "--ver"
    editor.redo()
    assert editor.toPlainText() == prefix + "--verbose "


def test_select_value_at_ime_cursor_and_keep_suffix(editor):
    prefix = editor.toPlainText()
    editor.insertPlainText("--model= 尾🦊")
    cursor = editor.textCursor()
    cursor.setPosition(cursor.position() - 4)
    editor.setTextCursor(cursor)
    editor.inputMethodEvent(QInputMethodEvent("mo", []))
    commit = QInputMethodEvent()
    commit.setCommitString("模🦊")
    editor.inputMethodEvent(commit)
    assert editor._plain_offset_from_doc(editor.textCursor().position()) == len(prefix + "--model=模🦊")
    editor._on_param_value_selected("模型 1")
    assert editor.toPlainText() == prefix + '--model="模型 1" 尾🦊'
    editor.undo()
    assert editor.toPlainText() == prefix + "--model=模🦊 尾🦊"


@pytest.mark.parametrize(
    ("option", "name", "kind"), [("--verbose", "--verbose", "flag"), ('--model="大 模型🦊"', "--model=", "value")]
)
def test_deselect_preserves_references_and_undo(editor, option, name, kind):
    prefix = editor.toPlainText()
    refs = editor.session_references(prefix)
    editor.insertPlainText(option + " 尾")
    editor.remove_parameter_text(name, kind)
    assert editor.toPlainText() == prefix + "尾"
    assert editor.session_references(editor.toPlainText()) == refs
    assert editor.inline_file_paths() == ["目录/数据.md"]
    assert editor.textCursor().atEnd()
    editor.undo()
    assert editor.toPlainText() == prefix + option + " 尾"


def test_delete_literal_does_not_remove_other_same_name_references(editor):
    prefix = editor.toPlainText()
    editor.insertPlainText("[[数据.md]] 末尾")
    removed = []
    editor.attachmentsRemoved.connect(removed.append)
    assert editor.remove_placeholder("数据.md")
    assert editor.toPlainText() == prefix + "末尾"
    assert not removed and editor.inline_file_paths() == ["目录/数据.md"]
    assert not editor.remove_placeholder("数据.md")
    editor.undo()
    assert editor.toPlainText() == prefix + "[[数据.md]] 末尾"


def test_long_draft_parameter_edits_are_local(qtbot, monkeypatch):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    prefix = "正文🦊 0123456789\n" * 5000
    edit.restore_draft_text(prefix + "参数 --ver")
    edit.moveCursor(QTextCursor.End)
    doc = edit.document()
    assert doc is not None
    changes = []
    doc.contentsChange.connect(lambda *args: changes.append(args))
    monkeypatch.setattr(doc, "begin", lambda: pytest.fail("参数编辑不应遍历全部段落"))
    monkeypatch.setattr(doc, "toRawText", lambda: pytest.fail("替换尾端参数不应重读全文"))
    edit.insert_parameter_text("--verbose", "flag")
    edit.remove_parameter_text("--verbose", "flag")
    assert edit.toPlainText() == prefix + "参数 "
    assert len(changes) == 2 and all(max(removed, added) <= 10 for _, removed, added in changes)


@pytest.mark.parametrize("restore", [True, False])
def test_release_history_backup_after_restore_or_edit(editor, restore):
    editor.insertPlainText("很长的输入\n" * 2500)
    original = editor.toPlainText()
    refs = editor.session_references(original)
    editor.historyModeExited.connect(
        lambda: editor.convert_placeholders_to_mentions(["目录/数据.md"], editor._history_working_refs)
    )
    editor.load_history(["历史"])
    editor._navigate_history(1)
    assert editor._history_working_line == original and editor._history_working_refs
    if restore:
        editor.return_from_history()
        assert editor.toPlainText() == original
        assert editor.session_references(original) == refs
    else:
        editor.insertPlainText("修改")
        assert editor.toPlainText() == "历史修改"
    assert not editor._history_working_line and not editor._history_working_refs


def test_complete_value_keeps_existing_separator_and_rejects_stale_click(editor):
    prefix = editor.toPlainText()
    editor.insertPlainText("--foo=first --model=GP ")
    editor._on_param_value_selected("GPT")
    assert editor.toPlainText() == prefix + "--foo=first --model=GPT "
    assert editor.textCursor().atEnd()
    editor.insertPlainText("请保留这段内容")
    before = editor.toPlainText()
    editor._on_param_value_selected("新模型")
    assert editor.toPlainText() == before


def test_parameter_edits_ignore_quoted_values_and_embedded_dashes(editor):
    prefix = editor.toPlainText() + 'path--verbose --model="v --verbose --ver 2" '
    editor.insertPlainText('path--verbose --model="v --verbose --ver 2" ')
    editor.remove_parameter_text("--verbose", "flag")
    assert editor.toPlainText() == prefix
    editor.insert_parameter_text("--verbose", "flag")
    assert editor.toPlainText() == prefix + "--verbose "


def test_command_contains_non_bmp_characters(editor, monkeypatch):
    editor.clear()
    monkeypatch.setattr(SendableTextEdit, "_is_known_command_token", staticmethod(lambda name: name == "🦊"))
    editor.setPlainText("/🦊 后文")
    editor.moveCursor(QTextCursor.End)
    assert editor._collapse_command_token()
    assert editor.document().toRawText() == "\ufffc 后文"
    assert editor.textCursor().atEnd() and editor.toPlainText() == "/🦊 后文"


def test_arrow_selection_keeps_caret_as_parameter_target(editor):
    prefix = editor.toPlainText()
    editor.insertPlainText("甲🦊乙丙")
    cursor = editor.textCursor()
    cursor.movePosition(QTextCursor.Left, QTextCursor.KeepAnchor, 2)
    editor.setTextCursor(cursor)
    editor.insert_parameter_text("--verbose", "flag")
    assert editor.toPlainText() == prefix + "甲🦊 --verbose 乙丙"


def test_caret_mapping_from_either_side_of_multiple_inline_objects(editor):
    editor.insertPlainText("正文🦊\n")
    editor.insert_assistant_mention("同事🦊")
    editor.insertPlainText("下一行\n结尾")
    editor.insert_file_mention("末尾.md")
    raw = editor.document().toPlainText()
    text = editor.toPlainText()
    names = iter(("@回看🦊 --verbose [[数据.md]]", "[[数据.md]]", "@同事🦊", "[[末尾.md]]"))
    plain = ""
    pos = 0
    for i, char in enumerate(raw):
        assert editor._plain_offset_from_doc(pos, text) == len(plain)
        assert editor._plain_offset_from_doc(pos, raw, expanded=False) == i
        pos += 2 if ord(char) > 0xFFFF else 1
        plain += next(names) if char == "\ufffc" else char
    assert plain == text


@pytest.mark.parametrize("query", ['"部分', "'名称 带空格'", '"名称 带空格"', ""])
def test_finish_partial_or_quoted_value(editor, query):
    prefix = editor.toPlainText() + "--model="
    editor.insertPlainText("--model=" + query)
    editor._on_param_value_selected("模型 1")
    assert editor.toPlainText() == prefix + '"模型 1" '


def test_only_actual_parameters_activate_once_per_click(editor, monkeypatch, qtbot):
    from plugins.qt_frontend.widgets.cards.floating.command_card import CommandCard

    states = []
    card = CommandCard()
    qtbot.addWidget(card)
    card._detail_mode = True
    monkeypatch.setattr(card, "update_active_params", lambda active, **_: states.append(active))
    editor.set_command_card(card)
    editor._sync_detail_params()
    card.parameterSelected.emit("--verbose", "flag")
    card.parameterDeselected.emit("--verbose", "flag")
    assert states == [set(), {"--verbose"}, set()]
    assert not editor._detail_sync_timer.isActive()


def test_parameter_edits_skip_unavailable_document(editor, monkeypatch):
    before = editor.toPlainText()
    with monkeypatch.context() as patch:
        patch.setattr(editor, "document", lambda: None)
        assert editor._plain_offset_from_doc(8) == 0
        assert editor._command_mention_at(0) is None
        assert editor.toPlainText() == ""
        assert not editor.inline_file_paths()
        editor._adjust_height_to_content()
        editor.insert_parameter_text("--verbose", "flag")
        editor.remove_parameter_text("--verbose", "flag")
        assert not editor.remove_placeholder("数据.md")
    assert editor.toPlainText() == before
    assert editor.inline_file_paths() == ["目录/数据.md"]
