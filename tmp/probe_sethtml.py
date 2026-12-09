import sys, tempfile, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from PyQt5.QtCore import QTimer, QUrl
from PyQt5.QtWidgets import QApplication

def main():
    app = QApplication(sys.argv)
    from app.widgets.plugin_webview import WebView

    d = Path(tempfile.mkdtemp(prefix="sethtml-"))
    (d / "app.js").write_text("window.__jsLoaded = 'yes';", encoding="utf-8")

    store = Path(tempfile.mkdtemp(prefix="sethtml-store-"))
    view = WebView(storage_dir=store)
    view.resize(500, 400); view.show()

    html = """<!doctype html><html><body>
<script src="app.js"></script>
</body></html>"""

    def on_loaded(ok):
        print("loaded:", ok)
        if not ok:
            app.exit(1); return
        QTimer.singleShot(400, lambda: view.page().runJavaScript(
            "JSON.stringify({js: window.__jsLoaded || null, ls: (()=>{try{return typeof localStorage}catch(e){return 'throw:'+e.name}})(), href: location.href})",
            on_result))

    def on_result(v):
        print("结果:", v)
        app.exit(0)

    view.loadFinished.connect(on_loaded)
    view.setHtml(html, QUrl.fromLocalFile(str(d) + "/"))
    QTimer.singleShot(20000, lambda: (print("超时"), app.exit(1)))
    sys.exit(app.exec_())

main()
