"""探针：能否让 ServoView 加载本地 http 服务提供的播放器页。
关键问题：插件没有能力起 HTTP 服务吗？其实可以（Python 标准库），
但要确认 WebView 的 remote 视图能加载 127.0.0.1，且相对资源 + WebChannel 都通。
"""
import sys, tempfile, threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from PyQt5.QtCore import QTimer, QUrl
from PyQt5.QtWidgets import QApplication

ROOT = Path(tempfile.mkdtemp(prefix="srv-"))
(ROOT / "index.html").write_text("""<!doctype html><html><body>
<script src="qrc:///qtwebchannel/qwebchannel.js"></script>
<script src="app.js"></script>
</body></html>""", encoding="utf-8")
(ROOT / "app.js").write_text("""
window.__result = 'pending';
new QWebChannel(qt.webChannelTransport, function(ch) {
  window.__bridge = ch.objects.probe;
  window.__result = 'channel-ok:' + (typeof ch.objects.probe);
});
""", encoding="utf-8")

class H(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(ROOT), **kw)
    def log_message(self, *a): pass

srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()

def main():
    app = QApplication(sys.argv)
    from app.widgets.plugin_webview import WebView
    from PyQt5.QtWebChannel import QWebChannel
    from PyQt5.QtCore import QObject, pyqtSlot

    class Probe(QObject):
        @pyqtSlot(result=str)
        def ping(self):
            return "pong"

    store = Path(tempfile.mkdtemp(prefix="store-"))
    view = WebView(storage_dir=store)
    view.resize(500, 400); view.show()
    probe = Probe()
    ch = QWebChannel(view)
    ch.registerObject("probe", probe)
    view.page().setWebChannel(ch)

    def on_loaded(ok):
        print("loaded:", ok)
        if not ok:
            app.exit(1); return
        QTimer.singleShot(600, lambda: view.page().runJavaScript(
            "JSON.stringify({r: window.__result, ls: (()=>{try{localStorage.setItem('a','b');return localStorage.getItem('a')}catch(e){return 'throw:'+e.name}})(), href: location.href})",
            on_result))

    def on_result(v):
        print("结果:", v)
        srv.shutdown(); app.exit(0)

    view.loadFinished.connect(on_loaded)
    view.setUrl(QUrl(f"http://127.0.0.1:{port}/index.html"))
    QTimer.singleShot(20000, lambda: (print("超时"), srv.shutdown(), app.exit(1)))
    sys.exit(app.exec_())

main()
