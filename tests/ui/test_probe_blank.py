"""临时诊断：target=_blank 与 window.open 在 Servo 中的行为。"""
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import threading
import pytest
from PyQt5.QtCore import QPoint, Qt
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.widgets.servo_view import servo_host_path
from plugins.qt_frontend.widgets.tab_panel import TabPanel
PAGES = {
    "/": b"""<!doctype html><style>body{margin:0}a{display:block;width:300px;height:60px;background:#ccc}</style>
<a id=blank href="/target" target="_blank">blank</a>
<a id=self href="/self">self</a>""",
    "/target": b"<!doctype html><title>target</title><h1>target page</h1>",
    "/self": b"<!doctype html><title>self</title><h1>self page</h1>",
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
def test_target_blank(ui_app, qtbot):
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
        from ui_plugin_system_browser.browser_window import _get_current_card, browser_cards
        card = _get_current_card()
        assert card is not None
        view = card._current_view()
        opened = []
        view.openLinkRequested.connect(opened.append)
        card.handle_browser_command(f"http://127.0.0.1:{port}/")
        qtbot.wait(2000)
        servo = view.focusProxy() or view
        print("start:", view.url().toString(), "tabs:", len(browser_cards()))
        # 点击 target=_blank 链接
        qtbot.mouseClick(servo, Qt.LeftButton, pos=QPoint(50, 30))
        qtbot.wait(1500)
        print("after blank click: url=", view.url().toString(), "tabs=", len(browser_cards()), "opened=", opened)
        # 点击同页链接
        qtbot.mouseClick(servo, Qt.LeftButton, pos=QPoint(50, 90))
        qtbot.wait(1500)
        print("after self click: url=", view.url().toString(), "tabs=", len(browser_cards()), "opened=", opened)
        # window.open 走同一条 request_create_new 路径
        card.handle_browser_command(f"http://127.0.0.1:{port}/")
        qtbot.wait(1500)
        opened.clear()
        view.page().runJavaScript("window.open('/target')")
        qtbot.wait(1200)
        print("after window.open: tabs=", len(browser_cards()), "opened=", opened)
        print("stderr:", servo._stderr[-800:])
    finally:
        server.shutdown()
