"""在同一张离屏卡片上调用真实的 Node 服务，更新并停用提供方。"""

import json
import shutil

import pytest
from PyQt5 import sip

from drifox_zero.capabilities import bootstrap
from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.cli.plugin_dev import _create
from plugins.qt_frontend.dispatch import install_dispatcher
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry, _capabilities_for
from plugins.tool_runtime.runtime import local_mcp_gateway
from tools.eol_guard import write_text_keep_eol as write


@pytest.mark.skipif(not shutil.which("node"), reason="需要 Node.js")
def test_generated_card_follows_node_service_reload_and_disable(plugin_reload_host, monkeypatch, qtbot):
    install_dispatcher()
    pm, host = plugin_reload_host
    root = pm._app_data_dir / "plugins"
    backend, frontend = root / "node-sample", root / "node-card"
    cid = _create(backend, "node")["service"]
    key = _create(frontend, "service-card", cid)["card"]
    monkeypatch.setenv("DRIFOX_SERVICE_RUNTIMES", json.dumps({str(backend.resolve()): {"node": shutil.which("node")}}))
    # UI 卸载时只需要清理登记表，避免测试为 MCP 启动额外的本地 HTTP 服务。
    monkeypatch.setattr(local_mcp_gateway, "_gateway", local_mcp_gateway.LocalMcpGateway())
    monkeypatch.setattr(bootstrap, "_READY", {})
    registry, ui = CapabilityRegistry(), UIPluginRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", registry)
    monkeypatch.setattr(UIPluginRegistry, "_instance", ui)
    monkeypatch.setattr(host, "emit_plugin_changed", lambda *args, **kwargs: None)
    card = None
    try:
        assert host._do_single_reload(backend.name, "services")["services"]
        worker = registry._service_scopes[backend.name].worker
        qtbot.waitUntil(lambda: not worker.snapshot()["pending"], timeout=8000)
        assert worker.snapshot()["ready"]
        assert host._do_single_reload(frontend.name, "ui")["ui"]
        card = ui.get_floating_cards()[key].widget_class()
        pool = _capabilities_for(frontend.name, card)
        assert pool is not None and cid in pool and "task.background" in pool
        card.set_context_provider(lambda: {"capabilities": pool})

        def click():
            card.button.click()
            qtbot.waitUntil(card.button.isEnabled, timeout=8000)
            return card.output.toPlainText()

        assert json.loads(click()) == "pong"
        first = worker._current.active.process
        source = backend / "services/actions.mjs"
        write(source, source.read_text().replace("pong", "第二版"))
        assert host._do_single_reload(backend.name, "services")["services"]
        qtbot.waitUntil(lambda: not worker.snapshot()["pending"], timeout=8000)
        assert json.loads(click()) == "第二版"
        second = worker._current.active.process
        assert first is not second
        host.on_plugin_component_toggled(backend.name, "services", False)
        worker.join()
        assert first.poll() is not None and second.poll() is not None
        assert cid not in pool
        assert not click() and card.button.text() == "重试"
    finally:
        if card is not None and not sip.isdeleted(card):
            sip.delete(card)
        ui.unload_plugin(frontend.name)
        registry.clear()
