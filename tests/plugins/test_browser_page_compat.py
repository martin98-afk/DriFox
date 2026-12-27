"""BrowserView 远端页面兼容脚本（IntersectionObserver 兜底）集成测试。"""

from __future__ import annotations

import importlib.util
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QUrl

from plugins.qt_frontend.widgets.servo_view import servo_host_path

pytestmark = pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")

_UI_DIR = Path(__file__).resolve().parents[2] / "plugins" / "system-browser" / "ui"
_PAGE = b"""<!doctype html><html><head><title>compat probe</title></head><body style="margin:0">
<div id="near" style="width:40px;height:40px;background:red"></div>
<div style="height:3000px"></div>
<div id="far" style="width:40px;height:40px;background:blue"></div>
<script>
window.__log = { io: typeof IntersectionObserver, near: null, far: null };
var io = new IntersectionObserver(function (entries) { window.__log.near = entries[0].isIntersecting; },
  { rootMargin: '0px 0px 256px 0px', threshold: 0.01 });
io.observe(document.getElementById('near'));
var io2 = new IntersectionObserver(function (entries) { window.__log.far = entries[0].isIntersecting; },
  { rootMargin: '0px 0px 256px 0px', threshold: 0.01 });
io2.observe(document.getElementById('far'));
</script></body></html>"""


def _load_browser_view():
    package_name = "_test_system_browser_ui"
    if package_name not in sys.modules:
        package = types.ModuleType(package_name)
        package.__path__ = [str(_UI_DIR)]
        sys.modules[package_name] = package
    spec = importlib.util.spec_from_file_location(f"{package_name}.browser_view", _UI_DIR / "browser_view.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _eval(view, qtbot, script, timeout=6000):
    out = []
    view.page().runJavaScript(script, out.append)
    qtbot.waitUntil(lambda: bool(out), timeout=timeout)
    return out[0]


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html;charset=utf-8")
        self.end_headers()
        self.wfile.write(_PAGE)

    def log_message(self, *_args):
        pass


def test_browser_view_injects_intersection_observer_for_remote_pages(qtbot, monkeypatch):
    browser_view = _load_browser_view()
    # 新版 Servo 原生提供 IntersectionObserver。单独标记脚本是否注入，验证本地与远程边界。
    monkeypatch.setattr(
        browser_view, "_PAGE_COMPAT_SCRIPT", "window.__compatLoaded = true;\n" + browser_view._PAGE_COMPAT_SCRIPT
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    view = browser_view.BrowserView(private=True)
    qtbot.addWidget(view)
    view.resize(800, 600)
    view.show()
    try:
        loaded = []
        view.loadFinished.connect(loaded.append)
        view.setHtml("<!doctype html><title>local</title><p>local</p>")
        qtbot.waitUntil(lambda: bool(loaded), timeout=30000)
        assert _eval(view, qtbot, "typeof window.__compatLoaded") == "undefined"

        loaded.clear()
        view.setUrl(QUrl(f"http://127.0.0.1:{server.server_port}/"))
        qtbot.waitUntil(lambda: bool(loaded), timeout=30000)
        qtbot.waitUntil(
            lambda: _eval(view, qtbot, "window.__log && window.__log.near !== null"),
            timeout=6000,
        )
        assert _eval(view, qtbot, "window.__compatLoaded") is True
        first = _eval(view, qtbot, "JSON.stringify(window.__log)")
        assert '"io":"function"' in first
        assert '"near":true' in first
        assert '"far":false' in first

        _eval(view, qtbot, "window.scrollTo(0, document.body.scrollHeight); 1")
        qtbot.waitUntil(
            lambda: _eval(view, qtbot, "window.__log.far === true"),
            timeout=6000,
        )
        assert _eval(view, qtbot, "window.__log.near") is False
    finally:
        if not sip.isdeleted(view) and hasattr(view._view, "shutdownRenderer"):
            view._view.shutdownRenderer()
        server.shutdown()
        worker.join(timeout=5)
