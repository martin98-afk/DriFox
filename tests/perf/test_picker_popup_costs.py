"""Qt 原生下拉和独立补全窗口，从填充或输入到首帧。"""

from itertools import cycle

import pytest

from plugins.qt_frontend.qt import ComboBox
from plugins.qt_frontend.widgets.searchable_editable_combobox import SearchableEditableComboBox
from tests.perf.test_ui_interactions import _sample

pytestmark = pytest.mark.perf


@pytest.mark.parametrize("kind", [ComboBox, SearchableEditableComboBox])
def test_open_long_popup(kind, qtbot, qapp):
    combo = kind()
    qtbot.addWidget(combo)
    combo.resize(270, 36)
    combo.show()
    rows = [f"本地模型 model-2026-{i:04d} / text" for i in range(3000)]

    def open_list():
        combo.clear()
        combo.addItems(rows)
        combo.setCurrentIndex(2500)
        combo.showPopup()
        qapp.processEvents()
        view = combo.view()
        assert view.viewport().rect().intersects(view.visualRect(view.currentIndex()))
        assert not view.grab().isNull()
        combo.hidePopup()

    _sample(kind.__name__ + " 填充、打开并定位 3000 行", open_list, qapp, rounds=16)
    if combo.isEditable():
        terms = cycle(("model", "2026"))
        completer = combo.completer()

        def complete():
            completer.setCompletionPrefix(next(terms))
            completer.complete()
            qapp.processEvents()
            assert not completer.popup().grab().isNull()
            completer.popup().hide()

        _sample("过滤并显示 3000 行补全", complete, qapp, rounds=16)
