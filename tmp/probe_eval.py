import sys, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from PyQt5.QtCore import QTimer, QUrl
from PyQt5.QtWidgets import QApplication

class H(BaseHTTPRequestHandler):
    def do_GET(self):
        b = b"<!doctype html><html><body>http page</body></html>"
        self.send_response(200); self.send_header("Content-Type","text/html")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def log_message(self,*a): pass

srv = HTTPServer(("127.0.0.1",0),H); port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()

def main():
    app = QApplication(sys.argv)
    from app.widgets.servo_view import ServoView
    view = ServoView(remote=True)
    view.resize(400,300); view.show()
    cases = [
        "typeof localStorage",
        "localStorage.setItem('k','v'); 'wrote'",
        "localStorage.getItem('k')",
    ]
    idx = {"i":0}
    def run_next():
        if idx["i"] >= len(cases):
            srv.shutdown(); app.exit(0); return
        src = cases[idx["i"]]; idx["i"] += 1
        def cb(v):
            print(f"{src!r:45} -> {v!r}")
            QTimer.singleShot(200, run_next)
        view.runJavaScript(src, cb)
    def on_loaded(ok):
        print("loaded:", ok)
        QTimer.singleShot(400, run_next)
    view.loadFinished.connect(on_loaded)
    view.setUrl(QUrl(f"http://127.0.0.1:{port}/"))
    QTimer.singleShot(20000, lambda: app.exit(1))
    sys.exit(app.exec_())

main()
