# -*- coding: utf-8 -*-
"""子智能体默认模型走插件数据目录（config.json）的闭环守卫。

设置卡与 /subagents 命令写 ``subagent_model``，管理器每次派任务时读同一个键并
交给 model.config_for 解析；空值回退当前会话模型。
"""

import importlib.util
import os
from pathlib import Path

_ROOT = os.path.abspath(".")
_MANAGER_PATH = Path(_ROOT) / "plugins" / "system-subagent" / "manager.py"


def _load_manager_module():
    spec = importlib.util.spec_from_file_location("system_subagent_manager_test", _MANAGER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_create_manager_reads_subagent_model_from_plugin_config():
    module = _load_manager_module()
    calls = []

    class _Pool(dict):
        pass

    pool = _Pool()

    def _read(key, default=""):
        calls.append((key, default))
        return "OpenAI 主号:gpt-4o" if key == "subagent_model" else default

    def _config_for(query):
        calls.append(("resolve", query))
        return {"模型名称": "gpt-4o"}

    pool["plugin.config.read"] = _read
    pool["model.config_for"] = _config_for

    manager = module.create_manager(backend=object(), caps=pool)

    assert manager._get_llm_config() == {"模型名称": "gpt-4o"}
    assert ("subagent_model", "") in calls
    assert ("resolve", "OpenAI 主号:gpt-4o") in calls


def test_create_manager_falls_back_to_current_model_when_config_empty():
    module = _load_manager_module()

    class _Pool(dict):
        pass

    pool = _Pool()
    pool["plugin.config.read"] = lambda key, default="": ""
    pool["model.config"] = lambda: {"模型名称": "current"}

    manager = module.create_manager(backend=object(), caps=pool)

    assert manager._get_llm_config() == {"模型名称": "current"}


def test_manifest_declares_model_field_in_plugin_config_schema():
    import json

    manifest = json.loads(
        (Path(_ROOT) / "plugins" / "system-subagent" / ".drifox-plugin" / "plugin.json").read_text(
            encoding="utf-8"
        )
    )
    field = manifest["config_schema"]["fields"][0]

    assert field["key"] == "subagent_model"
    assert field["type"] == "model"
    assert field["default"] == ""
    assert "plugin.config.read" in manifest["capabilities"]
    assert "plugin.config.write" in manifest["capabilities"]
    assert "config.read" in manifest["capabilities"]
    assert "config.write" in manifest["capabilities"]


def _load_command_handler():
    import importlib

    ui_pkg = "system_subagent_ui_pkg"
    ui_path = Path(_ROOT) / "plugins" / "system-subagent" / "ui"
    init_path = ui_path / "__init__.py"
    if ui_pkg not in __import__("sys").modules:
        spec = importlib.util.spec_from_file_location(ui_pkg, init_path, submodule_search_locations=[str(ui_path)])
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        __import__("sys").modules[ui_pkg] = module
        spec.loader.exec_module(module)
    return importlib.import_module(f"{ui_pkg}.command_handler")


def _migration_env(monkeypatch, *, plugin_value="", legacy_value=""):
    """迁移用的假能力池：读写都记在内存里，不碰真实磁盘。"""
    handler = _load_command_handler()
    state = {"plugin": plugin_value, "legacy": legacy_value, "reads": [], "writes": []}

    class _Pool(dict):
        pass

    pool = _Pool()

    def _plugin_read(key, default=""):
        state["reads"].append(("plugin", key))
        return state["plugin"] if key == "subagent_model" else default

    def _plugin_write(key, value, save=True):
        state["writes"].append(("plugin", key, value))
        if key == "subagent_model":
            state["plugin"] = value
        return True

    def _config_read(key, default=""):
        state["reads"].append(("config", key))
        return state["legacy"] if key == "llm_subagent_default_model" else default

    def _config_write(key, value, save=True):
        state["writes"].append(("config", key, value))
        if key == "llm_subagent_default_model":
            state["legacy"] = value
        return True

    pool["plugin.config.read"] = _plugin_read
    pool["plugin.config.write"] = _plugin_write
    pool["config.read"] = _config_read
    pool["config.write"] = _config_write

    monkeypatch.setattr(
        "drifox_zero.sdk.pool_for", lambda *a, **k: pool
    )
    return handler, state


def test_migrate_legacy_default_model(monkeypatch):
    handler, state = _migration_env(monkeypatch, legacy_value="OpenAI 主号:gpt-4o")

    handler._migrate_legacy_default_model()

    assert state["plugin"] == "OpenAI 主号:gpt-4o"
    assert state["legacy"] == ""
    assert ("plugin", "subagent_model", "OpenAI 主号:gpt-4o") in state["writes"]
    assert ("config", "llm_subagent_default_model", "") in state["writes"]


def test_migrate_skips_when_plugin_config_already_set(monkeypatch):
    handler, state = _migration_env(
        monkeypatch, plugin_value="MiniMax:MiniMax-M2.7", legacy_value="OpenAI 主号:gpt-4o"
    )

    handler._migrate_legacy_default_model()

    assert state["writes"] == []
    assert state["legacy"] == "OpenAI 主号:gpt-4o"


def test_migrate_skips_when_legacy_value_empty(monkeypatch):
    handler, state = _migration_env(monkeypatch)

    handler._migrate_legacy_default_model()

    assert state["writes"] == []


def test_tier_fields_save_and_reopen(qapp, tmp_path, monkeypatch):
    import json

    from plugins.extension_host.contracts.plugin_config import parse_config_schema
    from plugins.runtime_bridge.contracts.subagent import MODEL_TIERS
    from plugins.extension_host.managers.plugin_config_store import PluginConfigStore
    from plugins.extension_host.registries.plugin_config_registry import PluginConfigRegistry
    from plugins.qt_frontend.widgets.cards.settings.plugin_config_form import PluginConfigForm

    registry = PluginConfigRegistry()
    monkeypatch.setattr(PluginConfigRegistry, "get_instance", lambda: registry)
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: str(tmp_path))
    monkeypatch.setattr(
        PluginConfigForm, "_load_model_tree", lambda self: [("P", [("M", False)])]
    )
    manifest = json.loads((_MANAGER_PATH.parent / ".drifox-plugin/plugin.json").read_text(encoding="utf-8"))
    schema = parse_config_schema("system-subagent", manifest["config_schema"])
    assert schema is not None
    registry.register(schema)
    form = PluginConfigForm("system-subagent")
    switch = form._rows["tiered_models"]
    assert not switch.isChecked()
    switch.setChecked(True)
    for tier in MODEL_TIERS:
        picker = form._rows[f"model_{tier}"].provider_combo
        assert picker.currentText() == "跟随统一模型"
        picker.setCurrentIndex(1)
    reopened = PluginConfigForm("system-subagent")
    assert reopened._rows["tiered_models"].isChecked()
    for tier in MODEL_TIERS:
        assert reopened._rows[f"model_{tier}"].currentData() == "P:M"
    reopened._rows["tiered_models"].setChecked(False)
    assert PluginConfigStore().get("system-subagent", "model_top") == "P:M"


