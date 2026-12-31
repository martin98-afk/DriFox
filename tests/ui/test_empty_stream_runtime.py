"""模型服务器返回 HTTP 200 后直接结束。检查真实运行时如何向窗口报告终态。"""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module

import pytest

from tests.core.test_model_request_control import protocols as protocols
from tools.fake_llm import _MODEL

pytestmark = pytest.mark.ui


@pytest.mark.parametrize("protocol", ["openai_chat", "openai_responses"])
def test_empty_stream_runtime(ui_app, qtbot, monkeypatch, protocols, protocol):
    from plugins.runtime_service.registries import agent_runtime_registry
    from plugins.model_backend.registries.model_adapter_registry import ModelAdapterRegistry
    from plugins.model_backend.registries.serializer_registry import SerializerRegistry
    from plugins.qt_frontend.widgets.message_card import MessageCard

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
    calls = []

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("content-length", "0")))
            calls.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", "0")
            self.end_headers()

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.025}, daemon=True).start()
        cfg = {
            "模型名称": _MODEL,
            "provider": "openai",
            "API_KEY": "local-test",
            "API_URL": f"http://127.0.0.1:{server.server_port}/v1",
            "协议入口": "transport:" + protocol,
        }
        monkeypatch.setattr(window, "_get_session_model_config", lambda sid: cfg)
        monkeypatch.setattr(window, "_publish_title_request", lambda *a, **kw: None)
        errors = []

        def error(*args):
            errors.append(str(args))

        window.backend.error_occurred.connect(error)
        window.backend.conversation_error.connect(error)
        try:
            sid = window._current_session_id
            window._on_send_clicked("empty stream probe")
            qtbot.waitUntil(lambda: bool(calls), timeout=10000)
            qtbot.waitUntil(lambda: not window._is_streaming, timeout=12000)
            qtbot.waitUntil(
                lambda: any(
                    isinstance(card := window.chat_layout.itemAt(i).widget(), MessageCard)
                    and card.role == "assistant"
                    and card.error
                    and card._error_card is not None
                    and not card._error_card.isHidden()
                    and "空响应" in card._error_card._raw_text
                    for i in range(window.chat_layout.count())
                ),
                timeout=3000,
            )
            # 错误卡先显示，执行器清理后服务才会释放当前轮的运行槽。
            qtbot.waitUntil(lambda: not window.backend.session_snapshot(sid)["running"], timeout=3000)
            state = window.backend.session_snapshot(sid)
            assert len(calls) == 1
            assert errors or (state.get("activity") or {}).get("state") == "error"
        finally:
            window.backend.error_occurred.disconnect(error)
            window.backend.conversation_error.disconnect(error)
            server.shutdown()
