"""真实模型仅在显式启用时使用。只允许写隔离的测试偏好和示例插件。"""

import json
import os
from importlib import import_module
from pathlib import Path

import pytest

from tests.perf.test_deferred_live import send_model as send_model

pytestmark = pytest.mark.ui


@pytest.fixture
def desktop_case(ui_app, qtbot, monkeypatch, tmp_path, request):
    from drifox_zero import sdk
    from drifox_zero.capabilities.bootstrap import ensure_registered
    from drifox_zero.capabilities.registry import CapabilityRegistry
    from plugins.extension_host.contracts.plugin_config import parse_config_schema
    from plugins.extension_host.managers.plugin_config_store import PluginConfigStore
    from plugins.extension_host.registries.plugin_config_registry import PluginConfigRegistry
    from plugins.foundation.utils.config import Settings
    from plugins.qt_frontend.dispatch import install_dispatcher
    from plugins.qt_frontend.widgets.cards.settings.plugin_config_form import PluginConfigForm
    from plugins.tool_backend.loaders.plugin_tool_loader import _PluginRegistryProxy
    from plugins.tool_backend.toolkit.registry import ToolRegistry
    from plugins.tool_backend.toolkit.tool_loading import project_tools
    from tests.core.test_tool_resources_plugin_dispatch import _new_resources

    install_dispatcher()
    ensure_registered("tool")
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    cfg = Settings.get_instance()
    assert ui_app["data_dir"] in cfg.file.parents
    monkeypatch.setattr(cfg.ai_capability_management, "value", True)
    monkeypatch.setattr(cfg.ctrl_enter_send, "value", False)
    plugin = "demo-aurora"
    schemas = PluginConfigRegistry.get_instance()
    schema = parse_config_schema(
        plugin,
        {
            "title": "极光动效",
            "fields": [dict(key="frame_rate", type="number", label="动画帧率", min=1, max=60, default=12)],
        },
    )
    monkeypatch.setattr(schemas, "_schemas", {plugin: schema})
    form = PluginConfigForm(plugin)
    qtbot.addWidget(form)
    reg = ToolRegistry()
    monkeypatch.setattr(ToolRegistry, "_instance", reg)
    # 使用随包技能的实际摘要，与用户给出的已启用 drifox-help 场景一致。
    from plugins.foundation.utils.utils import _parse_skill_dir

    skill_root = Path(__file__).resolve().parents[2] / "plugins/system-skills/skills/drifox-help"
    help_skill = _parse_skill_dir(skill_root, "builtin")
    monkeypatch.setattr(sdk, "get_local_skills", lambda project_dir=None: [dict(help_skill, auto_enable=True)])
    monkeypatch.setattr(
        sdk,
        "load_skill",
        lambda name, project_dir=None: (
            (True, (skill_root / "SKILL.md").read_text(), str(skill_root))
            if name == "drifox-help"
            else (False, "测试中未启用此技能", "")
        ),
    )
    monkeypatch.setattr(
        cfg.llm_saved_providers,
        "value",
        {
            "demo": {
                "provider_name": "MiniMax",
                "name": "MiniMax",
                "模型列表": ["DeepSeek-Flash", "DeepSeek-Pro"],
                "模型名称": "DeepSeek-Flash",
                "capability_type": "chat",
            },
            "other": {
                "provider_name": "Example",
                "name": "Example",
                "模型列表": ["DeepSeek-Flash"],
                "模型名称": "DeepSeek-Flash",
                "capability_type": "chat",
            },
        },
    )
    monkeypatch.setattr(cfg.llm_selected_model, "value", "demo")
    schemas.register(
        parse_config_schema(
            "demo-review",
            {
                "title": "审查设置",
                "fields": [
                    {
                        "key": "review_model",
                        "type": "model",
                        "label": "私下审查模型",
                        "default": "Example:DeepSeek-Flash",
                    }
                ],
            },
        )
    )
    # ui_app 不启动插件扫描器。按实际随包清单注入各插件的权限。
    capabilities = CapabilityRegistry.get_instance()
    root = Path(__file__).resolve().parents[2] / "plugins"
    for name in ("system-subagent", "system-context", "system-title-generator", "system-follow-up", "system-question"):
        manifest = json.loads((root / name / ".drifox-plugin/plugin.json").read_bytes())
        schemas.register(parse_config_schema(name, manifest["config_schema"]))
    declared = {
        name: set(json.loads((root / name / ".drifox-plugin/plugin.json").read_bytes())["capabilities"])
        for name in ("assistant_hub", "system-diagnostics", "capability-manager", "system-interact")
    }
    original = capabilities.resolve_declared
    monkeypatch.setattr(
        capabilities, "resolve_declared", lambda name: declared[name] if name in declared else original(name)
    )
    for name, module in (
        ("assistant_hub", "tool_search_tools"),
        ("system-diagnostics", "desktop"),
        ("system-diagnostics", "plugin_inspect"),
        ("capability-manager", "manage"),
    ):
        tools = import_module(f"plugins.{name}.tools.{module}")
        tools.register(_PluginRegistryProxy(reg, name))
    import_module("plugins.system-core.tools.file_tools").register(_PluginRegistryProxy(reg, "system-core"))
    import_module("plugins.system-interact.tools.interaction_tools").register(
        _PluginRegistryProxy(reg, "system-interact")
    )
    assert reg.has("manage_settings")
    monkeypatch.setattr(cfg.tool_loading, "value", "auto")
    monkeypatch.setattr(cfg.pinned_tools, "value", [])
    cold = getattr(request, "param", "") == "deferred"
    exposed = project_tools(reg.schemas(), cfg, direct_names={"tool_search", "tool_execute"} if cold else None)
    direct = {t["function"]["name"] for t in exposed}
    assert "manage_settings" not in direct and "drifox_ui" not in direct
    if cold:
        assert direct == {"tool_search", "tool_execute"}
    else:
        assert {"read", "glob", "grep", "skill", "drifox_settings"} <= direct
    model_tools = [
        dict(name=f["name"], description=f["description"], input_schema=f["parameters"])
        for f in (schema["function"] for schema in exposed)
    ]
    ex = _new_resources(workdir=str(tmp_path), session_id=chat.backend.selected_session_id or "")
    ex._window_id = chat.backend.tool_resources.scope_id
    ex._denied_tools_for_call = lambda *a: set()
    trace = []

    def dispatch(name, args):
        assert name in direct
        fn = reg.resolve_forwarded_call({"function": {"name": name, "arguments": json.dumps(args)}})["function"]
        target, params = fn["name"], json.loads(fn["arguments"])
        trace.append(target)
        allowed = {"tool_search", "skill", "drifox_ui", "drifox_settings", "manage_settings"}
        if target not in allowed:
            print("UNAVAILABLE", target, flush=True)
            return False, "测试环境未开放此操作"
        if target == "manage_settings" and (params.get("plugin", ""), params.get("key")) not in {
            ("", "ctrl_enter_send"),
            (plugin, "frame_rate"),
            ("", "plugin_models"),
            ("system-subagent", "add_model_profile"),
            ("system-subagent", "tiered_models"),
        }:
            return False, "测试环境未授权修改这项偏好"
        result = ex.bind(target)(params)
        print("CALL", target, params, result.success, result.error if not result.success else "", flush=True)
        return result.success, result.content if result.success else result.error

    def check():
        assert json.loads(cfg.file.read_bytes())["General"]["CtrlEnterSend"] is True
        assert cfg.ctrl_enter_send.value is True
        assert int(PluginConfigStore().get(plugin, "frame_rate")) == 24
        assert form._rows["frame_rate"].value() == 24

    # 仅清理本测试注册的临时表单，绝不访问实际用户插件目录。
    fixtures = tuple(schemas._schemas)
    yield model_tools, dispatch, trace, check
    for name in fixtures:
        if name != plugin:
            PluginConfigStore().reset(name)
    PluginConfigStore().set_values(plugin, {"frame_rate": None})
    cfg.set(cfg.ctrl_enter_send, False, save=True)


