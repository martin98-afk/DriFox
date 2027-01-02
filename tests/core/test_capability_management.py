"""AI 接管的实际注册、授权、用户优先级及钩子写入边界。"""

import json
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.tool_backend.runtime import capability_management as service
from plugins.tool_backend.loaders.plugin_tool_loader import _PluginRegistryProxy
from plugins.tool_backend.toolkit.registry import ToolRegistry
from plugins.tool_backend.toolkit.tool_loading import project_tools


@pytest.fixture
def env(monkeypatch, tmp_path):
    cfg = SimpleNamespace(
        ai_capability_management=SimpleNamespace(value=True),
        ai_capability_state=SimpleNamespace(value={}),
        llm_enabled_skills=SimpleNamespace(value=["mine"]),
        pinned_tools=SimpleNamespace(value=[]),
        tool_loading=SimpleNamespace(value="auto"),
        set=lambda item, value, save: setattr(item, "value", value),
    )
    registry = ToolRegistry()
    module = import_module("plugins.capability-manager.tools.manage")
    monkeypatch.setattr(module, "caps_for", lambda *a, **k: lambda key, default: cfg.ai_capability_management.value)
    module.register(_PluginRegistryProxy(registry, "capability-manager"))
    pm = Mock()
    pm.disabled_keys.return_value = frozenset()
    pm.get_global_hooks_file.return_value = tmp_path / "hooks.json"
    monkeypatch.setattr("plugins.extension_host.managers.plugin_manager.PluginManager.get_instance", lambda: pm)
    monkeypatch.setattr("plugins.foundation.utils.config.Settings.get_instance", lambda: cfg)
    monkeypatch.setattr(ToolRegistry, "get_instance", lambda: registry)
    monkeypatch.setattr("plugins.foundation.utils.utils.get_local_skills", lambda: [{"name": "mine"}, {"name": "docs"}])
    monkeypatch.setattr("plugins.qt_frontend.window_registry.alive_window_instances", lambda: [])
    return cfg, registry, pm


def invoke(env, action, kind="", name="", denied=(), **kw):
    _, registry, _ = env
    ctx = {"capabilities": {"capability.manage": service.manage}, "denied_tools": denied}
    return registry.get("manage_capabilities").impl(ctx, action=action, kind=kind, name=name, **kw)


def test_takeover_is_opt_in_and_checked_again_on_dispatch(env):
    cfg, registry, pm = env
    schema = registry.get("manage_capabilities").schema
    assert project_tools([schema], cfg) == [schema]
    cfg.ai_capability_management.value = False
    assert project_tools([schema], cfg) == []
    assert not invoke(env, "pin", "skill", "docs").success
    assert not invoke(env, "list").success
    assert cfg.llm_enabled_skills.value == ["mine"]
    pm.set_item_enabled.assert_not_called()


def test_skill_and_tool_pins_respect_user_choices(env):
    cfg, registry, _ = env
    registry.register("wiki", {"function": {"name": "wiki"}}, danger="safe", source="plugin:docs")
    assert not invoke(env, "unpin", "skill", "mine").success
    assert not invoke(env, "pin", "skill", "missing").success
    assert invoke(env, "pin", "skill", "docs").success
    assert invoke(env, "pin", "skill", "docs").success
    assert cfg.llm_enabled_skills.value == ["mine", "docs"]
    assert invoke(env, "unpin", "skill", "docs").success
    assert not invoke(env, "pin", "tool", "wiki", denied={"wiki"}).success
    assert invoke(env, "pin", "tool", "wiki").success
    assert cfg.pinned_tools.value == ["wiki"]
    assert not invoke(env, "disable", "tool", "wiki").success
    assert invoke(env, "unpin", "tool", "wiki").success
    service.manual_override(cfg, "tool", "wiki")
    assert not invoke(env, "pin", "tool", "wiki").success
    assert cfg.pinned_tools.value == []


def test_list_favorites_by_installed_name_and_ownership(env, monkeypatch):
    cfg, _, _ = env
    installed = [{"name": "mine"}, {"name": "docs", "qualified_name": "office:docs"}]
    monkeypatch.setattr("plugins.foundation.utils.utils.get_local_skills", lambda: installed)

    def listed(name="", denied=()):
        return json.loads(invoke(env, "list", "skill", name, denied).content)

    assert invoke(env, "pin", "skill", "office:docs").success
    assert listed() == {"常用技能": ["mine", "docs"], "本页可由 AI 移出的技能": ["docs"]}
    assert listed("office:docs") == listed("docs") == {"常用技能": ["docs"], "本页可由 AI 移出的技能": ["docs"]}
    assert listed("other:docs")["常用技能"] == []
    for denied in ({"skill"}, {"docs"}, {"office:docs"}):
        assert listed("docs", denied)["常用技能"] == []
        assert not invoke(env, "unpin", "skill", "office:docs", denied).success
    assert invoke(env, "unpin", "skill", "docs").success
    assert listed()["本页可由 AI 移出的技能"] == []
    assert cfg.llm_enabled_skills.value == ["mine"]


