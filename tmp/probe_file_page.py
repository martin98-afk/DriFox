# -*- coding: utf-8 -*-
"""探针：file:// 本地页面能否加载远程图片与本地图片，以及能否跨域 fetch。

运行：DRIFOX_SERVO_HOST=... .venv/bin/python tmp/probe_file_page.py
"""
import sys

from PyQt5.QtCore import QTimer, QUrl
from PyQt5.QtWidgets import QApplication

URL = "file:///tmp/servo_probe/index.html"


def main():
    app = QApplication(sys.argv)
    from app.widgets.servo_view import ServoView

    view = ServoView()
    view.resize(600, 400)
    view.show()
    done = {"v": False}

    def finish(code):
        if done["v"]:
            return
        done["v"] = True
        app.exit(code)

    def on_result(value):
        print("结果:", value)
        finish(0)

    def on_loaded(ok):
        print("loadFinished:", ok)
        if not ok:
            finish(1)
            return
        QTimer.singleShot(
            800,
            lambda: view.runJavaScript(
                "document.title",
                on_result,
            ),
        )

    view.loadFinished.connect(on_loaded)
    view.renderFailed.connect(lambda e: (print("renderFailed:", e), finish(1)))
    view.setUrl(QUrl(URL))
    QTimer.singleShot(20000, lambda: (print("超时"), finish(1)))
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
