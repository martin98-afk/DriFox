"""Real host/worker consent route: a synthetic request can only resolve via user button."""

import os
import subprocess
import sys
import threading
from pathlib import Path


def _worker():
    import asyncio
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    import main
    from drifox_zero import configure

    configure(Path.cwd(), mode="cli")
    from plugins.foundation.infra import dispatch

    data = Path(os.environ["DRIFOX_DATA_DIR"])

    def request():
        if not (data / "request-consent").exists():
            dispatch.call_later(20, request)
            return

        def ask():
            from plugins.tool_backend.toolkit.mcp_tools import MCPClientManager
            try:
                decision = asyncio.run(MCPClientManager._ask_launch_consent("fixture", ["node", "fixture.js"], "fixture"))
                (data / "consent-decision").write_text(str(decision), encoding="utf-8")
            except Exception as exc:
                (data / "consent-decision").write_text(type(exc).__name__, encoding="utf-8")

        threading.Thread(target=ask, daemon=True).start()

    dispatch.call_later(20, request)
    main.main()


def _desktop():
    from drifox_zero import configure

    configure(Path.cwd(), mode="desktop")
    from drifox_zero.capabilities.bootstrap import ensure_runtime
    from drifox_zero.process_pool import start_process
    from plugins.backend_host.dependencies import bind_desktop, dispatch
    from plugins.qt_frontend.dispatch import install_dispatcher
    from PyQt5.QtWidgets import QApplication, QWidget
    from plugins.qt_frontend.qt import PushButton
    from plugins.qt_frontend.widgets import mcp_confirm_bar
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    app = QApplication([])
    assert app.platformName() == "offscreen"
    install_dispatcher()
    bind_desktop()
    ensure_runtime()
    parent = QWidget()
    TabManagerWindow.get_instance = lambda: parent
    assert mcp_confirm_bar.install()
    bridge = mcp_confirm_bar._bridge
    data = Path(os.environ["DRIFOX_DATA_DIR"])

    hub = start_process(entry=__file__, flag="--backend-worker", post=dispatch.post, parallel=True)
    try:
        assert dispatch.wait_for(lambda: hub.ready or hub.stopped.is_set(), 25000) and hub.ready
        assert hub.process.pid != os.getpid()
        (data / "request-consent").touch()
        outcome = data / "consent-decision"
        assert dispatch.wait_for(lambda: bool(bridge._bars) or outcome.exists(), 10000)
        assert not outcome.exists(), outcome.read_text()
        bar, = bridge._bars.values()
        deny = next(button for button in bar.findChildren(PushButton) if button.text() == "本次拒绝")
        deny.click()
        assert dispatch.wait_for(outcome.exists, 5000)
        assert outcome.read_text() == "deny"
        assert dispatch.wait_for(lambda: not bridge._bars, 2000)
    finally:
        hub.close()
        parent.close()


def test_worker_neutral_mcp_consent_reaches_desktop(tmp_path):
    root = Path(__file__).resolve().parents[2]
    env = {**os.environ, "DRIFOX_DATA_DIR": str(tmp_path), "HOME": str(tmp_path), "QT_QPA_PLATFORM": "offscreen",
           "DRIFOX_NO_CODEBUDDY_REFRESH": "1", "DRIFOX_SERVO_SWEEP": "0",
           "PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring"}
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env.pop(key, None)
    completed = subprocess.run([sys.executable, __file__], cwd=root, env=env, timeout=60, capture_output=True, text=True)
    assert completed.returncode == 0, completed.stdout + completed.stderr


if __name__ == "__main__":
    if "--backend-worker" in sys.argv:
        _worker()
    else:
        _desktop()
