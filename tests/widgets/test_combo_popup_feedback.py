"""大清单的键盘定位、补全和自定义行高。"""

from PyQt5.QtCore import QSize, Qt

from plugins.qt_frontend.qt import ComboBox
from plugins.qt_frontend.widgets.searchable_editable_combobox import SearchableEditableComboBox


def test_long_popup_reaches_last_and_keeps_completion(qtbot):
    combo = SearchableEditableComboBox()
    qtbot.addWidget(combo)
    combo.addItems([f"model-{i}" for i in range(3000)])
    combo.resize(230, 36)
    combo.show()
    combo.showPopup()
    view = combo.view()
    assert view is not None
    try:
        assert view.uniformItemSizes() and combo.completer().popup().uniformItemSizes()
        qtbot.keyClick(view, Qt.Key.Key_End)
        assert view.currentIndex().row() == 2999
        assert view.viewport().rect().contains(view.visualRect(view.currentIndex()).center())
        qtbot.keyClick(view, Qt.Key.Key_Return)
        assert combo.currentText() == "model-2999"
    finally:
        combo.hidePopup()
    combo.completer().setCompletionPrefix("EL-299")
    assert combo.completer().completionCount() == 11


def test_popup_variable_rows_preserve_size_hints(qtbot):
    combo = ComboBox()
    qtbot.addWidget(combo)
    combo.addItems(["短行", "自定义行", "末行"])
    combo.setItemData(1, QSize(120, 68), Qt.ItemDataRole.SizeHintRole)
    combo.show()
    combo.showPopup()
    try:
        view = combo.view()
        assert view.visualRect(combo.model().index(1, 0)).height() >= 68
        assert view.visualRect(combo.model().index(0, 0)).height() < 68
    finally:
        combo.hidePopup()


def test_popup_reversal_and_reduced_motion(qtbot, monkeypatch):
    from plugins.qt_frontend.utils.motion import Animations

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    combo = ComboBox()
    qtbot.addWidget(combo)
    combo.addItems(["项目", "模型"])
    combo.resize(180, 34)
    combo.show()
    combo.showPopup()
    try:
        motion = combo._arrow_motion
        motion.setCurrentTime(motion.duration() // 2)
        progress = combo._open_progress
        assert 0 < progress < 1
        combo.hidePopup()
        assert combo._open_progress == progress
        motion.setCurrentTime(motion.duration())
        assert combo._open_progress == 0
        monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
        combo.showPopup()
        assert combo._open_progress == 1
        assert motion.state() == motion.Stopped
    finally:
        combo.hidePopup()
    assert combo._open_progress == 0
