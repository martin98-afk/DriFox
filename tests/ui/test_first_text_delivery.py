"""通过真实窗口和本地 SSE 验证，第一段正文无需等第二包或结束事件就能交付。"""

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module

import pytest

from tests.core.test_model_request_control import protocols as protocols
from tools.fake_llm import _MODEL

pytestmark = pytest.mark.ui


@pytest.mark.parametrize("trial", range(3))
def test_first_text_before_finish(ui_app, qtbot, monkeypatch, protocols, trial):
    from plugins.model_backend.inference.model_exchange import ModelExchange
    from plugins.runtime_service.registries import agent_runtime_registry
    from plugins.model_backend.registries.model_adapter_registry import ModelAdapterRegistry
    from plugins.model_backend.registries.serializer_registry import SerializerRegistry
    from plugins.qt_frontend.widgets.message_card import MessageCard
    from plugins.qt_frontend.widgets.servo_view import ServoView

    for cls, module, capability in (
        (SerializerRegistry, "system-serializers.serializers.openai", "model.serializer.register"),
        (ModelAdapterRegistry, "system-model-adapters.model_adapters.openai_family", "model.adapter.register"),
    ):
        registry = cls()
        import_module("plugins." + module).register({capability: registry.register})
        monkeypatch.setattr(cls, "get_instance", staticmethod(lambda reg=registry: reg))

    driver = import_module("plugins.fox-runtime.agent_runtimes.fox").FoxRuntime()
    monkeypatch.setattr(agent_runtime_registry, "_available", lambda: {driver.id: driver})
    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    window._create_new_session(force_in_place=True)
    phases = {}
    release = threading.Event()
    exchange = ModelExchange._make_api_call
    append = MessageCard.append_text
    cards = []
    paint = ServoView.paintEvent

    def measure_paint(view, event):
        paint(view, event)
        if cards and view is cards[0].viewer and not view._image.isNull() and view.page()._dom_text_len >= 5:
            phases.setdefault("paint", time.monotonic())

    monkeypatch.setattr(ServoView, "paintEvent", measure_paint)

    def measure_call(worker, *args, **kwargs):
        phases.setdefault("exchange", time.monotonic())
        worker.content_received.connect(lambda _: phases.setdefault("delta", time.monotonic()), mode="direct")
        return exchange(worker, *args, **kwargs)

    def measure_card(card, text, *args, **kwargs):
        if card.role == "assistant" and "FIRST" in text:
            phases.setdefault("card", time.monotonic())
            cards.append(card)
        return append(card, text, *args, **kwargs)

    monkeypatch.setattr(ModelExchange, "_make_api_call", measure_call)
    monkeypatch.setattr(MessageCard, "append_text", measure_card)

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            phases["post"] = time.monotonic()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b'data: {"choices":[{"index":0,"delta":{"content":"FIRST"}}]}\n\n')
            self.wfile.flush()
            if release.wait(12):
                self.wfile.write(
                    b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
                )

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.025}, daemon=True).start()
        cfg = {
            "模型名称": _MODEL,
            "provider": "openai",
            "API_KEY": "local-test",
            "API_URL": f"http://127.0.0.1:{server.server_port}/v1",
            "协议入口": "transport:openai_chat",
        }
        monkeypatch.setattr(window, "_get_session_model_config", lambda sid: cfg)
        monkeypatch.setattr(window, "_publish_title_request", lambda *a, **kw: None)
        sid = window._current_session_id
        try:
            start = time.monotonic()
            window._on_send_clicked(f"first text {trial}")
            qtbot.waitUntil(lambda: bool(cards), timeout=10000)
            card = cards[0]
            qtbot.waitUntil(lambda: card.viewer is not None and card.viewer.page()._dom_text_len >= 5, timeout=5000)
            qtbot.waitUntil(lambda: "paint" in phases, timeout=5000)
            assert phases["post"] <= phases["delta"] <= phases["card"] <= phases["paint"]
            assert window._is_streaming
            print("FIRST_TEXT", {k: round((t - start) * 1000, 1) for k, t in phases.items()})
        finally:
            release.set()
            server.shutdown()
        qtbot.waitUntil(lambda: not window.backend.session_snapshot(sid)["running"], timeout=10000)