def test_model_profiles_card_writes_through_two_argument_capability(qapp, monkeypatch):
    import json

    import importlib

    _load_command_handler()
    model_profiles_card = importlib.import_module("system_subagent_ui_pkg.model_profiles_card")

    values = {"tiered_models": False, "subagent_model": "", "model_profiles": ""}
    writes = []

    def read(key, default=""):
        return values.get(key, default)

    def write(key, value):
        writes.append((key, value))
        values[key] = value
        return True

    def caps_for(capability, **_kwargs):
        return {
            "plugin.config.read": read,
            "plugin.config.write": write,
        }.get(capability)

    monkeypatch.setattr(model_profiles_card, "caps_for", caps_for)
    monkeypatch.setattr(model_profiles_card.ModelProfilesCard, "_load_model_tree", lambda _self: [])

    card = model_profiles_card.ModelProfilesCard()

    values.update(subagent_model="Demo:fast", model_top="Demo:fast")
    card.sync_assistant_changes({"plugin_name": "system-subagent", "source": "assistant"})
    assert not writes and card._unified.currentData() == "Demo:fast"
    assert card.reveal_setting("model_top").currentData() == "Demo:fast"

    # 新建：编辑行出现 → 填 ID/名称 → 保存，列表与配置同步
    card._start_add()
    assert card._editor is not None
    from PyQt5.QtCore import Qt
    from PyQt5.QtTest import QTest

    card.resize(352, 850)
    card.show()
    qapp.processEvents()
    assert card.width() <= 352 and card._editor._name.width() >= 100
    card._editor._id_edit.setText("top")
    card._editor._name.setText("编码")
    card._editor._desc.setText("前端实现")
    QTest.keyClick(card._editor._desc, Qt.Key_Return)
    assert card._editor._id_edit.selectedText() == "top" and card._error.isVisible()
    card._editor._id_edit.setText("coding")
    QTest.keyClick(card._editor._id_edit, Qt.Key_Return)
    assert card._editor is None and not card._error.isVisible()
    card.hide()
    profiles = json.loads(values["model_profiles"])
    assert [p["id"] for p in profiles] == ["top", "high", "medium", "basic", "coding"]
    assert ("model_profiles", values["model_profiles"]) in writes

    # 非法 ID / 重复 ID 不落库
    before = values["model_profiles"]
    card._commit_new({"id": "Bad ID", "label": "", "description": "", "model": ""})
    assert values["model_profiles"] == before
    card._commit_new({"id": "coding", "label": "", "description": "", "model": ""})
    assert values["model_profiles"] == before

    # 删除按 ID，删中间行不会误删后续行
    card._remove_profile("high")
    profiles = json.loads(values["model_profiles"])
    assert [p["id"] for p in profiles] == ["top", "medium", "basic", "coding"]
    assert card._rows_layout.count() == len(profiles)

    # 至少保留一条：全删会被拒
    for profile_id in [p["id"] for p in profiles][:-1]:
        card._remove_profile(profile_id)
    card._remove_profile(profiles[-1]["id"])
    assert len(json.loads(values["model_profiles"])) == 1

    # 对话新增档案和修改开关时，设置卡应更新并保留用户手上的新建草稿。
    card._start_add()
    card._editor._id_edit.setText("draft")
    latest = json.loads(values["model_profiles"])
    latest.append(dict(id="audit", label="审查", description="审查代码", model="Demo:fast"))
    values.update(tiered_models=True, model_profiles=json.dumps(latest))
    before = len(writes)
    card.sync_assistant_changes({"plugin_name": "system-subagent", "source": "assistant"})
    assert len(writes) == before and card._enabled.isChecked()
    assert card._editor._id_edit.text() == "draft"
    assert card.reveal_setting("model_audit").currentData() == "Demo:fast"
    assert [p["id"] for p in card._profiles] == [p["id"] for p in latest]


def test_list_model_profiles_hides_models_and_respects_toggle():
    """工具侧只需 id/名称/场景；分级关闭时一律不给档案。"""
    import json

    module = _load_manager_module()
    manager = module.SubAgentManager(agent_manager=None, tool_resources=None, get_llm_config=lambda: {})
    raw = json.dumps(
        [{"id": "coding", "label": "编码", "description": "前端实现", "model": "Provider:secret-model"}]
    )
    values = {"tiered_models": True, "model_profiles": raw}
    manager._plugin_config_read = lambda key, default=None: values.get(key, default)

    catalog = manager.list_model_profiles()

    assert catalog == {
        "enabled": True,
        "profiles": [{"id": "coding", "label": "编码", "description": "前端实现"}],
    }

    values["tiered_models"] = False
    assert manager.list_model_profiles() == {"enabled": False, "profiles": []}
