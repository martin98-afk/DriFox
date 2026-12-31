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


@pytest.mark.parametrize("protocol", ["openai_chat", "openai_responses", "codex", "large_chat"])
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
    large = protocol == "large_chat"
    if large:
        protocol = "openai_chat"
    for i in range(6):
        path = tmp_path / f"demo{i}.png"
        if large:
            from PIL import Image

            with Image.new("RGB", (1700, 320), (30 * i, 50, 90)) as image:
                image.save(path, compress_level=0)
        else:
            image = QImage(32, 32, QImage.Format_RGB32)
            image.fill(0xFF112200 + i * 31)
            assert image.save(str(path))
        paths.append(str(path))

    bodies = []

    if protocol == "codex":
        import httpx

        from plugins.model_backend.inference import response_socket, turn_transport, warm_channels
        from tests.core.test_turn_transport import CODEX, SETTINGS

        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda *args: pytest.fail("unexpected HTTP"))
        monkeypatch.setattr(turn_transport, "_settings", lambda: SETTINGS.copy())
        monkeypatch.setattr(warm_channels, "idle", warm_channels.IdleChannels())

        class Peer:
            close_code = None
            socket = None

            def send(self, raw, *, text):
                bodies.append(json.loads(raw))
                item = {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "OK"}]}
                self.events = iter(
                    [
                        {"type": "response.output_text.delta", "delta": "OK"},
                        {"type": "response.completed", "response": {"id": f"r{len(bodies)}", "output": [item]}},
                    ]
                )

            def recv(self, **kwargs):
                return json.dumps(next(self.events))

            def close(self):
                self.close_code = 1000

        monkeypatch.setattr(response_socket, "_connect", lambda *args: Peer())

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
        if protocol == "codex":
            cfg.update(API_URL=CODEX, 协议入口="transport:openai_responses")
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
            if large:
                assert all(url.startswith("data:image/jpeg;base64,") for url in urls)
                for i, url in enumerate(urls):
                    image = QImage.fromData(base64.b64decode(url.split(",", 1)[1], validate=True))
                    assert image.width() == 1568 and abs(image.pixelColor(0, 0).red() - i * 30) <= 3
                    assert QImage(paths[i]).width() == 1700
            else:
                assert all(url.startswith("data:image/png;base64,") for url in urls)
                assert [base64.b64decode(url.split(",", 1)[1], validate=True) for url in urls] == [
                    Path(path).read_bytes() for path in paths
                ]
            if protocol == "codex":
                window._on_send_clicked("What about the second picture?")
                qtbot.waitUntil(lambda: len(bodies) >= 2, timeout=12000)
                qtbot.waitUntil(lambda: not window.backend.session_snapshot(sid)["running"], timeout=10000)
                assert len(bodies) == 2
                assert bodies[1].get("previous_response_id") == "r1"
                assert "What about the second picture?" in json.dumps(bodies[1]["input"])
                assert "input_image" not in json.dumps(bodies[1]["input"])
        finally:
            server.shutdown()
            if protocol == "codex":
                for key in list(warm_channels.idle.idle):
                    for resource in warm_channels.idle.take(key) or ():
                        resource.close()