def test_ai_tool_management_only_changes_pins(env):
    cfg, registry, pm = env
    registry.register("wiki", {"function": {"name": "wiki"}}, danger="safe", source="plugin:docs")
    assert not invoke(env, "enable", "tool", "user-disabled").success
    assert not invoke(env, "disable", "tool", "wiki").success
    assert registry.has("wiki")
    assert invoke(env, "pin", "tool", "wiki").success
    assert invoke(env, "unpin", "tool", "wiki").success
    assert registry.has("wiki")
    assert cfg.pinned_tools.value == []
    pm.set_item_enabled.assert_not_called()


def test_prompt_hook_create_edit_disable_and_reload(env, monkeypatch):
    from plugins.hook_dispatch.core.hooks.hook_manager import HookManager

    cfg, _, pm = env
    path = pm.get_global_hooks_file()
    hm = HookManager()
    backend = SimpleNamespace(hook_manager=hm)
    monkeypatch.setattr(
        "plugins.session_backend.core.conversation.backend.ChatBackend.active_instances", lambda: (backend,)
    )
    assert invoke(env, "save", "hook", "tests", body="完成后运行测试").success
    assert invoke(env, "save", "hook", "tests", event="PostToolUse", matcher="Edit", body="检查变更").success
    hooks = json.loads(path.read_text(encoding="utf-8"))["hooks"]
    assert hooks["SessionStart"] == []
    assert hooks["PostToolUse"][0]["hooks"][0]["prompt"] == "检查变更"
    assert hm.get_all_hooks_grouped()["user"]["PostToolUse"][0]["command"] == "检查变更"
    assert invoke(env, "disable", "hook", "ai-tests").success
    assert not hm.get_all_hooks_grouped()["user"]["PostToolUse"][0]["enabled"]
    assert invoke(env, "enable", "hook", "ai-tests").success
    assert hm.get_all_hooks_grouped()["user"]["PostToolUse"][0]["enabled"]


@pytest.mark.parametrize("kind", ["command", "http", "python"])
def test_executable_and_user_hook_is_review_only(env, monkeypatch, kind):
    _, _, pm = env
    ui = Mock()
    monkeypatch.setattr("plugins.qt_frontend.ui_plugin_registry.UIPluginRegistry.get_instance", lambda: ui)
    result = invoke(env, "save", "hook", "sync", hook_type=kind, body="示例草稿")
    assert result.success and "尚未生效" in result.content
    ui.get_floating_card_widget.return_value.open_hook_draft.assert_called_once()
    assert not pm.get_global_hooks_file().exists()
    assert invoke(env, "save", "hook", "mine", body="原文").success
    service.manual_override(env[0], "hook", "ai-mine")
    assert "草稿" in invoke(env, "save", "hook", "mine", body="修改").content
    assert "原文" in pm.get_global_hooks_file().read_text(encoding="utf-8")


def test_corrupt_config_is_never_overwritten(env):
    from tools.eol_guard import write_text_keep_eol

    path = env[2].get_global_hooks_file()
    write_text_keep_eol(path, "{invalid")
    assert not invoke(env, "save", "hook", "check", body="检查").success
    assert path.read_text(encoding="utf-8") == "{invalid"


