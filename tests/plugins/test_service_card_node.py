"""通过真实的原生 Qt 控件调用独立进程，验证交互、重载和停用。"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from PyQt5 import sip

from drifox_zero.capabilities import bootstrap
from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.cli.plugin_dev import _create
from plugins.qt_frontend.dispatch import install_dispatcher
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry, _capabilities_for
from plugins.tool_backend.runtime import local_mcp_gateway
from tools.eol_guard import write_text_keep_eol as write


@pytest.mark.parametrize("template", ["node", "data", "typescript", "typescript-data", "swift"])
def test_generated_card_follows_node_service_reload_and_disable(
    plugin_reload_host, monkeypatch, qtbot, template, node_for_template
):
    install_dispatcher()
    pm, host = plugin_reload_host
    root = pm._app_data_dir / "plugins"
    frontend = root / "result-card"
    data = template in ("data", "typescript-data")
    if template == "swift":
        if not (compiler := shutil.which("swiftc")):
            pytest.skip("需要 Swift 编译器")
        example = Path(__file__).resolve().parents[2] / "drifox-zero/examples/stdio-swift"
        backend = root / "swift-demo"
        shutil.copytree(example / "swift-demo", backend)
        executable = root.parent / "worker"
        subprocess.run([compiler, example / "worker.swift", "-o", executable], check=True, timeout=60)
        runtimes = {"swift-demo": str(executable)}
        cid = "service.swift-demo:ping"
        source = backend / "services/config.json"
    else:
        runtimes = {"node": node_for_template(template)}
        backend = root / "node-sample"
        report = _create(backend, template)
        cid = report["service"]
        source = Path(report["entry"])
    key = _create(frontend, "service-card", cid, data_card=data)["card"]
    monkeypatch.setenv("DRIFOX_SERVICE_RUNTIMES", json.dumps({str(backend.resolve()): runtimes}))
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
        assert ui.sidebar_card_id(key) == key and key in ui.get_ui_commands()
        card = ui.get_floating_cards()[key].widget_class()
        pool = _capabilities_for(frontend.name, card)
        assert pool is not None and cid in pool and "task.background" in pool
        card.set_context_provider(lambda: {"capabilities": pool})

        def click():
            card.button.click()
            qtbot.waitUntil(card.button.isEnabled, timeout=8000)
            return card.output.toPlainText()

        from PyQt5.QtWidgets import QLineEdit, QPlainTextEdit, QPushButton

        assert isinstance(card.button, QPushButton) and isinstance(card.output, QPlainTextEdit)
        first = worker._current.active.process
        if data:
            assert isinstance(card.values, QLineEdit)
            card.values.setText("bad")
            assert not click() and "数字数组" in card.status.text()
            card.values.setText("[]" + " " * 8192)
            assert not click() and "8192" in card.status.text()
            card.values.setText("[7, 11, -2]")
            card.values.returnPressed.emit()
            qtbot.waitUntil(card.button.isEnabled, timeout=8000)
            assert json.loads(card.output.toPlainText()) == {"count": 3, "sum": 16, "min": -2, "max": 11}
            card.output.selectAll()
            assert card.output.textCursor().hasSelection()
            assert not card.values.isReadOnly()
            write(source, source.read_text().replace("sum, min, max }", "sum, min, max, revision: 2 }"))
        elif template == "swift":
            assert json.loads(click()) == "来自 Swift 的问候"
            write(source, "{")
            assert host._do_single_reload(backend.name, "services")["services"]
            qtbot.waitUntil(lambda: not worker.snapshot()["pending"], timeout=8000)
            assert worker.snapshot()["error"] and worker._current.active.process is first
            assert json.loads(click()) == "来自 Swift 的问候"
            write(source, json.dumps({"message": "第二版"}))
        else:
            assert json.loads(click()) == "pong"
            write(source, source.read_text().replace("pong", "第二版"))
        assert host._do_single_reload(backend.name, "services")["services"]
        qtbot.waitUntil(lambda: not worker.snapshot()["pending"], timeout=8000)
        if data:
            assert card.values.text() == "[7, 11, -2]"
            card.values.setText("[2, 4]")
            assert json.loads(click()) == {"count": 2, "sum": 6, "min": 2, "max": 4, "revision": 2}
        else:
            assert json.loads(click()) == "第二版"
        second = worker._current.active.process
        assert first is not second
        host.on_plugin_component_toggled(backend.name, "services", False)
        worker.join()
        assert first.poll() is not None and second.poll() is not None
        assert cid not in pool
        assert not click() and "授权" in card.status.text()
    finally:
        if card is not None and not sip.isdeleted(card):
            sip.delete(card)
        ui.unload_plugin(frontend.name)
        registry.clear()
