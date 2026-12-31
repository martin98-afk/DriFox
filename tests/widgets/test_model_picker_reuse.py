"""模型切换只动选中位置，服务商变更和临时回显项仍准确更新。"""

from PyQt5.QtCore import QPersistentModelIndex
from PyQt5.QtTest import QSignalSpy

from plugins.qt_frontend.widgets.cards.settings.model_picker import ModelPickerRow


def _picker(qtbot):
    row = ModelPickerRow(
        [
            ("甲", [("一", False), ("二", True), ("三", False)]),
            ("乙", [("三", False), ("一", False)]),
            ("丙", []),
        ],
        compact=True,
    )
    qtbot.addWidget(row)
    return row


def test_model_selection_echo_keeps_rows_and_external_signal_blocks(qtbot):
    row = _picker(qtbot)
    row.setCurrentData("甲:一")
    model = row.model_combo.model()
    anchor = QPersistentModelIndex(model.index(1, 0))
    changes = QSignalSpy(row.valueChanged)
    row.provider_combo.blockSignals(True)
    row.model_combo.blockSignals(True)
    for name in ("一", "二", "三"):
        row.setCurrentData(f"甲:{name}")
        assert row.currentData() == f"甲:{name}"
        assert row.model_combo.toolTip() == name
        assert anchor.isValid()
    assert row.provider_combo.signalsBlocked()
    assert row.model_combo.signalsBlocked()
    assert not changes


def test_provider_defaults_to_current_and_model_tooltip_tracks_choice(qtbot):
    row = _picker(qtbot)
    changes = QSignalSpy(row.valueChanged)
    row.provider_combo.setCurrentIndex(1)
    assert row.currentData() == "甲:二"
    assert row.model_combo.currentText() == "二（当前）"
    row.model_combo.setCurrentIndex(2)
    assert row.model_combo.toolTip() == "三"
    row.provider_combo.setCurrentIndex(2)
    assert row.currentData() == "乙:三"
    assert row.model_combo.findData("一") == 1
    assert list(changes) == [["甲:二"], ["甲:三"], ["乙:三"]]


def test_model_tooltip_tracks_manual_change(qtbot):
    row = _picker(qtbot)
    row.setCurrentData("甲:一")
    row.model_combo.setCurrentIndex(1)
    assert row.model_combo.toolTip() == "二"


def test_unavailable_row_is_temporary_and_legacy_value_remains_readable(qtbot):
    row = _picker(qtbot)
    for provider, name in (("甲", "关闭:3"), ("甲", "旧值"), ("乙", "旧值"), ("已删", "旧值")):
        row.setCurrentData(f"{provider}:{name}")
        assert row.model_combo.currentText() == f"{name}（不在可用列表）"
        assert row.currentData() == f"{provider}:{name}"
        assert row.model_combo.count() == len(row._tree.get(provider, ())) + 1
        row.setCurrentData("甲:二")
        assert row.model_combo.count() == 3 and row.model_combo.findData(name) == -1
    row.setCurrentData("旧模型")
    assert row.model_combo.count() == 1 and row.model_combo.currentText() == "旧模型"
    row.setCurrentData("丙:")
    assert not row.model_combo.count() and not row.model_combo.isEnabled()
    assert row.model_combo.placeholderText() == "暂无可用模型"
    row.setCurrentData("")
    assert row.model_combo.isHidden()


def test_new_selection_does_not_accumulate_stale_provider_rows(qtbot):
    row = _picker(qtbot)
    for i in range(10):
        row.setCurrentData(f"旧服务商{i}:旧模型")
        assert row.provider_combo.count() == 5
    row.setCurrentData("甲:已删")
    assert row.provider_combo.count() == 4
    row.model_combo.setCurrentIndex(1)
    row.setCurrentData(row.currentData())
    assert row.currentData() == "甲:一"
    assert row.model_combo.count() == 3
