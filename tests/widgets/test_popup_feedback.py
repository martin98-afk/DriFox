"""通过实际下拉与补全窗口验证首帧开销和状态反馈。"""

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QScrollArea, QStyledItemDelegate

from app.ui import ComboBox
from app.widgets.searchable_editable_combobox import SearchableEditableComboBox


@pytest.mark.parametrize("completion", [False, True])
def test_large_popup_sizes_visible_rows_only(qapp, qtbot, completion):
    class CountSizes(QStyledItemDelegate):
        calls = 0

        def sizeHint(self, option, index):
            self.calls += 1
            return super().sizeHint(option, index)

    combo = SearchableEditableComboBox() if completion else ComboBox()
    qtbot.addWidget(combo)
    combo.resize(320, 36)
    combo.addItems([f"本地模型 {i}" for i in range(3000)])
    combo.show()
    qapp.processEvents()
    popup = combo.completer().popup() if completion else combo.view()
    delegate = CountSizes(popup)
    popup.setItemDelegate(delegate)
    combo.setCurrentIndex(1700)
    qapp.processEvents()
    if completion:
        combo.completer().setCompletionPrefix("模型")
        combo.completer().complete()
    else:
        combo.showPopup()
    try:
        assert popup.isVisible() and not popup.grab().isNull()
        popup.doItemsLayout()
        assert 0 < delegate.calls < 100
        assert popup.model().rowCount() == 3000
        QTest.keyClick(popup, Qt.Key_Down if completion else Qt.Key_End)
        assert popup.currentIndex().row() == (0 if completion else 2999)
    finally:
        popup.window().hide()


def test_reload_inserts_data_before_mounting_row_widgets(qtbot, qapp):
    from app.widgets.model_list_edit_dialog import ModelListEditorWidget

    area = QScrollArea()
    qtbot.addWidget(area)
    editor = ModelListEditorWidget(["原模型"])
    area.setWidget(editor)
    area.show()
    qapp.processEvents()
    view = editor.listWidget
    seen = []
    view.model().rowsInserted.connect(lambda *_: seen.append(view.itemWidget(view.item(0)) is not None))
    names = [f"模型 {i}" for i in range(1000)]
    editor.set_models(names)
    assert seen and not any(seen)
    assert editor.get_models() == names and editor._row_of(names[0]) is not None
    assert editor.add_models(["新模型", "新模型"]) == 1
    assert editor.get_models() == ["新模型", *names] and editor._row_of("新模型") is not None


def test_model_scroll_bounds_widgets_and_restores_state(qtbot):
    from app.widgets.model_list_edit_dialog import ModelListEditorWidget, _ModelRowWidget

    area = QScrollArea()
    qtbot.addWidget(area)
    names = [f"示例模型-{i:04}" for i in range(500)]
    editor = ModelListEditorWidget(names)
    area.resize(920, 475)
    area.setWidgetResizable(True)
    area.setWidget(editor)
    area.show()
    qtbot.waitUntil(lambda: not editor._row_build_timer.isActive())
    view = editor.listWidget
    editor._row_of(names[1]).switch.click()
    view.item(1).setSelected(True)
    editor.searchEdit.setFocus()
    bar = area.verticalScrollBar()
    for i in range(20, 340, 20):
        bar.setValue(i * 62)
        qtbot.waitUntil(lambda: editor._row_of(names[i]) is not None and not editor._row_build_timer.isActive())
    assert len(editor.findChildren(_ModelRowWidget)) <= 48
    assert editor._row_of(names[1]) is None
    assert editor.get_disabled_models() == [names[1]]
    assert editor._selected_names() == [names[1]]
    editor._remove_names([names[40]])
    editor._on_header_clicked("name")
    editor._on_header_clicked("name")
    bar.setValue(bar.maximum())
    qtbot.waitUntil(lambda: editor._row_of(names[1]) is not None)
    assert not editor._row_of(names[1]).switch.isChecked()
    assert editor._selected_names() == [names[1]]
    assert len(editor.get_models()) == 499
    editor.set_models(["替换"])
    assert not editor._pending_rows and editor._row_of("替换") is not None


def test_model_edit_hint_follows_focus_and_reverses(qtbot, monkeypatch):
    from PyQt5.QtCore import QEvent

    from app.utils.motion import Animations
    from app.widgets.model_list_edit_dialog import ModelListEditorWidget

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    editor = ModelListEditorWidget(["测试"])
    qtbot.addWidget(editor)
    editor.resize(820, 220)
    editor.show()
    row = editor._row_of("测试")
    row.eventFilter(row.caps_btn, QEvent(QEvent.Enter))
    motion = row._edit_motion
    motion.setCurrentTime(40)
    mid = row._caps_btn_fx.opacity()
    assert 0.4 < mid < 1
    row.eventFilter(row.caps_btn, QEvent(QEvent.Leave))
    assert row._caps_btn_fx.opacity() == mid
    motion.setCurrentTime(motion.duration())
    assert row._caps_btn_fx.opacity() == pytest.approx(0.4)
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    row.eventFilter(row.caps_btn, QEvent(QEvent.FocusIn))
    assert row._caps_btn_fx.opacity() == 1
    editor.hide()
    assert not motion.state()


def test_repeated_small_additions_also_release_old_model_rows(qtbot):
    from app.widgets.model_list_edit_dialog import ModelListEditorWidget, _ModelRowWidget
    area=QScrollArea()
    qtbot.addWidget(area)
    area.resize(920,475)
    area.setWidgetResizable(True)
    editor=ModelListEditorWidget([])
    area.setWidget(editor)
    area.show()
    names=[f"新增模型 {i}" for i in range(70)]
    for i in range(0,len(names),10):
        editor.add_models(names[i:i+10])
    qtbot.waitUntil(lambda: len(editor.findChildren(_ModelRowWidget))<=36 and not editor._row_build_timer.isActive())
    assert len(editor.get_models())==len(names)
    area.verticalScrollBar().setValue(area.verticalScrollBar().maximum())
    qtbot.waitUntil(lambda: editor._row_of(names[9]) is not None)
