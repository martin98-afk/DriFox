"""从桌面附件到本地模型服务器的实际请求。"""

import base64
import json
import os
import runpy
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
from pathlib import Path

import pytest
from PyQt5.QtGui import QImage

from tests.core.test_model_request_control import protocols as protocols

pytestmark = pytest.mark.ui


@pytest.mark.parametrize("protocol", ["openai_chat", "openai_responses"])
@pytest.mark.parametrize("runtime", ["fox", "pi_agent"])
def test_six_images_on_wire(ui_app, qtbot, monkeypatch, protocols, protocol, tmp_path, runtime):
    from plugins.model_backend.registries.model_adapter_registry import ModelAdapterRegistry
    from plugins.model_backend.registries.serializer_registry import SerializerRegistry
    from plugins.runtime_service.registries import agent_runtime_registry

    for cls, module, capability in (
        (SerializerRegistry, "system-serializers.serializers.openai", "model.serializer.register"),
        (ModelAdapterRegistry, "system-model-adapters.model_adapters.openai_family", "model.adapter.register"),
    ):
        registry = cls()
        import_module("plugins." + module).register({capability: registry.register})
        monkeypatch.setattr(cls, "get_instance", staticmethod(lambda reg=registry: reg))

    if runtime == "pi_agent":
        root = os.getenv("DRIFOX_TEST_PI_PLUGIN")
        if not root:
            pytest.skip("设置 DRIFOX_TEST_PI_PLUGIN 指向可信的本地 Pi 运行时目录")
        path = Path(root) / "agent_runtimes/pi.py"
        driver = runpy.run_path(str(path))["PiRuntime"]()
    else:
        driver = import_module("plugins.fox-runtime.agent_runtimes.fox").FoxRuntime()
    monkeypatch.setattr(agent_runtime_registry, "_configured_runtime", lambda **kw: driver.id)
    monkeypatch.setattr(agent_runtime_registry, "_available", lambda: {driver.id: driver})
    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    window._create_new_session(force_in_place=True)
    paths = []
    for i in range(6):
        path = tmp_path / f"demo{i}.png"
        image = QImage(32, 32, QImage.Format_RGB32)
        image.fill(0xFF112200 + i * 31)
        assert image.save(str(path))
        paths.append(str(path))

    bodies = []

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            bodies.append(body)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            if protocol == "openai_chat":
                self.wfile.write(
                    b'data: {"choices":[{"index":0,"delta":{"content":"OK"},"finish_reason":"stop"}]}\n\n'
                    b"data: [DONE]\n\n"
                )
            else:
                self.wfile.write(
                    b'data: {"type":"response.output_text.delta","delta":"OK"}\n\n'
                    b'data: {"type":"response.completed","response":{"status":"completed"}}\n\n'
                )

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.025}, daemon=True).start()
        cfg = {
            "模型名称": "DeepSeek-Flash" if protocol == "openai_chat" else "gpt-6.2-sol",
            "声明_支持图像": True,
            "provider": "openai",
            "API_KEY": "local-test",
            "API_URL": f"http://127.0.0.1:{server.server_port}/v1",
            "协议入口": "transport:" + protocol,
        }
        monkeypatch.setattr(window, "_get_session_model_config", lambda sid: cfg)
        monkeypatch.setattr(window, "_publish_title_request", lambda *a, **kw: None)
        sid = window._current_session_id
        try:
            window._on_send_clicked("Describe six references", attachment_paths=paths)
            qtbot.waitUntil(lambda: bool(bodies), timeout=12000)
            qtbot.waitUntil(lambda: not window.backend.session_snapshot(sid)["running"], timeout=10000)
            messages = bodies[0].get("messages", bodies[0].get("input"))
            images = [
                b
                for m in messages
                if isinstance(m.get("content"), list)
                for b in m["content"]
                if b.get("type") in ("image_url", "input_image")
            ]
            assert len(images) == 6
            assert "drifox-image-" not in json.dumps(messages)
            assert "Describe six references" in json.dumps(messages)
            if protocol == "openai_chat":
                urls = [b["image_url"]["url"] for b in images]
            else:
                urls = [b["image_url"] for b in images]
            assert all(url.startswith("data:image/png;base64,") for url in urls)
            assert [base64.b64decode(url.split(",", 1)[1], validate=True) for url in urls] == [
                Path(path).read_bytes() for path in paths
            ]
        finally:
            server.shutdown()
