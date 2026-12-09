"""探针：setHtml + WebChannel 握手全链路，逐步定位断点。"""
import sys, json, tempfile
from pathlib import Path
from PyQt5.QtCore import QTimer, QUrl, QObject, pyqtSlot, pyqtSignal
from PyQt5.QtWidgets import QApplication

def main():
    app = QApplication(sys.argv)
    from app.widgets.plugin_webview import WebView
    from PyQt5.QtWebChannel import QWebChannel

    class Dummy(QObject):
        @pyqtSlot(result=str)
        def ping(self):
            return "pong"

    d = Path(tempfile.mkdtemp(prefix="ch-"))
    (d / "qwebchannel.js").write_text("", encoding="utf-8")

    html = """<!doctype html><html><head>
<script src="qrc:///qtwebchannel/qwebchannel.js"></script>
</head><body><div id=o>init</div>
<script>
window.__log = [];
try {
  window.__log.push('qt=' + (typeof qt));
  window.__log.push('transport=' + (typeof (window.qt && window.qt.webChannelTransport)));
  window.__log.push('QWebChannel=' + (typeof QWebChannel));
  new QWebChannel(qt.webChannelTransport, function(ch) {
    window.__log.push('callback, keys=' + Object.keys(ch.objects).join(','));
    window.__obj = ch.objects.probe;
    document.getElementById('o').textContent = 'connected';
  });
} catch (e) {
  window.__log.push('ERR ' + e.name + ': ' + e.message);
}
</script></body></html>"""

    view = WebView()
    view.resize(500, 400); view.show()
    dummy = Dummy()
    ch = QWebChannel(view)
    ch.registerObject("probe", dummy)
    view.page().setWebChannel(ch)

    def on_loaded(ok):
        print("loaded:", ok)
        QTimer.singleShot(1500, probe)

    def probe():
        view.page().runJavaScript(
            "JSON.stringify({log: window.__log, out: document.getElementById('o').textContent})",
            done)

    def done(v):
        print("结果:", v)
        app.exit(0)

    view.loadFinished.connect(on_loaded)
    view.setHtml(html, QUrl.fromLocalFile(str(d) + "/"))
    QTimer.singleShot(20000, lambda: (print("超时"), app.exit(1)))
    sys.exit(app.exec_())

main()