def test_switch_removes_registration_search_alias_and_forwarding(monkeypatch, qapp):
    from pathlib import Path

    from plugins.tool_backend.loaders import plugin_tool_loader as loader
    from drifox_zero.capabilities.bootstrap import ensure_registered
    from drifox_zero.capabilities.registry import CapabilityRegistry

    cfg = SimpleNamespace(
        ai_capability_management=SimpleNamespace(value=False),
        ai_capability_state=SimpleNamespace(value={}),
        disabled_plugin_components=SimpleNamespace(value=[]),
        set=lambda item, value, save: setattr(item, "value", value),
    )
    registry = ToolRegistry()
    watcher = loader.PluginToolWatcher(registry, roots=[Path(__file__).resolve().parents[2] / "plugins"])
    ensure_registered("ui")
    ensure_registered("tool")
    pool_registry = CapabilityRegistry.get_instance()
    monkeypatch.setattr(pool_registry, "resolve_declared", lambda *a, **k: {"config.read", "capability.manage"})
    monkeypatch.setattr(loader, "ensure_plugin_tool_watcher", lambda: watcher)
    monkeypatch.setattr(loader, "_is_plugin_enabled", lambda _: True)
    monkeypatch.setattr(loader, "_is_plugin_load_blocked", lambda _: False)
    monkeypatch.setattr(ToolRegistry, "get_instance", lambda: registry)
    monkeypatch.setattr("plugins.foundation.utils.config.Settings.get_instance", lambda: cfg)
    assert watcher.reload_plugin("capability-manager")
    assert not registry.has("manage_capabilities")
    service.set_management_enabled(cfg, True)
    assert cfg.ai_capability_management.value is True
    entry = registry.get("manage_capabilities")
    assert entry is not None and callable(entry.impl)
    assert entry.source == "plugin:capability-manager" and entry.danger == "dangerous"
    pool = pool_registry.build_pool(surface="tool", host=None, plugin="capability-manager")
    from drifox_zero.capabilities.pool import CapabilityDenied

    # 无论是否绑定执行器，已获取的管理能力都必须随停用失效。
    bound = pool_registry.build_pool(surface="tool", host=object(), plugin="capability-manager")
    saved = [view["capability.manage"] for view in (pool, bound)]
    for manage in saved:
        assert "AI 接管未授权" in manage({"action": "list"}, denied={"manage_capabilities"}).error
    other = pool_registry.build_pool(surface="tool", host=None, plugin="other")
    assert other["capability.manage"] is None
    service.set_management_enabled(cfg, False)
    for manage in saved:
        with pytest.raises(CapabilityDenied) as exc:
            manage({"action": "list"})
        assert exc.value.reason == "disposed"
    assert not registry.has("manage_capabilities")
    assert not any(t.name == "manage_capabilities" for t in registry.list())
    assert not any("ManageCapabilities" in (t.aliases or []) for t in registry.list())
    from plugins.foundation.capabilities.ui_core import _config_write

    assert not _config_write(None)("ai_capability_management", True)
    assert not _config_write(None)("ai_capability_state", {"hook:mine": "owned"})
    assert not entry.impl({"capabilities": pool}, action="list").success


def test_ai_hook_lifecycle_and_dry_run(env):
    args = {"event": "PostToolUse", "matcher": "Edit", "body": "检查关联测试"}
    assert invoke(env, "save", "hook", "tests", **args).success
    assert not invoke(env, "save", "hook", "repeat", **args).success
    inventory = json.loads(invoke(env, "list").content)["自定义钩子"]
    assert len(inventory) == 1 and inventory[0]["editable"] and inventory[0]["body"] == args["body"]
    path = env[2].get_global_hooks_file()
    before = path.read_bytes()
    for event, sample, expected in [
        ("PostToolUse", "edit", True),
        ("PostToolUse", "Read", False),
        ("PreToolUse", "Edit", False),
    ]:
        check = invoke(env, "check", "hook", "tests", event=event, sample=sample)
        assert json.loads(check.content) == {"matched": expected, "would_run": expected}
    assert before == path.read_bytes()
    assert invoke(env, "disable", "hook", "tests").success
    check = invoke(env, "check", "hook", "tests", sample="Edit")
    assert json.loads(check.content) == {"matched": True, "would_run": False}
    assert invoke(env, "remove", "hook", "tests").success
    assert json.loads(invoke(env, "list").content)["自定义钩子"] == []


def test_manual_hook_edit_on_disk_revokes_ownership(env, monkeypatch):
    from tools.eol_guard import write_text_keep_eol

    assert invoke(env, "save", "hook", "tests", body="原始指令").success
    path = env[2].get_global_hooks_file()
    write_text_keep_eol(path, path.read_text(encoding="utf-8").replace("原始指令", "个人指令"))
    before = path.read_bytes()
    assert "个人指令" not in invoke(env, "list").content
    assert not invoke(env, "remove", "hook", "tests").success
    assert not invoke(env, "check", "hook", "tests").success
    ui = Mock()
    monkeypatch.setattr("plugins.qt_frontend.ui_plugin_registry.UIPluginRegistry.get_instance", lambda: ui)
    assert "草稿" in invoke(env, "save", "hook", "tests", body="建议").content
    assert path.read_bytes() == before


@pytest.fixture(scope="module")
def reminder_runtime():
    """先通过真实插件发现解析运行时，避免 env 的能力管理替身接管冷启动扫描。"""
    from plugins.runtime_service.registries.agent_runtime_registry import resolve_runtime

    return resolve_runtime(None, override="fox-runtime")


