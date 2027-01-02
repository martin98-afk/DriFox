"""Real Qt click → projection transport → worker → next local model request."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from http.server import ThreadingHTTPServer


def _desktop():
    from drifox_zero import configure

    configure(Path.cwd(), mode="desktop")
    from drifox_zero.process_pool import start_process
    from plugins.backend_host.dependencies import bind_desktop, dispatch
    from plugins.qt_frontend.dispatch import install_dispatcher
    from PyQt5.QtWidgets import QApplication, QWidget
    from PyQt5.QtTest import QTest
    from PyQt5.QtCore import Qt
    from plugins.qt_frontend.session_client import SessionClient
    from plugins.qt_frontend.widgets.composer_buttons import EffortButton
    from plugins.qt_frontend import main_widget, window_registry
    from plugins.qt_frontend.capabilities.conversation import _model_set
    from plugins.qt_frontend.dependencies import model_selection
    from plugins.foundation.utils.config import Settings

    app = QApplication([])
    install_dispatcher()
    bind_desktop()
    hub = start_process(entry="main.py", flag="--backend-worker", post=dispatch.post, parallel=True)
    windows = []
    try:
        assert dispatch.wait_for(lambda: hub.ready or hub.stopped.is_set(), 25000) and hub.ready
        assert hub.process.pid != os.getpid()
        config = Settings.get_instance()
        cid = next(iter(config.llm_saved_providers.value))
        model = "effort-model"
        other_model = "plain-model"

        def create(name):
            win = main_widget.OpenAIChatToolWindow.__new__(main_widget.OpenAIChatToolWindow)
            QWidget.__init__(win)
            win._window_id = name
            win._is_destroyed = False
            win.backend = SessionClient(name, win)
            win.session_manager = win.backend.session_manager
            win.backend.initialize(workdir=str(Path.home()))
            session = win.backend.create_session(trigger_hook=False)
            win.backend.bind_ui_session(session.session_id, session)
            win._displayed_session_id = session.session_id
            win.cfg = config
            win._current_provider_name = cid
            win._current_model_name = model
            win._valid_configs = model_selection.provider_configs(config.llm_saved_providers.value)
            win.backend.set_session_model(session.session_id, cid, model, "openai")
            win.effort_btn = EffortButton(None)
            win.effort_btn.clicked.connect(win._cycle_effort_level)
            win._update_settings_effort_btn()
            win.effort_btn.show()
            window_registry.register_window(win)
            windows.append(win)
            return win, session

        # Construct the production window and its actual composer toolbar. The welcome
        # card deliberately has no displayed messages, but the composer owns a session.
        from unittest.mock import patch
        from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

        tm = TabManagerWindow.create_instance()
        tm.complete_construction()
        with patch.object(main_widget.OpenAIChatToolWindow, "_global_auto_update_checked", True):
            win = main_widget.OpenAIChatToolWindow(tm)
        tm.add_window(win)
        tm.show()
        assert dispatch.wait_for(lambda: not win._initialization_in_progress, 30000)
        assert dispatch.wait_for(lambda: win.effort_btn.isVisible() and win._displayed_session_id is None, 10000)
        session = win.session_manager.get_current_session()
        assert win._current_session_id == session.session_id
        assert win.backend.selected_session_id == session.session_id
        assert win.effort_btn.isEnabled()
        assert QApplication.widgetAt(win.effort_btn.mapToGlobal(win.effort_btn.rect().center())) is win.effort_btn
        print("WELCOME", win._displayed_session_id, win._current_session_id, win.effort_btn.toolTip(), flush=True)
        QTest.mouseClick(win.effort_btn, Qt.LeftButton)
        print("WELCOME AFTER", win.effort_btn.toolTip(), flush=True)
        assert "（medium）" in win.effort_btn.toolTip(), win.effort_btn.toolTip()
        assert win.effort_btn.label.text() == "均衡"
        win._update_settings_effort_btn()
        assert "（medium）" in win.effort_btn.toolTip(), "welcome refresh lost session override"
        # First send uses the actual composer and captures the transport payload.
        payload_path = Path(os.environ["DRIFOX_DATA_DIR"]) / "payload.json"
        win.input_area.setPlainText("welcome-reasoning-test")
        assert win.input_area.send_btn.isEnabled()
        QTest.mouseClick(win.input_area.send_btn, Qt.LeftButton)
        assert dispatch.wait_for(payload_path.exists, 30000)
        payload = json.loads(payload_path.read_text())
        assert payload["model"] == model and payload["reasoning_effort"] == "medium", payload
        payload_path.unlink()
        assert dispatch.wait_for(lambda: not win._is_streaming and win._displayed_session_id == session.session_id, 30000)
        # The same real toolbar in the nonempty message-view state still cycles.
        QTest.mouseClick(win.effort_btn, Qt.LeftButton)
        assert "（high）" in win.effort_btn.toolTip()
        assert win.effort_btn.label.text() == "深入"
        win._update_settings_effort_btn()
        assert "（high）" in win.effort_btn.toolTip()
        win.backend.persist_session(session.session_id)

        # Exercise the actual new-chat flow, not a manually nulled ID.
        win._create_new_session(interactive=True)
        assert dispatch.wait_for(lambda: win._current_session_id != session.session_id
                                 and not win.__dict__.get("_history_activation_pending")
                                 and win._displayed_session_id is None, 30000)
        win._update_settings_effort_btn()
        assert "（low）" in win.effort_btn.toolTip()
        assert win.effort_btn.label.text() == "轻量"
        QTest.mouseClick(win.effort_btn, Qt.LeftButton)
        assert "（medium）" in win.effort_btn.toolTip()
        assert win.effort_btn.label.text() == "均衡"
        win._update_settings_effort_btn()
        assert "（medium）" in win.effort_btn.toolTip()
        new_sid = win._current_session_id
        win.input_area.setPlainText("new-reasoning-test")
        QTest.mouseClick(win.input_area.send_btn, Qt.LeftButton)
        assert dispatch.wait_for(payload_path.exists, 30000)
        payload = json.loads(payload_path.read_text())
        assert payload["model"] == model and payload["reasoning_effort"] == "medium", payload
        payload_path.unlink()
        assert dispatch.wait_for(lambda: not win._is_streaming and win._displayed_session_id == new_sid, 30000)
        restored = win.backend._send("restore_history", session.session_id)
        assert restored.metadata["reasoning_effort_override"]["effort"] == "high"
        win._display_current_session()
        win._update_settings_effort_btn()
        assert "（high）" in win.effort_btn.toolTip()
        tm.cleanup()

        win, session = create("effort-A")
        other, foreign = create("effort-B")
        sid = session.session_id
        button = win.effort_btn

        def assert_effort(value):
            assert f"（{value}）" in button.toolTip(), button.toolTip()
            assert win._get_session_model_config(sid)["思考等级"] == value
            # This snapshot bypasses the GUI mirror and proves actual worker state.
            packet = win.backend._transport.clients[win.backend._key]["snapshot"]()["record"]
            if value != "low" or "reasoning_effort_override" in packet["metadata"]:
                assert packet["metadata"]["reasoning_effort_override"]["effort"] == value

        for expected in ("medium", "high", "low", "medium"):
            QTest.mouseClick(button, Qt.LeftButton)
            assert_effort(expected)
        assert other._get_session_model_config(foreign.session_id)["思考等级"] == "low"
        assert not other.backend.session_effort(sid, provider=cid, model=model, cycle=True)["ok"]

        sdk = _model_set(win)
        keys = dict(window_id=win._window_id, session_id=sid, effort_only=True, config_id=cid, model=model)
        assert sdk(**keys)["effort"]["value"] == "medium"
        assert not sdk(**dict(keys, window_id=other._window_id), effort="high")["ok"]
        assert not sdk(**dict(keys, model=other_model), effort="high")["ok"]
        assert not sdk(**keys, effort="unknown")["ok"]
        assert sdk(**keys, effort="high")["effort"]["value"] == "high"
        assert_effort("high")
        assert sdk(**keys, effort="")["effort"]["value"] == "low"
        assert "reasoning_effort_override" not in win.backend.session_by_id(sid).metadata

        QTest.mouseClick(button, Qt.LeftButton)
        assert_effort("medium")
        win.backend.set_session_model(sid, cid, other_model, "openai")
        win._current_model_name = other_model
        win._update_settings_effort_btn()
        assert button.isHidden()
        assert not win.backend.session_effort(sid, provider=cid, model=other_model, cycle=True)["changed"]
        win.backend.set_session_model(sid, cid, model, "openai")
        win._current_model_name = model
        win._update_settings_effort_btn()
        assert_effort("medium")

        # No frontend _llm_config supplied: the worker's own session getter must
        # apply the override rather than falling back to the model's low default.
        assert win.backend.send_message_to_engine("reasoning-test", _target_session_id=sid)
        assert dispatch.wait_for(lambda: (Path(os.environ["DRIFOX_DATA_DIR"]) / "payload.json").exists(), 30000)
        payload = json.loads((Path(os.environ["DRIFOX_DATA_DIR"]) / "payload.json").read_text())
        assert payload["model"] == model and payload["reasoning_effort"] == "medium", payload
        assert dispatch.wait_for(lambda: not win.backend.session_snapshot(sid).get("running"), 30000)
        win.backend.persist_session(sid)
        QTest.mouseClick(button, Qt.LeftButton)
        assert_effort("high")
        next_session = win.backend.create_session(trigger_hook=False)
        win.backend.bind_ui_session(next_session.session_id, next_session)
        assert not win.backend.session_effort(sid, provider=cid, model=model, cycle=True)["ok"]
        # The public setter still targets an owned background session, not the foreground.
        assert sdk(**keys, effort="medium")["effort"]["value"] == "medium"
        restored = win.backend._send("restore_history", sid)
        assert restored.metadata["reasoning_effort_override"]["effort"] == "medium"
        print("PASS Qt click, multi-level, model switch, SDK, cross-window denial, actual request, persistence", flush=True)
    finally:
        for win in windows:
            window_registry.unregister_window(win)
            win.effort_btn.close()
            win.backend.cleanup()
        hub.close()


def test_reasoning_effort_worker_process(tmp_path):
    from tools.fake_llm import _Handler

    data = tmp_path / "data"
    data.mkdir()

    class Model(_Handler):
        chunks = 1
        interval = 0

        def tool_request(self, request):
            if any(row.get("role") == "user" and "reasoning-test" in str(row.get("content")) for row in request["messages"]):
                target = data / "payload.json"
                target.with_suffix(".tmp").write_text(json.dumps(request))
                target.with_suffix(".tmp").replace(target)
            return None

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        config = {
            "General": {"UseSystemKeyring": False, "SecretMode": "none", "AutoCheckUpdate": False},
            "LLM": {"SelectedModel": "fake", "SavedProviders": {"fake": {
                "provider": "openai", "provider_name": "openai", "模型名称": "effort-model",
                "模型列表": ["effort-model", "plain-model"],
                "API_URL": f"http://127.0.0.1:{server.server_port}/v1", "API_KEY": "local-test", "认证方式": "bearer",
            }}, "ModelOverrides": {
                "openai||effort-model": {"思考模式": True, "思考等级": "low", "声明_支持思考": True,
                    "声明_思考参数": "reasoning_effort", "声明_思考强度": ["low", "medium", "high"]},
                "openai||plain-model": {"声明_支持思考": False},
            }},
        }
        (data / "app.config").write_text(json.dumps(config), encoding="utf-8")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        root = Path(__file__).resolve().parents[2]
        # No external proxy is needed for the loopback synthetic provider.
        env = {key: value for key, value in os.environ.items()
               if key.lower() not in ("http_proxy", "https_proxy", "all_proxy")}
        try:
            run = subprocess.run([sys.executable, __file__], cwd=root, env={
                **env, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path), "DRIFOX_DATA_DIR": str(data),
                "QT_QPA_PLATFORM": "offscreen", "DRIFOX_NO_CODEBUDDY_REFRESH": "1", "DRIFOX_NO_CODEX_RESET_FEED": "1",
                "DRIFOX_SERVO_SWEEP": "0", "NO_PROXY": "localhost,127.0.0.1",
                "PYTHONPATH": os.pathsep.join(map(str, (root, root / "drifox-zero"))),
            }, capture_output=True, timeout=100, text=True)
        finally:
            server.shutdown()
        assert run.returncode == 0, run.stdout + run.stderr[-12000:]


if __name__ == "__main__":
    _desktop()
