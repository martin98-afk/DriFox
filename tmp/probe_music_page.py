"""探针：用 sdk WebView + setHtml 加载 music-studio 播放器页，验证桥与页面就绪。"""
import sys, json
from pathlib import Path
from PyQt5.QtCore import QTimer, QUrl
from PyQt5.QtWidgets import QApplication

WEB = Path("/Users/dingma/.drifox/workspaces/DriFoxPlugins/plugins/music-studio/web")

def main():
    app = QApplication(sys.argv)
    from app.widgets.plugin_webview import WebView
    from PyQt5.QtWebChannel import QWebChannel
    from PyQt5.QtCore import QObject, pyqtSlot, pyqtSignal

    class Dummy(QObject):
        resultReady = pyqtSignal(str, str)
        audioEvent = pyqtSignal(str, str)
        statusTick = pyqtSignal(str)
        @pyqtSlot(str, str, result=str)
        def call(self, method, args):
            return json.dumps({"ok": True, "method": method})
        @pyqtSlot(result=str)
        def bootstrap(self):
            return json.dumps({"ok": True, "data": {
                "providers": [{"id": "netease", "name": "网易云音乐"}],
                "default_provider": "netease",
                "playlists": [], "favorites": [],
                "config": {"precheck": False, "search_limit": 30, "volume": 70},
                "state": {},
            }})

        @pyqtSlot(str, result=str)
        def callSync(self, method, args=""):
            if method == "bootstrap":
                return json.dumps({"ok": True, "data": {
                    "providers": [{"id": "netease", "name": "网易云音乐"}],
                    "default_provider": "netease",
                    "playlists": [], "favorites": [],
                    "config": {"precheck": False, "search_limit": 30, "volume": 70},
                    "state": {},
                }})
            return json.dumps({"ok": True, "data": {}})

    view = WebView()
    view.resize(900, 700); view.show()
    dummy = Dummy()
    ch = QWebChannel(view)
    ch.registerObject("music", dummy)
    view.page().setWebChannel(ch)

    def on_loaded(ok):
        print("loaded:", ok)
        if not ok:
            app.exit(1); return
        QTimer.singleShot(1200, probe)

    def probe():
        view.page().runJavaScript(
            "JSON.stringify({"
            "err: (document.getElementById('viewMarket')||{}).textContent?.trim().slice(0,120) || '',"
            "marketLen: (document.getElementById('viewMarket')||{}).innerHTML?.length || 0,"
            "body: document.body.children.length"
            "})",
            done)

    def done(v):
        print("页面状态:", v)
        app.exit(0)

    view.loadFinished.connect(on_loaded)
    view.setHtml((WEB / "index.html").read_text(encoding="utf-8"),
                 QUrl.fromLocalFile(str(WEB) + "/"))
    QTimer.singleShot(25000, lambda: (print("超时"), app.exit(1)))
    sys.exit(app.exec_())

main()
