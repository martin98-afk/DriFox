"""临时诊断：remote 页面点击链接导航 + Ctrl+wheel 缩放。"""
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import threading
import pytest
from PyQt5.QtCore import QPoint, Qt
from app.plugins.registries.ui_plugin_registry import UIPluginRegistry
from app.widgets.servo_view import servo_host_path
from app.widgets.tab_panel import TabPanel
PAGES = {
    "/": b"""<!doctype html><style>body{margin:0}a{display:block;width:200px;height:100px;background:#ccc}</style>
<a id=go href="/next">go</a>""",
    "/next": b"""<!doctype html><title>next</title><h1 id=n>next page</h1>""",
}
class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = PAGES.get(self.path, b"missing")
        self.send_response(200 if self.path in PAGES else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *args):
        pass
@pytest.mark.ui
@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_link_click_and_ctrl_wheel(ui_app, qtbot):
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    try:
        registry = UIPluginRegistry.get_instance()
        if "browser" not in registry._floating_cards:
            plugin_path = Path(__file__).resolve().parents[2] / "plugins" / "system-browser"
            assert registry.load_plugin("system-browser", plugin_path)
        sidebar = ui_app["tm"].findChild(TabPanel)
        sidebar._on_ui_plugin_clicked("browser")
        from ui_plugin_system_browser.browser_window import _get_current_card
        card = _get_current_card()
        assert card is not None
        view = card._current_view()
        card.handle_browser_command(f"http://127.0.0.1:{port}/")
        qtbot.wait(2000)
        servo = view.focusProxy() or view
        print("start url:", view.url().toString())
        qtbot.mouseClick(servo, Qt.LeftButton, pos=QPoint(50, 50))
        qtbot.wait(2000)
        print("after click url:", view.url().toString())
        print("title:", view.title())
        print("stderr:", servo._stderr[-800:])
        # Ctrl+wheel 缩放
        before = view.zoomFactor()
        from PyQt5.QtGui import QWheelEvent
        from PyQt5.QtCore import QPointF
        ev = QWheelEvent(
            QPointF(50, 50), QPointF(servo.mapToGlobal(QPoint(50, 50))),
            QPoint(0, 0), QPoint(0, 120), Qt.NoButton, Qt.ControlModifier, Qt.NoScrollPhase, False,
        )
        from PyQt5.QtWidgets import QApplication
        QApplication.sendEvent(servo, ev)
        qtbot.wait(500)
        print("zoom before/after ctrl+wheel:", before, view.zoomFactor())
        assert "/next" in view.url().toString()
    finally:
        server.shutdown()
