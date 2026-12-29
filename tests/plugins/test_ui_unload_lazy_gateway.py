"""卸载普通 UI 不启动 MCP 服务，已有网关只清理当前插件。"""

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.tool_runtime.runtime import local_mcp_gateway


def test_unloading_plain_ui_does_not_create_gateway(monkeypatch, qapp):
    starts = []
    monkeypatch.setattr(local_mcp_gateway, "_gateway", None)
    monkeypatch.setattr(local_mcp_gateway.LocalMcpGateway, "start", lambda self: starts.append(self))
    ui = UIPluginRegistry()
    for _ in range(3):
        ui.register_input_button("plain-demo", "probe")
        assert ui.unload_plugin("plain-demo")
        assert not ui.unload_plugin("plain-demo")
    assert not starts
    assert local_mcp_gateway._gateway is None
    # 真正使用时仍按原契约创建一次。
    gateway = local_mcp_gateway.get_gateway()
    assert local_mcp_gateway.get_gateway() is gateway
    assert starts == [gateway]


def test_unloading_ui_removes_only_its_mcp_handlers(monkeypatch, qapp):
    gateway = local_mcp_gateway.LocalMcpGateway()
    monkeypatch.setattr(local_mcp_gateway, "_gateway", gateway)
    ui = UIPluginRegistry()
    for name in ("first-demo", "second-demo"):
        ui.register_input_button(name, name)
        assert gateway.register(name, lambda _: {}, plugin=name, tools=[{"name": name}])

    def tools(name):
        return gateway._dispatch(name, {"method": "tools/list", "id": 1})

    assert ui.unload_plugin("first-demo")
    assert "error" in tools("first-demo")
    assert tools("second-demo")["result"]["tools"] == [{"name": "second-demo"}]
    assert ui.unload_plugin("second-demo")
    assert "error" in tools("second-demo")
