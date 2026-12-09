# -*- coding: utf-8 -*-
"""验证 storage_dir 持久化：http origin 写 localStorage，销毁视图，重建后读回。"""
import shutil, sys, tempfile, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from PyQt5.QtCore import QTimer, QUrl
from PyQt5.QtWidgets import QApplication

class H(BaseHTTPRequestHandler):
    def do_GET(self):
        b = b"<!doctype html><html><body>store test</body></html>"
        self.send_response(200); self.send_header("Content-Type","text/html")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def log_message(self,*a): pass

srv = HTTPServer(("127.0.0.1",0),H); port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = QUrl(f"http://127.0.0.1:{port}/")

def main():
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)  # 阶段间会销毁唯一窗口
    from app.widgets.servo_view import ServoView
    store = Path(tempfile.mkdtemp(prefix="servo-profile-"))
    print("storage_dir:", store)

    def make():
        v = ServoView(remote=True, storage_dir=store)
        v.resize(400,300); v.show(); return v

    def phase1():
        view = make()
        def on_written(v):
            print("写入结果:", v)
            view.shutdownRenderer(); view.deleteLater()
            QTimer.singleShot(1500, phase2)
        def on_loaded(ok):
            if not ok: print("FAIL 加载"); app.exit(1); return
            view.runJavaScript("localStorage.setItem('k','persisted-value'); localStorage.getItem('k')", on_written)
        view.loadFinished.connect(on_loaded)
        view.setUrl(URL)

    def phase2():
        view = make()
        def on_read(v):
            print("重建后读取:", v)
            ok = v == "persisted-value"
            print("PASS" if ok else "FAIL")
            view.shutdownRenderer(); srv.shutdown()
            shutil.rmtree(store, ignore_errors=True)
            app.exit(0 if ok else 1)
        def on_loaded(ok):
            if not ok: print("FAIL 重建"); app.exit(1); return
            QTimer.singleShot(400, lambda: view.runJavaScript("localStorage.getItem('k')", on_read))
        view.loadFinished.connect(on_loaded)
        view.setUrl(URL)

    phase1()
    QTimer.singleShot(30000, lambda: (print("超时"), app.exit(1)))
    sys.exit(app.exec_())

main()