def test_deferred_config_dispatch(desktop_case):
    _, dispatch, _, check = desktop_case
    ok, output = dispatch("tool_search", {"mode": "list"})
    assert ok and "manage_settings" in output, output
    for target, params in [
        ("drifox_ui", {}),
        ("drifox_settings", {"query": "回车换行"}),
        ("manage_settings", {"key": "ctrl_enter_send", "expected": False, "value": True}),
        ("manage_settings", {"plugin": "demo-aurora", "key": "frame_rate", "expected": 12, "value": 24}),
    ]:
        ok, output = dispatch("tool_execute", {"tool_name": target, "arguments": params})
        assert ok, output
    check()
    ok, output = dispatch("tool_execute", {"tool_name": "drifox_settings", "arguments": {"query": "供应商"}})
    assert ok, output
    result = json.loads(output)
    assert result["plugins"] == 6 and result["total"] == 11 and not result["has_more"], result
    ok, output = dispatch(
        "tool_execute",
        {"tool_name": "drifox_settings", "arguments": {"scope": "model_options", "query": "minimax的deepseekflash"}},
    )
    assert ok and json.loads(output)["items"][0]["value"] == "MiniMax:DeepSeek-Flash", output
    ok, output = dispatch(
        "tool_execute",
        {
            "tool_name": "manage_settings",
            "arguments": {"key": "plugin_models", "value": "MiniMax:DeepSeek-Flash", "expected": result["revision"]},
        },
    )
    assert ok and json.loads(output)["verified"] == 11, output
    _check_models()