def test_end_reminder_from_empty_list_to_worker_injection(env, monkeypatch, reminder_runtime):
    from pathlib import Path

    from plugins.hook_dispatch.core.hooks.hook_manager import HookManager
    from tests.runtime_probe import runtime_port
    from tests.core.test_tool_resources_plugin_dispatch import _new_resources

    path = Path(__file__).resolve().parents[2] / "plugins/capability-manager/.drifox-plugin/plugin.json"
    env[2].get_plugin.return_value = SimpleNamespace(manifest=json.loads(path.read_text(encoding="utf-8")))
    env[2].get_global_hooks_file.return_value = env[2].get_global_hooks_file().parent / "user-custom/hooks/hooks.json"
    executor = _new_resources()

    hm = HookManager()
    backend = SimpleNamespace(hook_manager=hm, tool_resources=None)
    monkeypatch.setattr(
        "plugins.session_backend.core.conversation.backend.ChatBackend.active_instances", lambda: (backend,)
    )
    listing = json.loads(executor.bind("manage_capabilities")({"action": "list", "kind": "hook"}).content)
    assert listing["自定义钩子"] == [] and "常用技能" not in listing
    request = listing["保存示例"]
    assert request["event"] == "Stop"
    result = executor.bind("manage_capabilities")(request)
    assert result.success and "已保存" in result.content and "completed" in result.content
    worker = runtime_port([], [], {}, agent_runtime=reminder_runtime, tool_resources=SimpleNamespace(_backend=backend))
    for reason in ("cancelled", "error", "completed"):
        worker._hook_output.clear()
        check = invoke(env, "check", "hook", request["name"], sample=reason)
        assert json.loads(check.content)["would_run"] == (reason == "completed")
        worker._hook("Stop", {"reason": reason})
        messages = worker._hook_output
        assert len(messages) == int(reason == "completed")
        if messages:
            assert "写日记" in str(messages[0]["content"])
    env[2].disabled_keys.return_value = frozenset({"user-custom:hooks"})
    check = invoke(env, "check", "hook", request["name"], sample="completed")
    assert json.loads(check.content) == {"matched": True, "would_run": False}


def test_safe_mode_prevents_loading_user_hooks(env, monkeypatch):
    monkeypatch.setattr("plugins.foundation.utils.safe_mode.is_safe_mode", lambda: True)
    assert not invoke(env, "save", "hook", "note", event="Stop", body="请提醒").success
    assert not env[2].get_global_hooks_file().exists()


def test_management_does_not_offer_or_collect_favorite_suggestions(env):
    cfg, registry, _ = env
    schema = registry.get("manage_capabilities").schema["function"]
    assert "review" not in schema["parameters"]["properties"]["action"]["enum"]
    assert not invoke(env, "review").success
    assert cfg.pinned_tools.value == []


def test_limits_preserve_manual_favorites_and_bound_ai_prompts(env):
    cfg, registry, _ = env
    cfg.pinned_tools.value = ["mine"]
    for i in range(5):
        name = f"doc{i}"
        registry.register(name, {"function": {"name": name}}, danger="safe", source="plugin:docs")
        assert invoke(env, "pin", "tool", name).success == (i < 4)
    assert cfg.pinned_tools.value[0] == "mine"
    for i in range(3):
        assert invoke(env, "save", "hook", f"note{i}", body=str(i) * 1200).success == (i < 2)
    assert invoke(env, "disable", "hook", "note0").success
    assert invoke(env, "save", "hook", "note2", body="new").success
    assert not invoke(env, "enable", "hook", "note0").success
    assert len(invoke(env, "list", "hook").content) < 1600
    assert "0" * 1200 in invoke(env, "list", "hook", "note0").content


def test_replica_observer_only_binds_once():
    from plugins.foundation.utils.config_items import ConfigItem

    item = ConfigItem("Tools", "AIManagement", False)
    cfg = SimpleNamespace(ai_capability_management=item, _replica=None)
    service.observe_management_preference(cfg)
    assert not item.valueChanged.has_listeners()
    cfg._replica = object()
    service.observe_management_preference(cfg)
    service.observe_management_preference(cfg)
    assert item.valueChanged.has_listeners(service._refresh_management_registration)
    assert len(item.valueChanged._listeners) == 1


def test_replica_refresh_failure_withdraws_management_only(env, monkeypatch):
    from plugins.tool_backend.loaders import plugin_tool_loader as loader

    cfg, registry, _ = env
    registry.register("wiki", {"function": {"name": "wiki"}}, danger="safe", source="plugin:docs")
    watcher = Mock()
    watcher.reload_plugin.return_value = False
    monkeypatch.setattr(loader, "ensure_plugin_tool_watcher", lambda: watcher)
    service._refresh_management_registration()
    watcher.reload_plugin.assert_called_once_with("capability-manager")
    watcher.unload_plugin.assert_called_once_with("capability-manager")
    assert not registry.has("manage_capabilities")
    assert not registry.has("manage_settings")
    assert registry.has("wiki")
    assert cfg.ai_capability_management.value is True
