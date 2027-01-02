"""插件自动表单的回显、失焦保存和动作弹窗。"""

import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5 import sip
from PyQt5.QtWidgets import QAbstractButton

from plugins.extension_host.contracts.plugin_config import parse_config_schema
from plugins.extension_host.managers.plugin_config_store import PluginConfigStore
from plugins.extension_host.registries.plugin_config_registry import PluginConfigRegistry
from plugins.qt_frontend import dependencies
from plugins.qt_frontend.widgets.cards.settings.plugin_config_card import PluginConfigCard, ToolActionDialog
from plugins.qt_frontend.widgets.cards.settings.plugin_config_form import PluginConfigForm, evaluate_config_status

_NAME = "form-test"


def _register(fields):
    spec = parse_config_schema(_NAME, {"fields": fields})
    assert spec is not None
    PluginConfigRegistry.get_instance().register(spec)
    return spec


@pytest.fixture
def schema(monkeypatch, tmp_path):
    registry = PluginConfigRegistry()
    monkeypatch.setattr(PluginConfigRegistry, "get_instance", staticmethod(lambda: registry))
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(dependencies, "event_bus", Mock())
    fields = [
        {"key": "message", "type": "textarea", "default": "  保留\r\n缩进\n"},
        {"key": "name", "type": "text", "label": "名字", "default": "  稿件  ", "required": True},
        {"key": "enabled", "type": "bool", "env": "DRIFOX_FORM_ENABLED"},
        {"key": "count", "type": "number", "required": True, "default": 0},
        {"key": "action", "type": "action", "label": "刷新资料", "action": {"tool": "load_profile"}},
    ]
    monkeypatch.delenv("DRIFOX_FORM_ENABLED", raising=False)
    return _register(fields)


def test_echo_uses_one_read_and_zero_is_a_valid_number(qtbot, schema, monkeypatch):
    read = Mock(return_value={})
    monkeypatch.setattr(PluginConfigStore, "_read_raw", read)
    form = PluginConfigForm(_NAME)
    qtbot.addWidget(form)
    read.assert_called_once_with(_NAME)
    assert form._rows["count"].value() == 0
    assert evaluate_config_status(_NAME) == ("ok", [])


@pytest.mark.parametrize("key", ["name", "message"])
def test_focus_out_keeps_external_values_and_whitespace(qtbot, schema, key):
    form = PluginConfigForm(_NAME)
    qtbot.addWidget(form)
    store = PluginConfigStore()
    assert store.set_values(_NAME, {key: "外部刚改过"})
    changed = Mock()
    form.valueChanged.connect(changed)
    row = form._rows[key]
    row.editingFinished.emit()
    assert store.get(_NAME, key) == "外部刚改过"
    changed.assert_not_called()
    if key == "message":
        row.setPlainText("新内容")
    else:
        row.setText("新内容")
    row.editingFinished.emit()
    row.editingFinished.emit()
    assert store.get(_NAME, key) == "新内容"
    changed.assert_called_once_with(key)


def test_failed_switch_write_and_env_override_restore_actual_value(qtbot, schema, monkeypatch):
    form = PluginConfigForm(_NAME)
    qtbot.addWidget(form)
    changed = Mock()
    form.valueChanged.connect(changed)
    switch = form._rows["enabled"]
    with monkeypatch.context() as failed:
        failed.setattr(PluginConfigStore, "set_values", lambda *_, **kwargs: False)
        switch.setChecked(True)
        assert not switch.isChecked()
        changed.assert_not_called()
    monkeypatch.setenv("DRIFOX_FORM_ENABLED", "no")
    switch.setChecked(True)
    assert not switch.isChecked()
    changed.assert_called_once_with("enabled")


def test_localized_header_tracks_required_status(qtbot, schema, monkeypatch):
    fake = SimpleNamespace(manifest={"display_name": {"zh": "示例插件"}}, icon_config=None)
    pm = SimpleNamespace(is_initialized=lambda: True, get_plugin=lambda _: fake)
    monkeypatch.setattr("plugins.extension_host.services.settings_ui._manager", lambda: pm)
    assert PluginConfigStore().set_values(_NAME, {"name": " "})
    card = PluginConfigCard(_NAME)
    qtbot.addWidget(card)
    header = card.card.contentLabel
    assert header.text() == "示例插件 · 5 项配置 · 待填 1 项"
    card._rows["name"].setText("已填写")
    card._rows["name"].editingFinished.emit()
    assert header.text() == "示例插件 · 5 项配置"


