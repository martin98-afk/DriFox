"""跨卡查找和候选模型开合的连续交互。"""

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QScrollArea, QTextEdit

from app.utils.design_tokens import Animations
from app.widgets.message_search import collect_message_search_hits, count_query_matches, highlight_user_text
from app.widgets.model_list_edit_dialog import ModelListEditorWidget


@pytest.mark.parametrize("query", ["结果", "结果。", "42", "[1]", "ss", "i", "Σ", "python", "🐾"])
def test_query_count_matches_casefold_and_index(query):
    text = "ß，Σςσ，结果。结果。İ i｜[1] 42 Python 🐾\n" * 7
    expected = text.casefold().count(query.casefold())
    assert count_query_matches(text, query) == expected
    hits = collect_message_search_hits([[{"content": text}]], query)
    assert len(hits) == expected
    assert hits[-1] == (0, 0, expected - 1)


def test_user_revisit_retains_last_window_without_keeping_active_highlight(qtbot):
    edit = QTextEdit()
    qtbot.addWidget(edit)
    edit.setPlainText("🐾 结论 " * 1200)
    assert highlight_user_text(edit, "结论", 1199) == 1200
    window = edit._dfx_find_matches
    assert window.first > 0
    highlight_user_text(edit, "结论", -1)
    assert edit._dfx_find_matches is window and window.active == -1
    assert all(s.format.background().color().name() == "#ffe08a" for s in edit.extraSelections())
    highlight_user_text(edit, "结论", 1199)
    assert edit._dfx_find_matches is window
    assert edit.extraSelections()[window.active].cursor.selectedText() == "结论"
    assert edit.textCursor().position() == edit.document().characterCount() - 2
    assert highlight_user_text(edit, "🐾", -1) == 1200
    assert edit._dfx_find_matches is not window
    edit.setPlainText("🐾")
    assert highlight_user_text(edit, "🐾", -1) == 1
    highlight_user_text(edit, "", -1)
    assert edit._dfx_find_matches is None and not edit.extraSelections()


@pytest.fixture
def editor(qtbot):
    area = QScrollArea()
    qtbot.addWidget(area)
    area.setWidgetResizable(True)
    area.resize(660, 440)
    widget = ModelListEditorWidget(["current"])
    area.setWidget(widget)
    widget.set_candidate_models(["one", "two", "three", "four"])
    area.show()
    qtbot.waitUntil(widget.candidateWidget.isVisible)
    yield widget


def test_candidate_reversal_and_hide_settle_at_requested_state(editor, monkeypatch, qtbot):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    motion = editor._candidate_motion
    arrow = editor._candidate_arrow
    body = editor.candidateList
    assert body.isHidden() and not body.count()
    qtbot.keyClick(arrow, Qt.Key_Return)
    motion._anim.setCurrentTime(motion._anim.duration() // 3)
    h, p = body.maximumHeight(), arrow._progress
    assert 0 < h < body.sizeHint().height() and 0 < p < 1
    original = body.item(1)
    editor.candidate_title.click()
    assert h == body.maximumHeight() and p == arrow._progress
    qtbot.waitUntil(body.isHidden)
    assert arrow._progress == 0
    arrow.click()
    editor.hide()
    assert not motion.toggling and arrow._progress == 1 and not body.isHidden()
    editor.show()
    assert body.item(1) is original
    arrow.click()
    editor.set_candidate_models(["updated"])
    assert body.isHidden() and body.count() == 0 and arrow._progress == 0
    assert not motion.toggling


def test_reduced_motion_and_keyboard_restore_preserve_other_items(editor, qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    qtbot.keyClick(editor._candidate_arrow, Qt.Key_Return)
    body = editor.candidateList
    assert body.isVisible() and not editor._candidate_motion.toggling
    survivor = body.item(2)
    body.setCurrentRow(1)
    qtbot.keyClick(body, Qt.Key_Return)
    assert editor.get_candidate_models() == ["one", "three", "four"]
    assert body.item(1) is survivor and editor.get_models() == ["two", "current"]
    editor.candidate_add_all.setFocus()
    qtbot.waitUntil(editor.candidate_add_all.hasFocus)
    qtbot.keyClick(editor.candidate_add_all, Qt.Key_Return)
    assert not editor.get_candidate_models() and editor.candidateWidget.isHidden()
    assert editor.get_models() == ["one", "three", "four", "two", "current"]
