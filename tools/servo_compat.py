"""从项目根目录运行 .venv/bin/python tools/servo_compat.py，可选 --playwright-python 指定包含 Playwright 的解释器。"""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import threading


def references(url):
    from playwright.sync_api import Error, sync_playwright

    data = {}
    with sync_playwright() as pw:
        for kind in ("chromium", "firefox", "webkit"):
            engine = getattr(pw, kind)
            options = {"channel": "chrome"} if kind == "chromium" else {}
            try:
                with engine.launch(**options) as browser:
                    tab = browser.new_page()
                    tab.goto(url)
                    tab.wait_for_function("!!window.probeResults", timeout=15000)
                    data[kind + " " + browser.version] = tab.evaluate("window.probeResults")
            except Error as exc:
                print(kind, str(exc).splitlines()[0], file=sys.stderr)
    return data


def servo(url):
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from PyQt5.QtCore import QUrl
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QApplication

    from plugins.qt_frontend.widgets.servo_view import ServoView

    app = QApplication([])
    view = ServoView(remote=True)
    view.resize(800, 600)
    view.show()
    loaded = []
    view.loadFinished.connect(loaded.append)
    try:
        view.setUrl(QUrl(url))
        out = []
        for tick in range(300):
            QTest.qWait(50)
            if loaded and tick % 4 == 0:
                view.runJavaScript("JSON.stringify(window.probeResults)", out.append)
            if out and out[-1]:
                return json.loads(out[-1])
        raise RuntimeError(view._error or "Servo 未在 15 秒内返回结果")
    finally:
        view.shutdownRenderer()
        app.processEvents()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--playwright-python")
    args = parser.parse_args()
    script = Path(__file__).with_suffix(".js").read_bytes()

    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html;charset=utf-8")
            self.end_headers()
            self.wfile.write(b"<!doctype html><body><script>" + script + b"</script>")

    with ThreadingHTTPServer(("127.0.0.1", 0), Page) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/"
            data = {"Servo": servo(url)}
            if args.playwright_python:
                cmd = [args.playwright_python, "-c", "from servo_compat import references; import sys,json; print(json.dumps(references(sys.argv[1])))", url]
                data.update(json.loads(subprocess.check_output(cmd, cwd=Path(__file__).parent)))
            print(json.dumps(data, indent=2, ensure_ascii=False))
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    main()
