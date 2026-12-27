"""桌面交互的中间帧与数据传递。"""

from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit
from plugins.qt_frontend.widgets.edge_navigator import EdgeNavigator


def test_draft_reuses_python_snapshot(qtbot, monkeypatch):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    snapshots = []
    original = edit.toPlainText

    def snapshot():
        text = original()
        snapshots.append(text)
        return text

    monkeypatch.setattr(edit, "toPlainText", snapshot)
    drafts = []
    edit.draftTextChanged.connect(drafts.append)
    edit.insertPlainText("中文 🦊 草稿\n" * 1000)
    assert drafts[-1] is snapshots[-1]


def _edge(qtbot):
    viewport = QWidget()
    qtbot.addWidget(viewport)
    viewport.resize(640, 480)
    viewport.show()
    edge = EdgeNavigator(viewport)
    edge.set_items([dict(key=str(i), title=f"问题 {i}", excerpt="较长的回答。" * 100) for i in range(20)])
    return edge


def test_edge_reduced_motion_and_keyboard_do_not_poll(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    edge = _edge(qtbot)
    edge.expand(keyboard=True)
    assert edge.progress == 1 and edge.preview.isVisible()
    assert not edge.pointer_timer.isActive()
    edge.select(6)
    assert edge.lens == 6 and not edge.track.state()
    edge.collapse()
    assert edge.progress == 0 and not edge.preview.isVisible() and not edge.anim.state()


def test_edge_reverse_never_jumps_to_previous_target(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    edge = _edge(qtbot)
    edge.expand(keyboard=True)
    edge.anim.setCurrentTime(52)
    before = edge.progress
    assert 0 < before < 1
    frames = []
    edge.anim.valueChanged.connect(frames.append)
    edge.collapse()
    assert all(abs(n - before) < 0.001 for n in frames)
    edge.anim.setCurrentTime(edge.anim.duration())
    assert edge.progress == 0
    edge.expand(keyboard=True)
    edge.anim.setCurrentTime(edge.anim.duration())
    edge.select(12)
    edge.track.setCurrentTime(45)
    at = edge.lens
    trail = []
    edge.track.valueChanged.connect(trail.append)
    edge.select(2)
    assert all(abs(n - at) < 0.001 for n in trail)
    edge.track.setCurrentTime(edge.track.duration())
    assert edge.lens == 2


def test_switch_state_changes_before_motion_ends(qtbot, monkeypatch):
    from plugins.qt_frontend.qt import SwitchButton

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    control = SwitchButton("关")
    qtbot.addWidget(control)
    control.setOnText("开")
    control.show()
    changes = []
    control.checkedChanged.connect(changes.append)
    control.click()
    assert control.isChecked() and control.label.text() == "开"
    control._slide.setCurrentTime(36)
    midpoint = control._position
    assert 0 < midpoint < 1
    control.click()
    assert changes == [True, False]
    assert control._position == midpoint
    control.hide()
    assert not control._slide.state() and control._position == 0
    control.show()
    control.blockSignals(True)
    control.setChecked(True)
    control.blockSignals(False)
    assert control._position == 1 and not control._slide.state()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    control.click()
    assert control._position == 0 and not control._slide.state()


def test_combo_keeps_limit_and_completes_after_refresh(qtbot):
    from plugins.qt_frontend.widgets.searchable_editable_combobox import SearchableEditableComboBox

    combo = SearchableEditableComboBox()
    qtbot.addWidget(combo)
    combo.setMaxVisibleItems(8)
    combo.addItem("Vendor A", userData="id")
    combo.addItems(["Vendor A", "Vendor B", "Third"])
    assert combo.maxVisibleItems() == 8
    assert combo.itemData(0) == "id"
    combo.completer().setCompletionPrefix("END")
    assert combo.completer().completionCount() == 2
    combo.clear()
    combo.addItems(["Vendor C", "Vendor C"])
    assert combo.completer().model().rowCount() == 1


def test_model_batch_only_styles_new_rows(qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.model_list_edit_dialog import ModelListEditorWidget

    editor = ModelListEditorWidget([str(i) for i in range(50)])
    qtbot.addWidget(editor)
    changes = []
    first = editor._row_of("0")
    monkeypatch.setattr(first, "_apply_text_style", lambda: changes.append(True))
    editor._build_rows_batch()
    assert not changes
    editor._batch_set_enabled(["0", "49"], False)
    while editor._pending_rows:
        editor._build_rows_batch()
    assert not first.switch.isChecked()
    assert not editor._row_of("49").switch.isChecked()
    assert editor.get_disabled_models() == ["0", "49"]


def test_search_first_position_and_progress(qtbot, monkeypatch):
    from types import SimpleNamespace

    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
    from plugins.qt_frontend.widgets.message_search import MessageSearchBar

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(640, 480)
    host.show()
    geometry = []

    class Bar(MessageSearchBar):
        def showEvent(self, event):
            geometry.append(self.geometry())
            super().showEvent(event)

    bar = Bar(host)
    window = SimpleNamespace(_message_search_bar=bar, chat_scroll_area=host)
    window._position_message_search_bar = lambda: OpenAIChatToolWindow._position_message_search_bar(window)
    OpenAIChatToolWindow._toggle_message_search(window)
    assert geometry == [bar.geometry()]
    bar.set_result_count(4, 2)
    label = bar.result_label
    label._slide.setCurrentTime(40)
    assert 0 < label._progress < 0.5
    start = label._progress
    bar.set_result_count(4, 1)
    assert label._progress == start
    label._slide.setCurrentTime(label._slide.duration())
    assert label._progress == 0.25
    bar.reset_search()
    assert not label._slide.state() and label._progress == 0


def test_preview_invalidates_between_sessions(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    edge = _edge(qtbot)
    edge.expand(keyboard=True)
    for i in range(20):
        edge.rows[i] = type(edge.rows[i])(str(i), str(i), f"第 {i} 个回答" * 50)
        edge.select(i)
    assert 0 < len(edge.preview._body_cache) <= 12
    edge.set_items([])
    assert not edge.preview._body_cache


def test_model_first_show_preserves_state_colors(qtbot):
    from plugins.qt_frontend.utils.design_tokens import Colors, qcolor_from_token
    from plugins.qt_frontend.widgets.model_list_edit_dialog import ModelListEditorWidget

    editor = ModelListEditorWidget(["A", "B"])
    qtbot.addWidget(editor)
    editor.set_disabled_models(["B"])
    editor.show()
    editor.grab()

    def check_color(label, token):
        assert label.palette().color(label.foregroundRole()) == qcolor_from_token(token)

    first = editor._row_of("A")
    check_color(first.name_label, Colors.TEXT_PRIMARY)
    check_color(first.price_labels[0], Colors.TEXT_SECONDARY)
    check_color(editor._row_of("B").name_label, Colors.TEXT_MUTED)
    first.switch.click()
    check_color(first.name_label, Colors.TEXT_MUTED)
    editor.refresh_style()
    check_color(first.price_labels[0], Colors.TEXT_MUTED)


def test_paste_duplicate_models_builds_visible_rows_first(qtbot):
    from plugins.qt_frontend.widgets.model_list_edit_dialog import ModelListEditorWidget

    editor = ModelListEditorWidget(["old"])
    qtbot.addWidget(editor)
    assert editor.add_models(["A", "B", "A"] * 20) == 2
    assert editor.get_models() == ["A", "B", "old"]
    assert editor._row_of("A") is not None
    assert not editor._pending_rows
