"""通过真实 UI 加载器验证原样旧插件导入、延迟子模块导入和热重载。"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import sys
from threading import Thread
from types import ModuleType

from PyQt5.QtCore import QUrl
import pytest

from app.plugins.registries.ui_plugin_registry import UIPluginRegistry
from app.plugins.sdk import WebView
from app.widgets.servo_view import servo_host_path
from tools.eol_guard import write_text_keep_eol

_ROOT = """from PyQt5.QtWebEngineWidgets import QWebEngineView as EntryView
def register_ui(registry):
    pass
def lazy_view():
    from .nested.views import make_view
    return make_view()
"""
_CHILD = """from PyQt5 import QtCore, QtWebEngineWidgets
import PyQt5.QtWebEngineWidgets as widgets
def make_view():
    assert QtCore.QUrl and widgets.QWebEngineView is QtWebEngineWidgets.QWebEngineView
    view = widgets.QWebEngineView()
    view.visited = []
    view.titles = []
    view.urlChanged.connect(view.visited.append)
    view.titleChanged.connect(view.titles.append)
    return view

def refresh(view):
    view.reload()
    return view.title()
"""


@pytest.fixture
def plugin(tmp_path):
    ui = tmp_path / "ui"
    (ui / "nested").mkdir(parents=True)
    write_text_keep_eol(ui / "__init__.py", _ROOT)
    write_text_keep_eol(ui / "nested" / "views.py", _CHILD)
    registry = UIPluginRegistry()
    try:
        yield tmp_path, registry
    finally:
        registry.unload_plugin("test-webview")


def test_reload_rechecks_whole_plugin_and_keeps_host_imports(plugin, monkeypatch):
    # 默认开发依赖不安装旧内核。用独立模块验证插件路由不会改写进程级导入。
    legacy = ModuleType("PyQt5.QtWebEngineWidgets")
    legacy.QWebEngineView = QWebEngineView = type("QWebEngineView", (), {})
    monkeypatch.setitem(sys.modules, legacy.__name__, legacy)

    path, registry = plugin
    monkeypatch.setattr("app.widgets.servo_view.servo_host_path", lambda: path / "host")
    assert registry.load_plugin("test-webview", path)
    module = sys.modules["ui_plugin_test_webview"]
    assert module.EntryView is WebView
    assert QWebEngineView is not WebView
    child = path / "ui" / "nested" / "views.py"
    write_text_keep_eol(child, _CHILD + "\ndef profile(view):\n    return view.page().profile()\n")
    assert registry.load_plugin("test-webview", path)
    assert sys.modules[module.__name__].EntryView is QWebEngineView
    write_text_keep_eol(child, _CHILD)
    assert registry.load_plugin("test-webview", path)
    assert sys.modules[module.__name__].EntryView is WebView


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_unmodified_plugin_renders_local_remote_then_local(plugin, qtbot):
    path, registry = plugin
    assert registry.load_plugin("test-webview", path)
    view = sys.modules["ui_plugin_test_webview"].lazy_view()
    assert type(view) is WebView
    qtbot.addWidget(view)
    page = view.page()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/start":
                self.send_response(302)
                self.send_header("Location", "/final")
            else:
                self.send_response(200)
                self.send_header("Content-Type", "text/html;charset=UTF-8")
            self.end_headers()
            if self.path == "/final":
                self.wfile.write(b"<title>remote</title><p>served over HTTP</p>")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = Thread(target=server.serve_forever)
    worker.start()
    try:

        def evaluate(script):
            result = []
            page.runJavaScript(script, result.append)
            qtbot.waitUntil(lambda: bool(result), timeout=5000)
            return result[0]

        with qtbot.waitSignal(view.loadFinished, timeout=30000) as loaded:
            view.setHtml("<title>本地</title><a href='item'>link</a>", QUrl("https://example.org/assets/"))
        assert loaded.args == [True]
        assert evaluate("[document.title, document.links[0].href]") == ["本地", "https://example.org/assets/item"]
        qtbot.waitUntil(lambda: view.title() == "本地")
        with qtbot.waitSignal(view.loadFinished, timeout=10000):
            view.reload()
        assert evaluate("document.links[0].href") == "https://example.org/assets/item"

        starts = []
        view.loadStarted.connect(lambda: starts.append(True))
        with qtbot.waitSignal(view.loadFinished, timeout=30000) as loaded:
            view.load(QUrl(f"http://127.0.0.1:{server.server_port}/start"))
        assert loaded.args == [True]
        assert view.url().path() == "/final"
        text = []
        page.toPlainText(text.append)
        qtbot.waitUntil(lambda: bool(text), timeout=5000)
        assert text == ["served over HTTP"]
        assert starts and view.visited[-1].path() == "/final"
        qtbot.waitUntil(lambda: view.titles[-1:] == ["remote"])
        evaluate("document.title = '新标题'; history.pushState(null, '', '#updated'); true")
        qtbot.waitUntil(lambda: view.visited[-1].fragment() == "updated" and view.title() == "新标题")
        assert view.url() == view.visited[-1]
        with qtbot.waitSignal(view.loadFinished, timeout=10000):
            view.reload()
        assert starts == [True, True]
        qtbot.waitUntil(lambda: view.title() == "remote")
        assert evaluate("location.hash") == "#updated"
        with qtbot.waitSignal(view.loadFinished, timeout=30000) as loaded:
            view.setHtml("<h1>返回本地</h1>")
        assert loaded.args == [True]
        html = []
        page.toHtml(html.append)
        qtbot.waitUntil(lambda: bool(html), timeout=5000)
        assert "<h1>返回本地</h1>" in html[0]
    finally:
        server.shutdown()
        server.server_close()
        worker.join()
