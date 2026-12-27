"""从插件 WebView 的真实 Qt 滚轮入口到像素交付，按颜色识别当前滚动行。"""

import json
import os
from statistics import median
from time import perf_counter

from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt5.QtGui import QMouseEvent, QWheelEvent
import pytest

from plugins.qt_frontend.widgets.plugin_webview import WebView
from plugins.qt_frontend.widgets.servo_view import servo_host_path


pytestmark = [pytest.mark.perf, pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")]


@pytest.mark.parametrize("nested", [False, True])
def test_plugin_wheel_pixels(qtbot, qapp, nested):
    page = WebView()
    qtbot.addWidget(page)
    width = int(os.getenv("DRIFOX_WHEEL_WIDTH", "880"))
    page.resize(width, width * 2 // 3)
    page.show()
    view = page._view
    rows = "".join(
        f'<div style="background:rgb({i},65,170);height:16px;padding-left:60px">第 {i} 行</div>' for i in range(240)
    )
    style = "height:90vh;overflow:auto" if nested else ""
    target = "document.querySelector('main')" if nested else "document.scrollingElement"

    def js(code):
        results = []
        view.runJavaScript(code, results.append)
        qtbot.waitUntil(lambda: bool(results), timeout=3000)
        return results[0]

    def row():
        ratio = view.devicePixelRatioF()
        if view._image.isNull():
            return -1
        color = view._image.pixelColor(round(12 * ratio), round(5 * ratio))
        return color.red() if color.blue() == 170 else -1

    def send(dy):
        point = QPointF(120, 110)
        wheel = QWheelEvent(point, point, QPoint(0, dy), QPoint(), Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False)
        qapp.sendEvent(view, wheel)
        assert wheel.isAccepted()

    with qtbot.waitSignal(view.loadFinished, timeout=10000):
        page.setHtml(f'<!doctype html><meta charset=utf-8><body style="margin:0"><main style="{style}">{rows}</main>')
    qtbot.waitUntil(lambda: row() == 0, timeout=5000)

    def thumb_at_start():
        ratio = view.devicePixelRatioF()
        return view._image.pixelColor(round((width - 5) * ratio), round(10 * ratio)).name() == "#777f8b"

    qapp.sendEvent(view, QMouseEvent(QEvent.MouseMove, QPointF(120, 110), Qt.NoButton, Qt.NoButton, Qt.NoModifier))
    qtbot.waitUntil(thumb_at_start, timeout=3000)
    samples = []
    moved = []

    def observe():
        now = perf_counter()
        samples.append((now, row()))
        if not thumb_at_start():
            moved.append(now)

    view.framePresented.connect(observe)
    start = perf_counter()
    send(-16)
    qtbot.waitUntil(lambda: row() == 1, timeout=3000)
    first = next(t for t, i in samples if i == 1) - start
    arrivals = []
    samples.clear()
    for _ in range(60):
        arrivals.append(perf_counter())
        send(-16)
        qtbot.wait(8)
    stopped = perf_counter()
    qtbot.wait(250)
    y = js(f"{target}.scrollTop")
    qtbot.waitUntil(lambda: bool(moved), timeout=2000)
    qtbot.waitUntil(lambda: row() == 61, timeout=3000)
    assert js(f"{target}.scrollTop") == 61 * 16
    delays = [(next(t for t, i in samples if i >= index) - sent) * 1000 for index, sent in enumerate(arrivals, 2)]
    report = dict(
        nested=nested,
        width=width,
        dpr=view.devicePixelRatioF(),
        first_ms=first * 1000,
        median_ms=median(delays),
        p95_ms=sorted(delays)[56],
        maximum_ms=max(delays),
        tail_ms=delays[-1],
        frames=len(set(i for _, i in samples)),
        distance=y,
        thumb_start_ms=(moved[0] - start) * 1000,
        thumb_before_stop_ms=(stopped - moved[0]) * 1000,
    )
    print("WHEEL_RESULT", json.dumps(report), flush=True)
    assert moved[0] < stopped, "滚动中滑块没有离开起点"
    # 滑块不能只是在滚动期间隐藏，终点的中央应有原色像素。
    ratio = view.devicePixelRatioF()
    height = js(f"{target}.clientHeight")
    center = round((61 * 16 + height / 2) * height / (240 * 16) * ratio)
    assert view._image.pixelColor(round((width - 5) * ratio), center).name() == "#777f8b"
    send(16)
    qtbot.waitUntil(lambda: row() == 60, timeout=3000)
    js("document.addEventListener('wheel', e => e.preventDefault(), {passive:false})")
    send(-16)
    qtbot.wait(150)
    assert row() == 60 and js(f"{target}.scrollTop") == 960
