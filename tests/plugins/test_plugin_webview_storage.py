"""插件 WebView 的 cookie 读取与持久存储。"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest
from PyQt5.QtCore import QUrl

from drifox_zero.sdk import WebView
from plugins.qt_frontend.widgets.servo_view import servo_host_path

pytestmark = pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")


def _shutdown(view, qtbot):
    """显式结束渲染进程并等它退出。

    用例之间共享同一个 QApplication，残留的 Servo 进程会和后续用例抢资源，
    表现为随机 15s 超时（实测）。
    """
    from PyQt5.QtCore import QProcess

    process = view._view._process
    if process.state() == QProcess.NotRunning:
        return
    finished = []
    process.finished.connect(lambda code, status: finished.append(code))
    process.close_view()
    qtbot.waitUntil(lambda: bool(finished) or process.state() == QProcess.NotRunning, timeout=15000)


class _CookieHandler(BaseHTTPRequestHandler):
    received_cookies = []

    def do_GET(self):  # noqa: N802
        type(self).received_cookies.append(self.headers.get("Cookie", ""))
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
    view.resize(600, 300)
    view.show()
    with qtbot.waitSignal(view.loadFinished, timeout=30000):
        view.setUrl(QUrl(cookie_server))
    received = []
    view.page().getCookies(QUrl(cookie_server), received.append)
    qtbot.waitUntil(lambda: bool(received) and received[0] is not None, timeout=15000)
    cookies = {item["name"]: item["value"] for item in received[0]}
    assert cookies.get("plain") == "visible"
    assert cookies.get("MUSIC_U") == "secret-token"
    _shutdown(view, qtbot)


def test_cookies_are_scoped_to_queried_url(qtbot, cookie_server):
    view = WebView()
    qtbot.addWidget(view)
    view.resize(600, 300)
    view.show()
    with qtbot.waitSignal(view.loadFinished, timeout=30000):
        view.setUrl(QUrl(cookie_server))
    received = []
    view.page().getCookies(QUrl("http://example.invalid/"), received.append)
    qtbot.waitUntil(lambda: bool(received) and received[0] is not None, timeout=15000)
    assert received[0] == []
    _shutdown(view, qtbot)


def test_page_writes_reads_deletes_and_clears_cookies(qtbot, cookie_server):
    """插件可通过 page().setCookie 注入登录态（含 HttpOnly），并删除或清空。"""
    view = WebView()
    qtbot.addWidget(view)
    view.resize(600, 300)
    view.show()
    with qtbot.waitSignal(view.loadFinished, timeout=30000):
        view.setUrl(QUrl(cookie_server))
    _CookieHandler.received_cookies.clear()

    def call(method, *args, **kwargs):
        result = []
        method(*args, result.append, **kwargs)
        qtbot.waitUntil(lambda: len(result) == 1, timeout=15000)
        return result[0]

    def cookies(source="http"):
        values = []
        view.page().getCookies(QUrl(cookie_server), values.append, source=source)
        qtbot.waitUntil(lambda: bool(values) and values[0] is not None, timeout=15000)
        return values[0]

    assert call(
        view.page().setCookie,
        QUrl(cookie_server),
        {
            "name": "INJECTED",
            "value": "token-1",
            "path": "/",
            "http_only": True,
            "same_site": "lax",
            "max_age": 600,
        },
    ) is True
    item = next(c for c in cookies() if c["name"] == "INJECTED")
    assert item["value"] == "token-1"
    assert item["http_only"] is True
    assert item["same_site"] == "lax"
    assert item["max_age"] == 600
    assert item["path"] == "/"

    # source="non_http" 按 document.cookie 语义过滤 HttpOnly。
    assert all(c["name"] != "INJECTED" for c in cookies("non_http"))

    # 字符串形式（Set-Cookie 格式）写入。
    assert call(view.page().setCookie, QUrl(cookie_server), "EXTRA=s; Path=/") is True
    assert any(c["name"] == "EXTRA" and c["value"] == "s" for c in cookies())

    # 重新加载页面，服务端应收到注入的 cookie。
    with qtbot.waitSignal(view.loadFinished, timeout=30000):
        view.setUrl(QUrl(cookie_server))
    qtbot.waitUntil(
        lambda: any("INJECTED=token-1" in header for header in _CookieHandler.received_cookies),
        timeout=15000,
    )

    # 删除单个 cookie。
    assert call(view.page().deleteCookie, QUrl(cookie_server), "INJECTED", path="/") is True
    assert all(c["name"] != "INJECTED" for c in cookies())

    # 清空全部 cookie。
    assert call(view.page().clearCookies) is True
    assert cookies() == []

    with pytest.raises(ValueError):
        view.page().setCookie(QUrl(cookie_server), {"nope": "1"})
    _shutdown(view, qtbot)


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
        # first 不交给 qtbot：本用例会手动销毁它，交给 qtbot 会在 teardown
        # 阶段对已删除的 C++ 对象调 close()。
        first = WebView(storage_dir=tmp_path / "profile")
        first.resize(600, 300)
        first.show()
        with qtbot.waitSignal(first.loadFinished, timeout=30000):
            first.setUrl(url)
        written = []
        first.page().runJavaScript(
            "(() => { localStorage.setItem('k', 'kept'); return localStorage.getItem('k'); })()",
            written.append,
        )
        qtbot.waitUntil(lambda: bool(written) and written[0] is not None, timeout=15000)
        assert written[0] == "kept"
        # 等第一个视图的渲染进程真正退出再建第二个：storage 目录被前一个
        # 进程占着时，新进程读不到已写入的 localStorage（实测竞态）。
        from PyQt5.QtCore import QProcess
        process = first._view._process
        finished = []
        process.finished.connect(lambda code, status: finished.append(code))
        first.deleteLater()
        qtbot.waitUntil(lambda: bool(finished) or process.state() == QProcess.NotRunning, timeout=15000)

        second = WebView(storage_dir=tmp_path / "profile")
        qtbot.addWidget(second)
        second.resize(600, 300)
        second.show()
        with qtbot.waitSignal(second.loadFinished, timeout=30000):
            second.setUrl(url)
        read = []
        second.page().runJavaScript("localStorage.getItem('k')", read.append)
        qtbot.waitUntil(lambda: bool(read) and read[0] is not None, timeout=15000)
        assert read[0] == "kept"
        _shutdown(second, qtbot)
    finally:
        server.shutdown()
        thread.join()
