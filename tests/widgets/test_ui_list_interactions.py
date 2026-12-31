"""长列表跳转、选择反馈和输入草稿的真实 Qt 事件回归。"""

from PyQt5.QtCore import QEvent, QPoint, Qt
from PyQt5.QtGui import QTextCursor

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.cards.floating.file_mention_card import INITIAL_RENDER_COUNT, ITEM_HEIGHT, FileMentionCard


def _files(qtbot, count=6000):
    card = FileMentionCard()
    qtbot.addWidget(card)
    card._collect_mention_items = lambda: []
    card._collect_session_items = lambda: []
    card._file_cache = [
        dict(type="file", name=f"log{i}.txt", path=f"/log{i}.txt", relative_path=f"src/log{i}.txt")
        for i in range(count)
    ]
    card.resize(540, 300)
    card.show()
    _search(card, "log")
    qtbot.wait(10)
    return card


def _search(card, query):
    card.load_items(query)
    card._filter_timer.stop()
    card._do_filter_and_render()


def test_jump_and_scrub_use_a_bounded_pool(qtbot, qapp):
    card = _files(qtbot)
    pool = set(card._item_widgets)
    assert len(pool) == INITIAL_RENDER_COUNT
    bar = card._scroll_area.verticalScrollBar()
    assert bar.maximum() > 5500 * ITEM_HEIGHT
    card.select_edge(first=False)
    qapp.processEvents()
    assert card._selected_index == 6000 and bar.value() == bar.maximum()
    assert set(card._item_widgets) == pool
    assert card._item_widgets[-1].item_data["name"] == "log5999.txt"
    assert card._item_widgets[-1]._selected
    for target in (503, 528, 4000, 0, 5800):
        bar.setValue(target * ITEM_HEIGHT + 5)
        qapp.processEvents()
        widget = card._scroll_content.childAt(8, bar.value() + ITEM_HEIGHT)
        while widget and widget not in pool:
            widget = widget.parentWidget()
        assert widget and widget.item_data == card._filtered_items[target + 1]
        assert not any(w._selected for w in pool)
    assert set(card._item_widgets) == pool
    card.select_prev()
    assert card._selected_index == 5999 and card._item_widgets[-2]._selected
    bar.setValue(745 * ITEM_HEIGHT)
    qapp.processEvents()
    row = next(w for w in pool if w.y() == 748 * ITEM_HEIGHT)
    chosen = []
    card.fileSelected.connect(chosen.append)
    row.clicked.emit()
    assert chosen == ["/log747.txt"]


def test_same_search_refresh_keeps_deep_selection(qtbot, qapp):
    card = _files(qtbot)
    card.select_edge(first=False)
    qapp.processEvents()
    bar = card._scroll_area.verticalScrollBar()
    original = bar.value()
    card._file_cache.append(dict(type="file", name="logZ", path="/logZ", relative_path="src/logZ"))
    _search(card, "log")
    qapp.processEvents()
    assert bar.value() == original
    assert card._selected_index == 6000
    assert [w.item_data["name"] for w in card._item_widgets if w._selected] == ["log5999.txt"]
    card.select_next()
    assert card._selected_index == 6001
    # 拖滚动条时选中项可在屏外，等价刷新也不能把用户拖回首屏。
    bar.setValue(108 * ITEM_HEIGHT + 7)
    qapp.processEvents()
    _search(card, "log")
    assert bar.value() == 108 * ITEM_HEIGHT + 7
    assert card._selected_index == 6001
    card.dismiss()
    card.show()
    _search(card, "log")
    assert card._selected_index == 1


def test_requery_during_navigation_resets_scroll_and_highlight(qtbot, qapp):
    card = _files(qtbot, 500)
    card.select_edge(first=False)
    # 使用唯一匹配，避免 log17 同时模糊命中 log107、log117 等。
    card.load_items("log499.txt")
    card.select_current()
    qapp.processEvents()
    assert card._selected_index == 1
    assert card._scroll_area.verticalScrollBar().maximum() == 0
    assert card._item_widgets[1].item_data["name"] == "log499.txt"
    assert card._item_widgets[1]._selected
    _search(card, "log")
    qapp.processEvents()
    assert card._scroll_area.verticalScrollBar().value() == 0
    assert card._item_widgets[1]._selected


