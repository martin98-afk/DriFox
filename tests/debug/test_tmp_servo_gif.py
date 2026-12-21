"""临时验证：区分 GIF 解码失败与 file:// 加载限制。"""
import base64
import os
import time

from PyQt5.QtCore import QUrl

from app.widgets.servo_view import ServoView, servo_host_path


def load_and_probe(qtbot, html, name):
    view = ServoView()
    view.resize(200, 200)
    view.show()
    failures = []
    console = []
    view.renderFailed.connect(failures.append)
    view.consoleMessage.connect(console.append)
    with qtbot.waitSignal(view.loadFinished, timeout=30000) as sig:
        view.setHtml(html)
    ok = sig.args == [True]

    def evaluate(script):
        result = []
        view.runJavaScript(script, result.append)
        qtbot.waitUntil(lambda: bool(result or failures), timeout=10000)
        return result[0]

    info = evaluate("[document.getElementById('g').naturalWidth, document.getElementById('g').naturalHeight, document.getElementById('g').complete, document.getElementById('g').src.slice(0,40)]")

    def signature():
        img = view.grab().toImage()
        return tuple(
            (img.pixelColor(x, y).red() // 32, img.pixelColor(x, y).green() // 32, img.pixelColor(x, y).blue() // 32)
            for y in range(20, 180, 10) for x in range(20, 180, 10)
        )

    seen = []
    deadline = time.time() + 1.5
    while time.time() < deadline:
        s = signature()
        if not seen or seen[-1] != s:
            seen.append(s)
        time.sleep(0.05)
    print(f"PROBE {name}: load_ok={ok} info={info} distinct={len(seen)} console={console[:3]} failures={failures[:2]}")
    view.close()


def test_probe(qtbot, qapp):
    gif = open("tmp/servo_gif_test.gif", "rb").read()
    png = open("images/drifoxlogo.png", "rb").read()
    gif_path = os.path.abspath("tmp/servo_gif_test.gif")
    png_path = os.path.abspath("images/drifoxlogo.png")

    def page(src):
        return (
            '<!doctype html><html><body style="margin:0;background:#141620;">'
            f'<img id="g" src="{src}" width="120" height="120" style="display:block;">'
            "</body></html>"
        )

    load_and_probe(qtbot, page("file://" + png_path), "file_png")
    load_and_probe(qtbot, page("file://" + gif_path), "file_gif")
    load_and_probe(qtbot, page("data:image/png;base64," + base64.b64encode(png).decode()), "data_png")
    load_and_probe(qtbot, page("data:image/gif;base64," + base64.b64encode(gif).decode()), "data_gif")
