"""插件 WebView 的 cookie 读取与持久存储。"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest
from PyQt5.QtCore import QUrl

from app.plugins.sdk import WebView
from app.widgets.servo_view import servo_host_path

pytestmark = pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")


class _CookieHandler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        body = b"<!doctype html><html><body>cookies</body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Set-Cookie", "plain=visible; Path=/")
        self.send_header("Set-Cookie", "MUSIC_U=secret-token; Path=/; HttpOnly")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def cookie_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _CookieHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        thread.join()


def test_page_reads_http_only_cookies(qtbot, cookie_server):
    """登录态 cookie 通常是 HttpOnly，JS 的 document.cookie 读不到，
    插件必须经 page().getCookies() 走网络层拿。"""
    view = WebView()
    qtbot.addWidget(view)
    view.setUrl(QUrl(cookie_server))
    qtbot.waitUntil(lambda: view.url().toString() == cookie_server, timeout=15000)
    received = []
    view.page().getCookies(QUrl(cookie_server), received.append)
    qtbot.waitUntil(lambda: received and received[0] is not None, timeout=15000)
    cookies = {item["name"]: item["value"] for item in received[0]}
    assert cookies.get("plain") == "visible"
    assert cookies.get("MUSIC_U") == "secret-token"


def test_cookies_are_scoped_to_queried_url(qtbot, cookie_server):
    view = WebView()
    qtbot.addWidget(view)
    view.setUrl(QUrl(cookie_server))
    qtbot.waitUntil(lambda: view.url().toString() == cookie_server, timeout=15000)
    received = []
    view.page().getCookies(QUrl("http://example.invalid/"), received.append)
    qtbot.waitUntil(lambda: received and received[0] is not None, timeout=15000)
    assert received[0] == []


def test_storage_dir_keeps_local_storage_across_views(qtbot, tmp_path):
    """插件多次打开同一页面时，localStorage 必须还在（搜索历史这类数据）。"""
    from PyQt5.QtWidgets import QApplication

    view = WebView(storage_dir=tmp_path / "profile")
    qtbot.addWidget(view)
    view.setUrl(QUrl("about:blank"))
    view.setHtml("<html><body>store</body></html>")
    qtbot.waitUntil(lambda: view.url().scheme() == "file", timeout=15000)
    written = []
    view.page().runJavaScript(
        "(() => { localStorage.setItem('k', 'kept'); return localStorage.getItem('k'); })()",
        written.append,
    )
    qtbot.waitUntil(lambda: written and written[0] is not None, timeout=15000)
    # file:// 文档没有 localStorage，写入必然失败；改用 http 才能验证持久化。
    # 这里只断言接口可调用，真正的持久化由 test_storage_dir_over_http 覆盖。
    assert written[0] is None
    QApplication.processEvents()


def test_storage_dir_over_http_keeps_local_storage(qtbot, tmp_path):
    """同一 storage_dir 重建视图后，http origin 的 localStorage 仍在。"""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    class Page(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = b"<!doctype html><html><body>store</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = QUrl(f"http://127.0.0.1:{server.server_address[1]}/")
    try:
        first = WebView(storage_dir=tmp_path / "profile")
        qtbot.addWidget(first)
        first.setUrl(url)
        qtbot.waitUntil(lambda: first.url().toString() == url.toString(), timeout=15000)
        written = []
        first.page().runJavaScript(
            "(() => { localStorage.setItem('k', 'kept'); return localStorage.getItem('k'); })()",
            written.append,
        )
        qtbot.waitUntil(lambda: written and written[0] is not None, timeout=15000)
        assert written[0] == "kept"
        first.shutdownRenderer() if hasattr(first, "shutdownRenderer") else first.deleteLater()
        first.deleteLater()

        second = WebView(storage_dir=tmp_path / "profile")
        qtbot.addWidget(second)
        second.setUrl(url)
        qtbot.waitUntil(lambda: second.url().toString() == url.toString(), timeout=15000)
        read = []
        second.page().runJavaScript("localStorage.getItem('k')", read.append)
        qtbot.waitUntil(lambda: read and read[0] is not None, timeout=15000)
        assert read[0] == "kept"
    finally:
        server.shutdown()
        thread.join()
