"""通过真实 UI 加载器验证原样旧插件导入、延迟子模块导入和热重载。"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import sys
from threading import Thread
from types import ModuleType

from PyQt5.QtCore import QUrl
import pytest

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from drifox_zero.sdk import WebView
from plugins.qt_frontend.widgets.servo_view import servo_host_path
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


def test_plugin_routes_old_imports_even_when_qt_engine_is_installed(plugin, monkeypatch):
    legacy = ModuleType("PyQt5.QtWebEngineWidgets")
    legacy.QWebEngineView = type("QWebEngineView", (), {})
    monkeypatch.setitem(sys.modules, legacy.__name__, legacy)

    path, registry = plugin
    child = path / "ui" / "nested" / "views.py"
    write_text_keep_eol(child, _CHILD + """
class Player(widgets.QWebEngineView):
    pass

def optional_profile():
    from PyQt5.QtWebEngineWidgets import QWebEngineProfile
    return QWebEngineProfile()
""")
    assert registry.load_plugin("test-webview", path)
    entry = sys.modules["ui_plugin_test_webview"]
    assert entry.EntryView is WebView
    from ui_plugin_test_webview.nested import views

    assert issubclass(views.Player, WebView)
    with pytest.raises(ImportError, match="QWebEngineProfile"):
        views.optional_profile()
    assert sys.modules[legacy.__name__] is legacy
    assert registry.load_plugin("test-webview", path)
    assert sys.modules[entry.__name__].EntryView is WebView


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_unmodified_plugin_renders_local_remote_then_local(plugin, qtbot):
    path, registry = plugin
    assert registry.load_plugin("test-webview", path)
    view = sys.modules["ui_plugin_test_webview"].lazy_view()
    assert type(view) is WebView
    qtbot.addWidget(view)
    page = view.page()
    history = view.history()
    assert history is page.history()
    view.resize(600, 300)
    view.show()
    view.setZoomFactor(1.5)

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
        assert not history.canGoBack() and not history.canGoForward()
        width = evaluate("innerWidth")
        page.setZoomFactor(3.0)
        assert page.zoomFactor() == view.zoomFactor() == 3.0
        qtbot.waitUntil(lambda: abs(evaluate("innerWidth") * 2 - width) <= 2)
        view.setZoomFactor(1.5)

        qtbot.waitUntil(lambda: view.titles[-1:] == ["remote"])
        evaluate("document.title = '新标题'; history.pushState(null, '', '#updated'); true")
        qtbot.waitUntil(lambda: view.visited[-1].fragment() == "updated" and view.title() == "新标题")
        assert view.url() == view.visited[-1]
        with qtbot.waitSignal(view.loadFinished, timeout=10000):
            view.reload()
        assert starts == [True, True]
        qtbot.waitUntil(lambda: view.title() == "remote")
        assert evaluate("location.hash") == "#updated"
        qtbot.waitUntil(history.canGoBack)
        history.back()
        qtbot.waitUntil(lambda: not view.url().fragment() and history.canGoForward())
        assert not history.canGoBack()
        view.forward()
        qtbot.waitUntil(lambda: view.url().fragment() == "updated" and not history.canGoForward())
        with qtbot.waitSignal(view.loadFinished, timeout=10000):
            view.load(QUrl(f"http://127.0.0.1:{server.server_port}/second"))
        assert view.url().path() == "/second"
        view.back()
        qtbot.waitUntil(lambda: view.url().path() == "/final" and history.canGoForward())
        assert evaluate("location.hash") == "#updated"
        with qtbot.waitSignal(view.loadFinished, timeout=30000) as loaded:
            view.setHtml("<h1>返回本地</h1>")
        assert loaded.args == [True]
        assert not history.canGoBack() and not history.canGoForward()
        assert page.zoomFactor() == 1.5
        qtbot.waitUntil(lambda: abs(evaluate("innerWidth") - width) <= 1)
        html = []
        page.toHtml(html.append)
        qtbot.waitUntil(lambda: bool(html), timeout=5000)
        assert "<h1>返回本地</h1>" in html[0]
        with qtbot.waitSignal(view.renderProcessTerminated, timeout=5000) as exited:
            view._view._process.kill()
        assert exited.args[0] == 2
    finally:
        server.shutdown()
        server.server_close()
        worker.join()

@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_remote_servo_uses_explicit_connect_proxy(qtbot, monkeypatch):
    tunnels = []

    class Proxy(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_CONNECT(self):
            tunnels.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.close_connection = False

        def do_GET(self):
            body = b"<title>Loaded via proxy</title>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

    proxy = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
    thread = Thread(target=proxy.serve_forever)
    thread.start()
    try:
        monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{proxy.server_port}")
        monkeypatch.setenv("no_proxy", "")
        # 代理配置由子进程启动时继承，不能复用上个用例创建的远程宿主。
        monkeypatch.setattr("plugins.qt_frontend.widgets.servo_view._global_plugin_servo_owner", None)
        view = WebView()
        qtbot.addWidget(view)
        view.setUrl(QUrl("http://proxy-test.invalid/page"))
        qtbot.waitUntil(lambda: view.title() == "Loaded via proxy", timeout=15000)
        assert "proxy-test.invalid:80" in tunnels
    finally:
        proxy.shutdown()
        proxy.server_close()
        thread.join()

@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_local_webchannel_handshake_and_detach(qtbot, tmp_path):
    from PyQt5.QtCore import QObject, pyqtSlot
    from PyQt5.QtWebChannel import QWebChannel

    class Bridge(QObject):
        @pyqtSlot(str, result=str)
        def echo(self, value):
            return value

    view = WebView()
    qtbot.addWidget(view)
    page = view.page()
    channel = QWebChannel(page)
    bridge = Bridge(channel)
    channel.registerObject("test", bridge)
    page.setWebChannel(channel)
    assert page.webChannel() is channel
    for title in ("首次加载", "切换文档"):
        html = (
            '<script src="qrc:///qtwebchannel/qwebchannel.js"></script>'
            '<script>new QWebChannel(qt.webChannelTransport, ch => '
            f'ch.objects.test.echo("{title}", value => document.title = value))</script>'
        )
        view.setHtml(html)
        qtbot.waitUntil(lambda: view.title() == title, timeout=15000)
    outside = tmp_path / "outside.html"
    write_text_keep_eol(outside, "<script>document.title = typeof window.qt</script>")
    view.load(QUrl.fromLocalFile(str(outside)))
    qtbot.waitUntil(lambda: view.title() == "undefined", timeout=15000)
    page.setWebChannel(None)
    assert page.webChannel() is None
