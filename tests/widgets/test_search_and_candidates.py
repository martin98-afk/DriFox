"""跨卡查找和候选模型开合的连续交互。"""

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QScrollArea, QTextEdit

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.message_search import collect_message_search_hits, count_query_matches, highlight_user_text
from plugins.qt_frontend.widgets.model_list_edit_dialog import ModelListEditorWidget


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


def test_restore_large_batch_keeps_focus_state_and_existing_widgets(editor, qtbot):
    view = editor.listWidget
    original = view.itemWidget(view.item(0))
    editor.set_disabled_models(["current"])
    view.setFocus()
    qtbot.waitUntil(view.hasFocus)
    names = [f"model-{i:03d}" for i in range(500)]
    assert editor.add_models([*names, "current", names[0]]) == len(names)
    assert editor.get_models() == [*names, "current"]
    assert view.hasFocus() and view.isVisible() and view.currentRow() == 0
    assert view.itemWidget(view.item(len(names))) is original
    assert editor.get_disabled_models() == ["current"] and not original.switch.isChecked()
    assert len(editor._mounted_rows) < 30
    editor._on_header_clicked("name")
    editor.searchEdit.setText("extra-1")
    editor.set_candidate_models([f"extra-{i}" for i in range(50)])
    editor.candidate_add_all.click()
    assert editor.get_models() == sorted(editor.get_models())
    assert sum(not view.item(i).isHidden() for i in range(view.count())) == 11
    assert not editor.get_candidate_models() and editor.candidateWidget.isHidden()


def test_motion_preference_uses_native_workspace_when_loaded(monkeypatch):
    import sys
    from types import SimpleNamespace

    workspace = SimpleNamespace(accessibilityDisplayShouldReduceMotion=lambda: True)
    ns_class = SimpleNamespace(sharedWorkspace=lambda: workspace)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setitem(sys.modules, "objc", SimpleNamespace(lookUpClass=lambda name: ns_class))
    monkeypatch.setitem(sys.modules, "AppKit", None)
    assert Animations._detect_reduce_motion() is True
    monkeypatch.setitem(sys.modules, "objc", None)
    monkeypatch.setitem(sys.modules, "AppKit", SimpleNamespace(NSWorkspace=ns_class))
    assert Animations._detect_reduce_motion() is True


def test_motion_override_only_read_when_it_can_change_the_result(monkeypatch):
    calls = []
    always = False

    def override():
        calls.append(True)
        return always

    monkeypatch.setattr(Animations, "_motion_override", staticmethod(override))
    monkeypatch.setattr(Animations, "_reduce_motion", False)
    monkeypatch.setattr(Animations, "_detect_reduce_motion", staticmethod(lambda: True))
    assert all(Animations.motion_enabled() for _ in range(60))
    assert not calls
    Animations.refresh_reduce_motion()
    assert not Animations.motion_enabled()
    always = True
    assert Animations.motion_enabled()
    always = False
    assert not Animations.motion_enabled()
