"""同一远程宿主中，未选中的标签页应保留脚本状态并暂停动画。"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import threading
import time

import psutil
from PyQt5.QtCore import QObject, QUrl
from PyQt5.QtWidgets import QStackedWidget
import pytest

from plugins.qt_frontend.widgets.plugin_webview import WebView
from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tools.perf.benchmark_core import footprint_mb

pytestmark = [
    pytest.mark.perf,
    pytest.mark.skipif(not os.getenv("DRIFOX_SERVO_HOST"), reason="显式指定支持页面可见性的 Servo 宿主"),
]


class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html;charset=utf-8")
        self.end_headers()
        self.wfile.write(b"""<!doctype html><body style="margin:0;background:#204060">
            <canvas width="640" height="360"></canvas><script>
            window.ticks = 0;
            window.changes = [];
            document.addEventListener("visibilitychange", () => changes.push(document.hidden));
            const gl = document.querySelector("canvas").getContext("webgl");
            function frame() {
                ticks++;
                if (gl) {
                    gl.clearColor((ticks % 64) / 64, 0, 0, 1);
                    gl.clear(gl.COLOR_BUFFER_BIT);
                }
                requestAnimationFrame(frame);
            }
            requestAnimationFrame(frame);
            </script>""")

    def log_message(self, *args):
        pass


def test_background_tabs(qtbot):
    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    stack = QStackedWidget()
    qtbot.addWidget(stack)
    stack.resize(800, 480)
    owner = QObject()
    tabs = []

    def js(tab, script):
        replies = []
        tab.page().runJavaScript(script, replies.append)
        qtbot.waitUntil(lambda: bool(replies), timeout=5000)
        return replies[0]

    try:
        for i in range(4):
            tab = WebView(stack, owner_factory=lambda remote: owner if remote else None)
            tabs.append(tab)
            stack.addWidget(tab)
            if i == 0:
                stack.show()
            with qtbot.waitSignal(tab.loadFinished, timeout=20000) as loaded:
                tab.setUrl(QUrl(f"http://127.0.0.1:{server.server_port}/{i}"))
            assert loaded.args == [True]
            assert js(tab, f"window.marker = {i + 10}") == i + 10
        views = [tab._view for tab in tabs]
        assert len({v._process for v in views}) == 1
        host = psutil.Process(int(views[0]._process.processId()))
        assert os.path.samefile(host.exe(), servo_host_path())
        qtbot.wait(600)

        def sample():
            before = [js(t, "window.ticks") for t in tabs]
            start = time.monotonic()
            cpu = sum(host.cpu_times()[:2])
            qtbot.wait(1600)
            cpu = 100 * (sum(host.cpu_times()[:2]) - cpu) / (time.monotonic() - start)
            deltas = [js(t, "window.ticks") - b for t, b in zip(tabs, before)]
            hidden = [js(t, "document.hidden") for t in tabs]
            metrics = {
                "cpu": round(cpu, 1),
                "mib": round(footprint_mb(host.pid), 1),
                "hz": stack.screen().refreshRate(),
                "ticks": deltas,
                "paused": [v._frames_paused for v in views],
                "hidden": hidden,
            }
            print("REMOTE_TABS", json.dumps(metrics), flush=True)
            return deltas, hidden

        initial, first_hidden = sample()
        stack.setCurrentIndex(2)
        qtbot.wait(500)
        switched, next_hidden = sample()
        assert js(tabs[2], "window.marker") == 12
        image = stack.grab().toImage()
        assert image.pixelColor(image.width() - 10, image.height() - 10).name() == "#204060"
        assert first_hidden == [False, True, True, True]
        assert next_hidden == [True, True, False, True]
        assert js(tabs[0], "window.changes") == [True]
        assert js(tabs[2], "window.changes.at(-1)") is False
        assert initial[0] > 0 and initial[1:] == [0, 0, 0]
        assert switched[2] > 0 and switched[:2] + switched[3:] == [0, 0, 0]
        stack.hide()
        qtbot.waitUntil(lambda: js(tabs[2], "document.hidden") is True)
        stopped = js(tabs[2], "window.ticks")
        qtbot.wait(150)
        assert js(tabs[2], "window.ticks") == stopped
        stack.show()
        qtbot.waitUntil(lambda: js(tabs[2], "window.ticks") > stopped)
        assert js(tabs[2], "window.marker") == 12
    finally:
        for tab in tabs:
            tab._view.shutdownRenderer()
        owner.deleteLater()
        stack.close()
        server.shutdown()
        server.server_close()
        thread.join()
