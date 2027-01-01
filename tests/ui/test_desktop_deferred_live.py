"""真实模型仅在显式启用时使用。只允许写隔离的测试偏好和示例插件。"""

import json
import os
from importlib import import_module
from pathlib import Path

import pytest

from tests.perf.test_deferred_live import send_model as send_model

pytestmark = pytest.mark.ui


@pytest.fixture
def desktop_case(ui_app, qtbot, monkeypatch, tmp_path):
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
    schema = parse_config_schema(plugin, {"title": "极光动效", "fields": [
        dict(key="frame_rate", type="number", label="动画帧率", min=1, max=60, default=12)
    ]})
    monkeypatch.setattr(schemas, "_schemas", {plugin: schema})
    form = PluginConfigForm(plugin)
    qtbot.addWidget(form)
    reg = ToolRegistry()
    monkeypatch.setattr(ToolRegistry, "_instance", reg)
    monkeypatch.setattr(sdk, "get_local_skills", lambda project_dir=None: [])
    # ui_app 不启动插件扫描器。按实际随包清单注入各插件的权限。
    capabilities = CapabilityRegistry.get_instance()
    root = Path(__file__).resolve().parents[2] / "plugins"
    for name in ("system-subagent", "system-context", "system-title-generator", "system-follow-up", "system-question"):
        manifest = json.loads((root / name / ".drifox-plugin/plugin.json").read_bytes())
        schemas.register(parse_config_schema(name, manifest["config_schema"]))
    declared = {name: set(json.loads((root / name / ".drifox-plugin/plugin.json").read_bytes())["capabilities"])
                for name in ("assistant_hub", "system-diagnostics", "capability-manager")}
    original = capabilities.resolve_declared
    monkeypatch.setattr(capabilities, "resolve_declared", lambda name: declared[name] if name in declared else original(name))
    for name, module in (("assistant_hub", "tool_search_tools"), ("system-diagnostics", "desktop"),
                         ("system-diagnostics", "plugin_inspect"), ("capability-manager", "manage")):
        tools = import_module(f"plugins.{name}.tools.{module}")
        tools.register(_PluginRegistryProxy(reg, name))
    import_module("plugins.system-core.tools.file_tools").register(_PluginRegistryProxy(reg, "system-core"))
    assert reg.has("manage_settings")
    direct = {"tool_search", "tool_execute", "read", "grep", "glob"}
    exposed = project_tools(reg.schemas(), cfg, direct_names=direct)
    assert {t["function"]["name"] for t in exposed} == direct
    model_tools = [dict(name=f["name"], description=f["description"], input_schema=f["parameters"])
                   for f in (schema["function"] for schema in exposed)]
    ex = _new_resources(workdir=str(tmp_path), session_id=chat.backend.selected_session_id or "")
    ex._window_id = chat.backend.tool_resources.scope_id
    ex._denied_tools_for_call = lambda *a: set()
    trace = []

    def dispatch(name, args):
        assert name in direct
        fn = reg.resolve_forwarded_call({"function": {"name": name, "arguments": json.dumps(args)}})["function"]
        target, params = fn["name"], json.loads(fn["arguments"])
        trace.append(target)
        allowed = {"tool_search", "drifox_ui", "drifox_settings", "manage_settings"}
        if target not in allowed:
            print("UNAVAILABLE", target, flush=True)
            return False, "测试环境未开放此操作"
        if target == "manage_settings" and (params.get("plugin", ""), params.get("key")) not in {
            ("", "ctrl_enter_send"), (plugin, "frame_rate")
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

    yield model_tools, dispatch, trace, check
    PluginConfigStore().set_values(plugin, {"frame_rate": None})
    cfg.set(cfg.ctrl_enter_send, False, save=True)


def test_deferred_config_dispatch(desktop_case):
    _, dispatch, _, check = desktop_case
    ok, output = dispatch("tool_search", {"mode": "list"})
    assert ok and "manage_settings" in output, output
    for target, params in [
        ("drifox_ui", {}), ("drifox_settings", {"query": "回车换行"}),
        ("manage_settings", {"key": "ctrl_enter_send", "expected": False, "value": True}),
        ("manage_settings", {"plugin": "demo-aurora", "key": "frame_rate", "expected": 12, "value": 24}),
    ]:
        ok, output = dispatch("tool_execute", {"tool_name": target, "arguments": params})
        assert ok, output
    check()
    ok, output = dispatch("tool_execute", {"tool_name": "drifox_settings", "arguments": {"query": "供应商"}})
    assert ok, output
    result = json.loads(output)
    assert result["plugins"] == 5 and result["total"] == 10 and not result["has_more"], result


@pytest.mark.skipif(os.getenv("DRIFOX_DESKTOP_LIVE") != "1", reason="需显式开启真实模型测试")
def test_model_discovers_settings_and_edits(desktop_case, send_model):
    tools, dispatch, trace, check = desktop_case
    _ask(send_model, tools, dispatch, trace,
         "看看我当前的 DriFox 界面，帮我把发送消息改成 Ctrl+Enter，回车换行。"
         "再把极光动效插件的帧率调到 24。请直接改好并核对结果。")
    assert trace[0] == "tool_search" and "drifox_ui" in trace
    assert trace.index("drifox_settings") < trace.index("manage_settings")
    check()


@pytest.mark.skipif(os.getenv("DRIFOX_DESKTOP_LIVE") != "1", reason="需显式开启真实模型测试")
def test_model_discovers_model_settings_without_files(desktop_case, send_model):
    tools, dispatch, trace, _ = desktop_case
    answer = _ask(send_model, tools, dispatch, trace, "找出所有需要配置供应商以及模型的配置")
    print("INVENTORY", answer, flush=True)
    assert "drifox_settings" in trace and set(trace) <= {"tool_search", "drifox_settings", "drifox_ui"}
    assert all(term in answer for term in ("压缩", "子代理", "追问", "标题", "超时"))


def _ask(send_model, tools, dispatch, trace, task):
    history = [{"role": "user", "content": task}]
    for step in range(12):
        data = send_model(history, tools, "请根据实际情况帮助用户完成任务。")
        print("MODEL", data["model"], step + 1, data.get("stop_reason"), flush=True)
        blocks = data["content"]
        uses = [b for b in blocks if b["type"] == "tool_use"]
        if not uses:
            print("LIVE", data["model"], step + 1, trace, flush=True)
            return "".join(b["text"] for b in blocks if b["type"] == "text")
        history.append({"role": "assistant", "content": blocks})
        results = []
        for use in uses:
            ok, text = dispatch(use["name"], use["input"])
            results.append(dict(type="tool_result", tool_use_id=use["id"], content=text, is_error=not ok))
        history.append({"role": "user", "content": results})
    else:
        pytest.fail(f"超出请求预算 {trace}")
