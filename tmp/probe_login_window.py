"""探针：music-studio 登录窗在 Servo 下能否加载并读到 cookie。

用本地 http 服务模拟网易云登录页：首次访问下发 MUSIC_U，验证轮询能取到。
"""
import sys, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QApplication

class H(BaseHTTPRequestHandler):
    def do_GET(self):
        b = b"<!doctype html><html><body>fake login</body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Set-Cookie", "MUSIC_U=fake-token-123; Path=/; HttpOnly")
        self.send_header("Set-Cookie", "NMTID=abc; Path=/")
        self.end_headers()
        self.wfile.write(b)
    def log_message(self, *a): pass

srv = HTTPServer(("127.0.0.1", 0), H)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()

def main():
    app = QApplication(sys.argv)
    # 模拟宿主：把 PyQt5.QtWebEngineWidgets.QWebEngineView 换成 sdk WebView，
    # 与 app/plugins/loaders/webview_imports.py 的行为一致。
    import builtins
    from types import ModuleType
    import PyQt5
    from app.widgets.plugin_webview import WebView
    _widgets = ModuleType("PyQt5.QtWebEngineWidgets")
    _widgets.QWebEngineView = WebView
    _pkg = ModuleType("PyQt5")
    _pkg.QtWebEngineWidgets = _widgets
    _pkg.__getattr__ = lambda attr: getattr(PyQt5, attr)
    _real_import = builtins.__import__
    def _fake_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "PyQt5.QtWebEngineWidgets":
            return _widgets if fromlist else _pkg
        if name.startswith("PyQt5.QtWebEngine"):
            raise ImportError(f"未适配 Servo: {name}")
        return _real_import(name, globals, locals, fromlist, level)
    builtins.__import__ = _fake_import

    import importlib.util
    from pathlib import Path
    plugin = Path("/Users/dingma/.drifox/workspaces/DriFoxPlugins/plugins/music-studio")
    sys.path.insert(0, str(plugin))
    spec = importlib.util.spec_from_file_location(
        "music_studio_login", plugin / "ui" / "login_window.py")
    lw = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lw)
    # 指向本地假登录页
    lw.LOGIN_URL = f"http://127.0.0.1:{port}/login"
    lw._COOKIE_DOMAINS = {"127.0.0.1"}

    got = {"cookie": None}
    def on_done(cookie):
        got["cookie"] = cookie
        print("登录窗回调 cookie:", repr(cookie))
        ok = "MUSIC_U=fake-token-123" in (cookie or "")
        print("PASS" if ok else "FAIL")
        srv.shutdown()
        app.exit(0 if ok else 1)

    dlg = lw.open_login_window(None, on_done)
    QTimer.singleShot(25000, lambda: (print("超时"), srv.shutdown(), app.exit(1)))
    sys.exit(app.exec_())

main()