def test_action_uses_declared_tool_once_and_refreshes_form(qtbot, schema, monkeypatch):
    calls = []

    def action(plugin, spec, cancelled, emit):
        calls.append((plugin, spec, threading.current_thread() is threading.main_thread()))
        assert PluginConfigStore().set_values(plugin, {"name": "已更新"})
        return "done", "刷新成功"

    monkeypatch.setattr(dependencies, "settings_action", action)
    form = PluginConfigForm(_NAME)
    qtbot.addWidget(form)
    button = form.search_target("action", "刷新资料")
    assert isinstance(button, QAbstractButton)
    button.click()
    button.click()
    dialog = form.findChild(ToolActionDialog)
    assert dialog is not None
    qtbot.waitUntil(lambda: form._rows["name"].text() == "已更新")
    assert calls == [(_NAME, schema.get_field("action").action, False)]
    assert "刷新成功" in dialog._status_label.text()
    dialog.accept()
    qtbot.waitUntil(lambda: sip.isdeleted(dialog))
    assert dialog not in ToolActionDialog._instances


@pytest.mark.parametrize("destroy_parent", [False, True])
def test_action_stops_when_rejected_or_parent_unloads(qtbot, schema, monkeypatch, destroy_parent):
    started = threading.Event()
    cancelled = threading.Event()

    def action(plugin, spec, stop, emit):
        started.set()
        if stop.wait(3):
            cancelled.set()
        return "stopped", "已取消"

    monkeypatch.setattr(dependencies, "settings_action", action)
    form = PluginConfigForm(_NAME)
    qtbot.addWidget(form)
    button = form.search_target("action", "刷新资料")
    assert isinstance(button, QAbstractButton)
    button.click()
    dialog = form.findChild(ToolActionDialog)
    assert dialog is not None
    qtbot.waitUntil(started.is_set)
    if destroy_parent:
        form.deleteLater()
    else:
        dialog.reject()
    qtbot.waitUntil(cancelled.is_set, timeout=1500)
    qtbot.waitUntil(lambda: sip.isdeleted(dialog))
    assert dialog not in ToolActionDialog._instances


def test_unloading_field_cannot_overwrite_replacement(qtbot, schema):
    form = PluginConfigForm(_NAME)
    qtbot.addWidget(form)
    field = form._rows["name"]
    field.setText("旧表单正在编辑的值")
    _register([{"key": "name", "type": "text", "hidden": True}])
    store = PluginConfigStore()
    assert store.set_values(_NAME, {"name": "新插件内部状态"})
    form.echo()
    assert field.text() == "旧表单正在编辑的值"
    field.editingFinished.emit()
    assert store.get(_NAME, "name") == "新插件内部状态"


def test_number_larger_than_spinbox_clamps_without_changing_storage(qtbot, schema):
    store = PluginConfigStore()
    oversized = str(10**60)
    assert store.set_values(_NAME, {"count": oversized})
    form = PluginConfigForm(_NAME)
    qtbot.addWidget(form)
    row = form._rows["count"]
    assert row.value() == row.maximum()
    assert store.get(_NAME, "count") == oversized


def test_switch_only_status_skips_file_reads(schema, monkeypatch):
    read = Mock(return_value={})
    monkeypatch.setattr(PluginConfigStore, "_read_raw", read)
    _register([{"key": "on", "type": "bool"}])
    assert evaluate_config_status(_NAME) == ("ok", [])
    read.assert_not_called()


def test_unbounded_schema_numbers_fit_qt(qtbot, schema):
    enormous = 10**60
    fields = [{"key": "size", "type": "number", "min": -enormous, "max": enormous, "step": enormous}]
    _register(fields)
    form = PluginConfigForm(_NAME)
    qtbot.addWidget(form)
    row = form._rows["size"]
    assert (row.minimum(), row.maximum(), row.singleStep()) == (-(2**31), 2**31 - 1, 2**31 - 1)


def test_replaced_action_cannot_run_from_old_form(qtbot, schema):
    form = PluginConfigForm(_NAME)
    qtbot.addWidget(form)
    button = form.search_target("action", "刷新资料")
    _register([{"key": "action", "type": "text"}])
    button.click()
    assert form.findChild(ToolActionDialog) is None
