"""大清单反选耗时。每轮都验证真实选择状态。"""

from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtWidgets import QScrollArea

from plugins.qt_frontend.widgets.model_list_edit_dialog import ModelListEditorWidget

pytestmark = pytest.mark.perf


def test_model_bulk_selection(qapp, qtbot):
    viewport = QScrollArea()
    qtbot.addWidget(viewport)
    viewport.setWidgetResizable(True)
    viewport.resize(920, 475)
    names = [f"示例模型-{i:04}" for i in range(2000)]
    editor = ModelListEditorWidget(names)
    viewport.setWidget(editor)
    viewport.show()
    qapp.processEvents()
    for keyword in ("", "00"):
        editor.searchEdit.setText(keyword)
        expected = [n for n in names if keyword in n]
        samples = []
        changes = []

        def changed():
            changes.append(1)

        editor.listWidget.itemSelectionChanged.connect(changed)
        for i in range(8):
            qapp.processEvents()
            start = perf_counter()
            editor._invert_selection()
            samples.append(1000 * (perf_counter() - start))
            assert editor._selected_names() == ([] if i % 2 else expected)
        print(f"反选 {len(expected)} 项 中位 {median(samples):.3f} ms  最慢 {max(samples):.3f} ms")
        editor.listWidget.itemSelectionChanged.disconnect(changed)
        assert len(changes) == len(samples)
