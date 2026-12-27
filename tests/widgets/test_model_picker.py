# -*- coding: utf-8 -*-
"""服务商 + 模型两级下拉（ModelPickerRow）行为与布局回归。

覆盖两个曾经的缺陷：
1. 长模型名把控件 minimumSizeHint 撑到 490px，挤掉左侧字段名/说明列
   （label 被压成竖排单字）；
2. 合并值读写、换服务商联动、已删服务商/模型的存量保底。
"""

from __future__ import annotations

from PyQt5.QtWidgets import QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from plugins.qt_frontend.qt import BodyLabel

from plugins.qt_frontend.widgets.cards.settings.model_picker import ModelPickerRow, build_model_tree

_LONG_MODEL = "deepseek/deepseek-v4.1-flash"
_TREE = [("Command Code", [(_LONG_MODEL, True), ("gpt-6.1-sol", False)])]


def _build_row(tree=_TREE, value="") -> ModelPickerRow:
    row = ModelPickerRow(tree)
    if value:
        row.setCurrentData(value)
    return row


def test_roundtrip_and_follow_state(qapp):
    row = _build_row()
    assert row.currentData() == ""
    assert row.model_combo.isEnabled() is False

    row.setCurrentData(f"Command Code:{_LONG_MODEL}")
    assert row.currentData() == f"Command Code:{_LONG_MODEL}"
    assert row.provider_combo.currentData() == "Command Code"
    assert row.model_combo.currentData() == _LONG_MODEL
    assert row.model_combo.isEnabled() is True

    row.setCurrentData("")
    assert row.currentData() == ""
    assert row.model_combo.isEnabled() is False


def test_disabled_model_hint_is_never_an_option(qapp):
    row = _build_row([("空服务商", [])])
    assert row.model_combo.placeholderText() == "请先选择服务商"
    assert row.model_combo.count() == 0
    assert row.currentData() == ""
    row.setCurrentData("空服务商:")
    assert row.model_combo.placeholderText() == "暂无可用模型"
    assert row.model_combo.currentData() is None
    row.setCurrentData("旧模型")
    assert row.model_combo.placeholderText() == ""
    assert row.currentData() == "旧模型"


def test_set_current_data_does_not_emit(qapp):
    """回显不得触发 valueChanged（否则表单会循环写盘）。"""
    row = _build_row()
    events: list = []
    row.valueChanged.connect(events.append)
    row.setCurrentData(f"Command Code:{_LONG_MODEL}")
    assert events == []


def test_provider_switch_refills_models_and_emits(qapp):
    tree = [
        ("甲", [("m-a", True), ("m-b", False)]),
        ("乙", [("n-a", False)]),
    ]
    row = _build_row(tree, "甲:m-a")
    events: list = []
    row.valueChanged.connect(events.append)

    row.provider_combo.setCurrentIndex(row.provider_combo.findData("乙"))
    assert row.currentData() == "乙:n-a"
    assert events == ["乙:n-a"]

    row.model_combo.setCurrentIndex(row.model_combo.findData("n-a"))
    # 同一值不重复发射
    assert events == ["乙:n-a"]


def test_unknown_provider_and_model_are_preserved(qapp):
    """服务商/模型已从清单消失时保住存量配置，不静默清空。"""
    row = _build_row()
    row.setCurrentData("已删服务商:已删模型")
    assert row.currentData() == "已删服务商:已删模型"
    assert row.provider_combo.currentText() == "已删服务商"
    assert row.model_combo.currentData() == "已删模型"


def test_legacy_value_without_provider_prefix(qapp):
    row = _build_row()
    row.setCurrentData("只有模型名")
    assert row.currentData() == "只有模型名"


def test_follow_label_is_configurable(qapp):
    row = ModelPickerRow(_TREE, follow_label="跟随统一模型")
    assert row.provider_combo.itemText(0) == "跟随统一模型"


def test_long_model_name_does_not_inflate_minimum_width(qapp):
    """长模型名不得把控件最小宽度撑到挤掉左侧 label 列。"""
    row = _build_row(value=f"Command Code:{_LONG_MODEL}")
    assert row.minimumSizeHint().width() <= 200
    for combo in (row.provider_combo, row.model_combo):
        assert combo.sizePolicy().horizontalPolicy() == QSizePolicy.Ignored


def test_long_model_name_elides_and_keeps_full_value(qapp):
    """显示文本省略，但 currentText / currentData / tooltip 保留完整值。"""
    host = QWidget()
    host.resize(760, 200)
    box = QVBoxLayout(host)
    line = QHBoxLayout()
    line.setSpacing(16)
    text = QVBoxLayout()
    line.addLayout(text, 3)
    label = BodyLabel("标题生成模型", host)
    label.setWordWrap(True)
    text.addWidget(label)
    picker = ModelPickerRow(_TREE, parent=host)
    picker.setCurrentData(f"Command Code:{_LONG_MODEL}")
    line.addWidget(picker, 2)
    box.addLayout(line)
    host.show()
    qapp.processEvents()

    # label 列不再被压成竖排（原先只有 230px 宽 / 178px 高）
    assert label.width() > 300
    assert picker.width() < 400

    shown = picker.model_combo.text()
    assert shown != picker.model_combo.currentText()  # 已省略
    assert "…" in shown
    assert picker.model_combo.currentData() == _LONG_MODEL
    assert picker.model_combo.toolTip() == _LONG_MODEL
    assert picker.currentData() == f"Command Code:{_LONG_MODEL}"

    host.deleteLater()


def test_build_model_tree_skips_bad_entries():
    def list_providers():
        return [
            {"id": "p1", "display_name": "甲"},
            {"id": "p1", "display_name": "甲"},  # 重复显示名 → 只保留一份
            {"id": "", "display_name": "空 id"},
            "not-a-dict",
        ]

    def enumerate_models(pid):
        if pid == "p1":
            return [{"name": "m-a", "is_current": True}, {"name": ""}, "junk"]
        raise RuntimeError("boom")

    tree = build_model_tree(list_providers, enumerate_models)
    assert tree == [("甲", [("m-a", True)])]


def test_build_model_tree_swallows_provider_failure():
    def list_providers():
        raise RuntimeError("boom")

    assert build_model_tree(list_providers, lambda _p: []) == []

def test_unknown_selected_model_is_marked_unavailable(qapp):
    """已存模型不在可用清单（被关闭 / 服务商换模型）时，保底项要标注不可用。"""
    row = _build_row()
    row.setCurrentData("Command Code:已关闭的模型")
    assert row.currentData() == "Command Code:已关闭的模型"
    assert row.model_combo.currentText() == "已关闭的模型（不在可用列表）"


def test_plugin_picker_can_retire_during_theme_refresh(qapp, monkeypatch):
    """设置卡重建可能恰好在解析主题时释放下拉控件，延迟的回调也不能访问旧对象。"""
    from PyQt5 import sip

    row = _build_row()
    combo = row.provider_combo
    refresh = combo._sync_style
    style = combo._style

    def retire(colors):
        sheet = style(colors)
        sip.delete(row)
        return sheet

    monkeypatch.setattr(combo, "_style", retire)
    refresh()
    assert sip.isdeleted(combo)
    refresh()