@pytest.mark.skipif(os.getenv("DRIFOX_DESKTOP_LIVE") != "1", reason="需显式开启真实模型测试")
@pytest.mark.parametrize("desktop_case", ["deferred"], indirect=True)
def test_model_discovers_settings_and_edits(desktop_case, send_model):
    tools, dispatch, trace, check = desktop_case
    _ask(
        send_model,
        tools,
        dispatch,
        trace,
        "看看我当前的 DriFox 界面，帮我把发送消息改成 Ctrl+Enter，回车换行。"
        "再把极光动效插件的帧率调到 24。请直接改好并核对结果。",
    )
    assert trace[0] == "tool_search" and "drifox_ui" in trace
    assert trace.index("drifox_settings") < trace.index("manage_settings")
    check()


@pytest.mark.skipif(os.getenv("DRIFOX_DESKTOP_LIVE") != "1", reason="需显式开启真实模型测试")
def test_model_discovers_model_settings_without_files(desktop_case, send_model):
    tools, dispatch, trace, _ = desktop_case
    history = []
    answer = _ask(send_model, tools, dispatch, trace, "找出所有需要配置供应商以及模型的配置", history)
    print("INVENTORY", answer, flush=True)
    assert "drifox_settings" in trace and "manage_settings" not in trace
    before = len(trace)
    response = _ask(send_model, tools, dispatch, trace, "全部统一为minimax的deepseekflash", history)
    print("UNIFIED", response, flush=True)
    assert "manage_settings" in trace[before:]
    _check_models()
    assert set(trace) <= {"skill", "tool_search", "drifox_settings", "drifox_ui", "manage_settings"}
    # 表格可能只展示注册 ID 或字段名。六种用途都应出现。
    for labels in (
        ("压缩", "system-context", "codex_summary"),
        ("子代理", "子智能体", "subagent"),
        ("追问", "follow-up", "follow_up"),
        ("标题", "title"),
        ("超时", "question"),
        ("审查", "评审", "review"),
    ):
        assert any(term in answer.casefold() for term in labels), labels


def test_deferred_add_profile_and_enable(desktop_case):
    _, dispatch, _, _ = desktop_case
    name = "system-subagent"
    ok, output = dispatch("drifox_settings", dict(scope="models", plugin=name))
    assert ok
    args = dict(
        plugin=name,
        key="add_model_profile",
        profile="coding",
        label="编码",
        expected=json.loads(output)["revision"],
        value="MiniMax:DeepSeek-Flash",
    )
    ok, output = dispatch("tool_execute", dict(tool_name="manage_settings", arguments=args))
    assert ok and json.loads(output)["added"]["tiered_models"] is False, output
    args = dict(plugin=name, key="tiered_models", expected=False, value=True)
    ok, output = dispatch("tool_execute", dict(tool_name="manage_settings", arguments=args))
    assert ok, output
    _check_profile()


