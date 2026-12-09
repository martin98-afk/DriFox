# -*- coding: utf-8 -*-
"""端到端验证 ServoView.getCookies：本地 HTTP 服务下发 cookie，读回校验。

运行：DRIFOX_SERVO_HOST=<debug 二进制> QT_QPA_PLATFORM=offscreen python3 tmp/test_get_cookies.py
"""
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from PyQt5.QtCore import QTimer, QUrl
from PyQt5.QtWidgets import QApplication


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        body = b"<html><body>cookie test</body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        # 一个普通 cookie + 一个 HttpOnly cookie（登录态通常就是 HttpOnly）
        self.send_header("Set-Cookie", "plain=visible; Path=/")
        self.send_header("Set-Cookie", "MUSIC_U=secret-token; Path=/; HttpOnly")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def main():
    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    app = QApplication(sys.argv)
    from app.widgets.servo_view import ServoView

    view = ServoView(remote=True)
    view.resize(600, 400)
    view.show()
    result = {"cookies": None, "error": None}

    def finish(code):
        server.shutdown()
        app.exit(code)

    def on_cookies(cookies):
        result["cookies"] = cookies
        print("getCookies 回调:", cookies)
        names = {c["name"]: c["value"] for c in (cookies or [])}
        ok = names.get("plain") == "visible" and names.get("MUSIC_U") == "secret-token"
        print("HttpOnly cookie 读到了:", "MUSIC_U" in names)
        print("PASS" if ok else "FAIL")
        finish(0 if ok else 1)

    def on_loaded(ok):
        print("loadFinished:", ok)
        if not ok:
            result["error"] = "页面加载失败"
            finish(1)
            return
        # 等 cookie 落进 jar 再读
        QTimer.singleShot(300, lambda: view.getCookies(QUrl(f"http://127.0.0.1:{port}/"), on_cookies))

    view.loadFinished.connect(on_loaded)
    view.renderFailed.connect(lambda e: (print("renderFailed:", e), finish(1)))
    view.setUrl(QUrl(f"http://127.0.0.1:{port}/"))
    QTimer.singleShot(15000, lambda: (print("超时"), finish(1)))
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
