"""临时验证：区分 GIF 解码失败与 file:// 加载限制。"""

import base64
import time
from pathlib import Path

import pytest

from plugins.qt_frontend.widgets.servo_view import ServoView, servo_host_path


def load_and_probe(qtbot, html, name):
    view = ServoView()
    qtbot.addWidget(view)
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
        assert not failures, failures
        return result[0]

    info = evaluate(
        "[document.getElementById('g').naturalWidth, document.getElementById('g').naturalHeight, document.getElementById('g').complete, document.getElementById('g').src.slice(0,40)]"
    )

    def signature():
        img = view.grab().toImage()
        return tuple(
            (img.pixelColor(x, y).red() // 32, img.pixelColor(x, y).green() // 32, img.pixelColor(x, y).blue() // 32)
            for y in range(20, 180, 10)
            for x in range(20, 180, 10)
        )

    seen = []
    deadline = time.time() + 1.5
    while time.time() < deadline:
        s = signature()
        if not seen or seen[-1] != s:
            seen.append(s)
        qtbot.wait(50)
    print(f"PROBE {name}: load_ok={ok} info={info} distinct={len(seen)} console={console[:3]} failures={failures[:2]}")
    view.close()
    assert ok and not failures, failures
    assert info[0] > 0 and info[1] > 0 and info[2] is True, info
    if name.endswith("_gif"):
        assert len(seen) > 2, name


def test_probe(qtbot, tmp_path):
    if servo_host_path() is None:
        pytest.skip("需要构建 drifox-servo-host")
    image = pytest.importorskip("PIL.Image")
    gif_path = tmp_path / "servo_gif_test.gif"
    frames = [image.new("RGB", (8, 8), color) for color in ("#d14522", "#1166dd")]
    frames[0].save(gif_path, save_all=True, append_images=frames[1:], duration=120, loop=0)
    png_path = Path(__file__).resolve().parents[2] / "images/drifoxlogo.png"
    gif = gif_path.read_bytes()
    png = png_path.read_bytes()

    def page(src):
        return (
            '<!doctype html><html><body style="margin:0;background:#141620;">'
            f'<img id="g" src="{src}" width="120" height="120" style="display:block;">'
            "</body></html>"
        )

    load_and_probe(qtbot, page(png_path.as_uri()), "file_png")
    load_and_probe(qtbot, page(gif_path.as_uri()), "file_gif")
    load_and_probe(qtbot, page("data:image/png;base64," + base64.b64encode(png).decode()), "data_png")
    load_and_probe(qtbot, page("data:image/gif;base64," + base64.b64encode(gif).decode()), "data_gif")
