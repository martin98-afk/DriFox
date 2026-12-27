"""选模浮层首次接入、已有供应商和可选模型间切换，验证实际键盘事件。"""

import pytest
from PyQt5.QtCore import Qt

pytestmark = pytest.mark.ui


def test_model_picker_setup(ui_app, qtbot, ui_capture):
    from plugins.qt_frontend.widgets.cards.settings.model_selector_card import ModelSelectorCardContent

    picker = ModelSelectorCardContent()
    qtbot.addWidget(picker)
    picker.resize(540, 180)
    picker.set_providers_data([], "", "")
    picker.show()
    qtbot.waitUntil(lambda: picker._ready and picker._web_height > 0, timeout=10000)
    view = picker._view

    def read(js):
        values = []
        view.runJavaScript(js, values.append)
        qtbot.waitUntil(lambda: bool(values))
        return values[0]

    def focused():
        return read("document.activeElement.textContent")

    qtbot.waitUntil(lambda: focused() == "添加供应商")
    assert read("document.getElementById('search').offsetWidth") == 0
    ui_capture(picker, "picker-setup")
    with qtbot.waitSignal(picker.addRequested):
        qtbot.keyClick(view, Qt.Key_Return)
    picker.set_providers_data([("示例", [], True)], "示例", "")
    qtbot.waitUntil(lambda: focused() == "去启用模型")
    ui_capture(picker, "picker-enable")
    with qtbot.waitSignal(picker.editRequested) as edit:
        qtbot.keyClick(view, Qt.Key_Return)
    assert edit.args == ["示例"]
    picker.set_providers_data([("示例", ["alpha", "beta"], True)], "示例", "alpha")
    qtbot.waitUntil(lambda: read("document.activeElement.id") == "search")
    qtbot.keyClicks(view, "beta")
    qtbot.waitUntil(lambda: read("document.getElementById('count').textContent") == "1")
    ui_capture(picker, "picker-results")
    with qtbot.waitSignal(picker.modelSelected) as selection:
        qtbot.keyClick(view, Qt.Key_Return)
    assert selection.args == ["示例", "beta"]
