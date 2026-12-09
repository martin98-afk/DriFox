"""探针：workbuddy 的 HTML 预览（setUrl(file://) 与 setHtml）在 Servo 下是否可用。"""
import sys, tempfile
from pathlib import Path
from PyQt5.QtCore import QTimer, QUrl
from PyQt5.QtWidgets import QApplication

def main():
    app = QApplication(sys.argv)
    from app.widgets.plugin_webview import WebView

    d = Path(tempfile.mkdtemp(prefix="wb-"))
    page = d / "demo.html"
    page.write_text("<!doctype html><html><body><h1 id=h>hello workbuddy</h1></body></html>", encoding="utf-8")

    view = WebView()
    view.resize(700, 500); view.show()

    def on_loaded(ok):
        print("file:// 加载:", ok)
        if not ok:
            app.exit(1); return
        QTimer.singleShot(300, lambda: view.page().runJavaScript(
            "document.getElementById('h')?.textContent || ''", on_read))

    def on_read(v):
        print("读到标题:", repr(v))
        # 再测 setHtml 路径
        view.loadFinished.disconnect(on_loaded)
        view.loadFinished.connect(on_html_loaded)
        view.setHtml("<html><body><p id=p>inline</p></body></html>")

    def on_html_loaded(ok):
        print("setHtml 加载:", ok)
        QTimer.singleShot(300, lambda: view.page().runJavaScript(
            "document.getElementById('p')?.textContent || ''", on_html_read))

    def on_html_read(v):
        print("读到段落:", repr(v))
        ok = v == "inline"
        print("PASS" if ok else "FAIL")
        app.exit(0 if ok else 1)

    view.loadFinished.connect(on_loaded)
    view.setUrl(QUrl.fromLocalFile(str(page)))
    QTimer.singleShot(25000, lambda: (print("超时"), app.exit(1)))
    sys.exit(app.exec_())

main()
