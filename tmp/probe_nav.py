"""探针：setHtml 页面点击 http 链接时，file 视图会不会发出 urlChanged / 导航成功。"""
import sys, tempfile
from pathlib import Path
from PyQt5.QtCore import QTimer, QUrl
from PyQt5.QtWidgets import QApplication

d = Path(tempfile.mkdtemp(prefix="nav-"))
ROOT = Path("/tmp/servo_probe")
(ROOT / "nav.html").write_text("""<!doctype html><html><body>
<a id="lnk" href="https://example.com/">go</a>
</body></html>""", encoding="utf-8")

def main():
    app = QApplication(sys.argv)
    from app.widgets.servo_view import ServoView
    view = ServoView()
    view.resize(400, 300); view.show()
    events = []
    view.urlChanged.connect(lambda u: events.append(("url", u.toString())))
    view.loadFinished.connect(lambda ok: events.append(("loaded", ok)))

    def on_loaded(ok):
        print("首次 loaded:", ok)
        # 直接触发导航，模拟点击链接
        QTimer.singleShot(200, lambda: view.runJavaScript(
            "document.getElementById('lnk').click()", lambda v: print("click ->", v)))
        QTimer.singleShot(2500, report)

    def report():
        print("事件序列:", events)
        app.exit(0)

    view.loadFinished.connect(on_loaded)
    view.setUrl(QUrl.fromLocalFile(str(ROOT / "nav.html")))
    QTimer.singleShot(15000, lambda: app.exit(1))
    sys.exit(app.exec_())

main()
