"""在离屏工作台验证本地 HTTP 页面链接导航和 Ctrl 加滚轮缩放。"""
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import threading
import pytest
from PyQt5.QtCore import QPoint, Qt
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.widgets.servo_view import servo_host_path
from plugins.qt_frontend.widgets.tab_panel import TabPanel
PAGES = {
    "/": b"""<!doctype html><title>local link probe</title><style>body{margin:0}a{display:block;width:200px;height:100px;background:#ccc}</style>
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
        card.handle_browser_command(f"http://127.0.0.1:{port}/")
        current = _get_current_card()
        assert current is not None and current is not card
        view = current._current_view()
        servo = view.focusProxy() or view
        # 标题到达时页面可能还全白。等灰色链接实际出现在点击位置，只发一次点击。
        def link_visible():
            if not servo.isVisible() or view.title() != "local link probe":
                return False
            frame = servo.grab().toImage()
            point = QPoint(50, 50) * frame.devicePixelRatio()
            return frame.rect().contains(point) and frame.pixelColor(point).name() == "#cccccc"

        qtbot.waitUntil(link_visible, timeout=15000)
        from ui_plugin_system_browser.control_server import _run_js_sync

        qtbot.waitUntil(
            lambda: _run_js_sync(
                view, "document.readyState === 'complete' && document.elementFromPoint(50, 50)?.id === 'go'"
            ) is True,
            timeout=5000,
        )
        qtbot.mouseClick(servo, Qt.LeftButton, pos=QPoint(50, 50))
        qtbot.waitUntil(lambda: view.title() == "next", timeout=15000)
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
        qtbot.waitUntil(lambda: view.zoomFactor() > before, timeout=5000)
        assert "/next" in view.url().toString()
        current._close_card()
        card._close_card()
    finally:
        server.shutdown()
        server.server_close()
