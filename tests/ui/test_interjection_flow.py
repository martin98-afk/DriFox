"""主窗口发送到真实运行时，旧 HTTP 流不返回也必须转向。"""

import threading
from http.server import ThreadingHTTPServer

import pytest

from tests.core.test_model_request_control import protocols as protocols
from tools.fake_llm import _Handler, _MODEL

pytestmark = pytest.mark.ui


def test_desktop_interjection_while_streaming(ui_app, qtbot, monkeypatch, protocols):
    from plugins.qt_frontend.widgets.message_card import MessageCard

    from importlib import import_module
    from plugins.runtime_service.registries import agent_runtime_registry

    from plugins.model_backend.registries.model_adapter_registry import ModelAdapterRegistry
    from plugins.model_backend.registries.serializer_registry import SerializerRegistry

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
    first, release = threading.Event(), threading.Event()
    calls = []
    prefix = "first-response-" * 15

    class Model(_Handler):
        def tool_request(self, request):
            calls.append(request["messages"])
            if len(calls) == 1:
                self.send_delta({"content": prefix})
                first.set()
                release.wait(12)
                self.reply = "obsolete-tail"
            else:
                self.reply = "corrected-result"
            self.chunks = 1

    def cards():
        return [w for i in range(window.chat_layout.count())
                if isinstance(w := window.chat_layout.itemAt(i).widget(), MessageCard)]

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .025}, daemon=True).start()
        cfg = {"模型名称": _MODEL, "provider": "openai", "API_KEY": "local-test",
               "API_URL": f"http://127.0.0.1:{server.server_port}/v1", "协议入口": "transport:openai_chat"}
        monkeypatch.setattr(window, "_get_session_model_config", lambda sid: cfg)
        monkeypatch.setattr(window, "_publish_title_request", lambda *a, **kw: None)
        try:
            errors = []
            window.backend.error_occurred.connect(lambda *args: errors.append(str(args)))
            window.backend.conversation_error.connect(lambda *args: errors.append(str(args)))
            window._on_send_clicked("initial-instruction")
            qtbot.waitUntil(lambda: first.is_set() or bool(errors), timeout=10000)
            assert first.is_set(), errors
            qtbot.waitUntil(lambda: any(prefix in card.get_plain_text() for card in cards()), timeout=3000)
            sid = window.session_manager.get_current_session().session_id
            assert window.backend.session_snapshot(sid)["running"]
            window.input_area.setPlainText("change-direction")
            window._on_send_clicked("change-direction")
            qtbot.waitUntil(lambda: len(calls) >= 2, timeout=5000)
            qtbot.waitUntil(lambda: not window._is_streaming, timeout=5000)
            assert len(calls) == 2 and "change-direction" in str(calls[-1])
            assert prefix not in str(calls[-1])
            assert not window.input_area.toPlainText()
            visible = [card.get_plain_text() for card in cards()]
            assert visible.count("change-direction") == 1, visible
            index = visible.index("change-direction")
            assert any(prefix in t for t in visible[:index]), visible
            history = window.session_manager.get_current_session().messages
            assert [m["content"] for m in history if m.get("_interrupted_by_user")] == [prefix], history
            assert any("corrected-result" in text for text in visible), visible
            assert not any("obsolete-tail" in text for text in visible)
            assert not any(getattr(card, "_interject_pending", False) for card in cards())
        finally:
            release.set()
            server.shutdown()