@pytest.mark.skipif(os.getenv("DRIFOX_DESKTOP_LIVE") != "1", reason="需显式开启真实模型测试")
def test_model_adds_subagent_profile(desktop_case, send_model):
    tools, dispatch, trace, _ = desktop_case
    _ask(
        send_model,
        tools,
        dispatch,
        trace,
        "给子代理加一个新等级，ID 是 coding，名称叫编码，适合前端实现，用 MiniMax 的 DeepSeek Flash。"
        "开启按任务难度分级，原来四档保持不变，直接设置好并核对。",
    )
    assert trace.count("manage_settings") >= 2
    assert not {"read", "grep", "glob", "bash", "write", "edit"}.intersection(trace)
    _check_profile()


def _check_profile():
    from plugins.extension_host.managers.plugin_config_store import PluginConfigStore
    from tests.plugins.test_system_subagent_model_config import _load_manager_module

    manager = _load_manager_module().SubAgentManager(agent_manager=None, tool_resources=None, get_llm_config=lambda: {})
    store = PluginConfigStore()
    manager._plugin_config_read = lambda k, d=None: store.get("system-subagent", k, d)
    catalog = manager.list_model_profiles()
    assert catalog["enabled"]
    assert [r["id"] for r in catalog["profiles"]] == ["top", "high", "medium", "basic", "coding"]
    assert catalog["profiles"][-1]["label"] == "编码"
    assert manager._model_query_with_profile(None, "", "", "coding") == "MiniMax:DeepSeek-Flash"
    for tier in ("top", "high", "medium", "basic"):
        assert not manager._model_query_with_profile(None, "", "", tier)


def _check_models():
    from plugins.qt_frontend.capabilities.assistant_settings import inspect_settings
    from plugins.extension_host.managers.plugin_config_store import PluginConfigStore

    result = inspect_settings(scope="models")
    assert result["total"] == 11
    for row in result["items"]:
        assert row["value"] == "MiniMax:DeepSeek-Flash"
        key = "model_" + row["profile"] if row.get("profile") else row["key"]
        assert PluginConfigStore().get(row["plugin"], key) == row["value"]


def _ask(send_model, tools, dispatch, trace, task, history=None):
    if history is None:
        history = []
    history.append({"role": "user", "content": task})
    persona = Path(__file__).resolve().parents[2] / "plugins/assistant_hub/personas/build/persona.md"
    system = persona.read_text(encoding="utf-8").split("---", 2)[-1].strip()
    system = system.replace("{{agentName}}", "DriFox").replace("{{userName}}", "用户")
    inventory = import_module("plugins.system-hooks.hooks.inject_skills_content").hook("SessionStart", {})
    assert "drifox-help" in inventory
    system += "\n" + inventory
    for step in range(12):
        data = send_model(history, tools, system, max_tokens=3200)
        print("MODEL", data["model"], step + 1, data.get("stop_reason"), flush=True)
        blocks = data["content"]
        uses = [b for b in blocks if b["type"] == "tool_use"]
        if not uses:
            assert data.get("stop_reason") != "max_tokens", "模型回答被截断"
            print("LIVE", data["model"], step + 1, trace, flush=True)
            answer = "".join(b["text"] for b in blocks if b["type"] == "text")
            history.append({"role": "assistant", "content": answer})
            return answer
        history.append({"role": "assistant", "content": blocks})
        results = []
        for use in uses:
            ok, text = dispatch(use["name"], use["input"])
            results.append(dict(type="tool_result", tool_use_id=use["id"], content=text, is_error=not ok))
        history.append({"role": "user", "content": results})
    else:
        pytest.fail(f"超出请求预算 {trace}")