def test_selection_reverses_without_setting_styles(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    card = _files(qtbot, 30)
    row = card._item_widgets[2]
    changes = []
    monkeypatch.setattr(row, "setStyleSheet", changes.append)
    card.select_next()
    assert row._selected and not changes
    row._selection_anim.setCurrentTime(40)
    mid = row._selection_level
    assert 0 < mid < 1
    card.select_prev()
    assert row._selection_level == mid
    card.hide()
    assert not row._selection_anim.state() and row._selection_level == 0
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    card.show()
    card.select_next()
    assert row._selection_level == 1 and not row._selection_anim.state()
    row.reuse(card._filtered_items[0], "")
    assert row._selection_level == 0 and not row._hint_label.text()


def test_model_filter_prioritizes_unbuilt_matches(qtbot):
    from plugins.qt_frontend.widgets.model_list_edit_dialog import ModelListEditorWidget

    editor = ModelListEditorWidget([f"model-{i:03d}" for i in range(240)])
    qtbot.addWidget(editor)
    editor.searchEdit.setText("239")
    editor._build_rows_batch()
    assert editor._row_of("model-239") is not None
    assert editor._row_of("model-080") is None
    editor.searchEdit.clear()
    editor._on_header_clicked("name")
    editor._on_header_clicked("name")
    editor._build_rows_batch()
    assert editor._row_of("model-238") is not None
    assert editor.listWidget.item(0).data(Qt.UserRole) == "model-239"


def test_model_editor_builds_rows_in_outer_scroll_area(qtbot):
    from PyQt5.QtWidgets import QScrollArea

    from plugins.qt_frontend.widgets.model_list_edit_dialog import ModelListEditorWidget

    names = [f"model-{i:03d}" for i in range(240)]
    area = QScrollArea()
    qtbot.addWidget(area)
    area.resize(900, 450)
    editor = ModelListEditorWidget(names)
    area.setWidgetResizable(True)
    area.setWidget(editor)
    area.show()
    qtbot.waitUntil(lambda: not editor._row_build_timer.isActive())
    assert editor._row_of(names[100]) is None
    editor._batch_set_enabled(names[-5:], False)
    bar = area.verticalScrollBar()
    bar.setValue(bar.maximum())
    qtbot.waitUntil(lambda: editor._row_of(names[-1]) is not None)
    assert not editor._row_of(names[-1]).switch.isChecked()
    assert len(editor._pending_rows) >= 210
    editor.searchEdit.setText("model-100")
    qtbot.waitUntil(lambda: editor._row_of(names[100]) is not None)
    assert editor.get_models() == names
    editor.searchEdit.clear()
    editor._on_header_clicked("name")
    editor._on_header_clicked("name")
    qtbot.waitUntil(lambda: bar.maximum() > 110 * 62)
    bar.setValue(110 * 62)
    qtbot.waitUntil(lambda: editor._row_of(names[129]) is not None)
    editor.set_models(["replacement"])
    assert not editor._pending_rows and editor.get_models() == ["replacement"]


def test_long_draft_tail_edits_no_full_copy(qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit

    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    snapshots = []
    edit.draftTextChanged.connect(snapshots.append)
    prefix = "正文🍏\n" * 10000
    edit.setPlainText(prefix)
    edit.moveCursor(QTextCursor.End)
    doc = edit.document()
    calls = []
    original = doc.toRawText

    def read_all():
        calls.append(True)
        return original()

    monkeypatch.setattr(doc, "toRawText", read_all)
    for char in "添加🦊\n":
        edit.insertPlainText(char)
        prefix += char
        assert snapshots[-1] == prefix
    assert not calls
    edit.undo()
    assert snapshots[-1] == original().replace("\u2029", "\n")
    edit.redo()
    assert snapshots[-1] == prefix
    for count in range(1, 21):
        qtbot.keyClick(edit, Qt.Key_Backspace)
        assert snapshots[-1] == edit.toPlainText() == prefix[:-count]
    edit.undo()
    assert snapshots[-1] == original().replace("\u2029", "\n")
    edit.redo()
    prefix = prefix[:-20]
    assert snapshots[-1] == prefix
    assert not calls

    # 非 BMP 草稿文首改动和触及胶囊边界的尾删必须重新读取，避免将展开后的长度当作文档偏移。
    edit.moveCursor(QTextCursor.Start)
    edit.insertPlainText("先写")
    assert calls and snapshots[-1] == "先写" + prefix
    calls.clear()
    qtbot.keyClick(edit, Qt.Key_Backspace)
    assert calls and snapshots[-1] == "先" + prefix
    edit.moveCursor(QTextCursor.End)
    edit.insert_file_mention("记录.log")
    edit.insertPlainText("完成")
    assert snapshots[-1] == edit.toPlainText() and "[[记录.log]]" in snapshots[-1]
    before = snapshots[-1]
    calls.clear()
    # 胶囊后「 完成」的两个字可增量裁剪，删除分隔空格时才会触及胶囊边界。
    assert before.endswith("[[记录.log]] 完成")
    for count in (1, 2):
        qtbot.keyClick(edit, Qt.Key_Backspace)
        assert not calls and snapshots[-1] == before[:-count]
    qtbot.keyClick(edit, Qt.Key_Backspace)
    assert calls and snapshots[-1] == before[:-3]


def test_tree_fast_scroll_pin_reorder_and_fold(qtbot, qapp):
    from PyQt5.QtWidgets import QScrollArea, QWidget

    from plugins.qt_frontend.widgets.workspace_tree import KIND_PROJECT, KIND_SESSION, KIND_WIDGET, TreeNodeSpec, WorkspaceTree

    area = QScrollArea()
    qtbot.addWidget(area)
    tree = WorkspaceTree()
    area.resize(300, 360)
    area.setWidgetResizable(True)
    area.setWidget(tree)
    tab = QWidget()
    tab.setFixedHeight(44)
    specs = [TreeNodeSpec("P", KIND_PROJECT, "项目", expanded_by_default=True, is_project=True)]
    specs.extend(TreeNodeSpec(str(i), KIND_SESSION, f"历史 {i}", indent=16, record={"id": i}) for i in range(500))
    specs[1].subtitle_time = "2 分钟前"
    specs.insert(250, TreeNodeSpec("tab", KIND_WIDGET, "", indent=16, widget=tab))
    tree.rebuild(specs)
    area.show()
    qapp.processEvents()
    assert len(tree._rows) < 20 and "0" in tree._rows
    first = tree._rows["0"]
    qapp.sendEvent(first, QEvent(QEvent.Leave))
    qapp.processEvents()
    before = first._sub_time.mapTo(first, QPoint())
    qapp.sendEvent(first, QEvent(QEvent.Enter))
    qapp.processEvents()
    assert first._pin_btn.isVisible()
    assert first._sub_time.mapTo(first, QPoint()) == before
    opened, pinned = [], []
    tree.openSessionRequested.connect(opened.append)
    tree.pinSessionRequested.connect(lambda rec, value: pinned.append((rec, value)))
    bar = area.verticalScrollBar()
    for i in (232, 247, 298, 4):
        bar.setValue(i * 44)
        qapp.processEvents()
        row = tree._rows[str(i)]
        expected_y = (i + 1 + (i >= 249)) * 44
        assert row.y() == expected_y
        assert row.isVisible()
        qtbot.mouseClick(row, Qt.LeftButton)
        assert opened[-1] == {"id": i}
    bar.setValue(bar.maximum())
    qapp.processEvents()
    assert tree._rows["499"].y() + 44 == tree.height()
    specs[-1].record = {"id": "new", "pinned": True}
    tree.rebuild(specs)
    tree._rows["499"]._pin_btn.click()
    assert pinned == [({"id": "new", "pinned": True}, False)]
    area.resize(410, 720)
    qapp.processEvents()
    assert "485" in tree._rows
    tree._on_header_toggled("P")
    qapp.processEvents()
    assert not tree._rows and tab.isHidden() and bar.maximum() == 0
    tree._on_header_toggled("P")
    qapp.processEvents()
    assert not tab.isHidden() and "0" in tree._rows
    assert "499" not in tree._rows
    tree._on_header_toggled("P")
    tree.clear()
    assert tab.isHidden() and not tree._rows and not tree._spare_rows
