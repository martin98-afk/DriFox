"""独立桌面探针：滚动或点击送入 Qt 到对应 Servo 像素完成 QWidget 绘制的延迟。

从仓库根运行 python -m tools.bench_servo_desktop。仅向探针自身的 Qt 控件送事件。
"""

import argparse
import json
import math
import os
import statistics
import tempfile
import time

import psutil
from PyQt5.QtCore import QCoreApplication, QEvent, QObject, QPoint, Qt, QTimer
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QScrollArea, QVBoxLayout, QWidget


def until(predicate, timeout=15):
    deadline = time.perf_counter() + timeout
    while not predicate():
        if time.perf_counter() >= deadline:
            raise TimeoutError("未观察到预期画面")
        QTest.qWait(1)


class PaintObserver(QObject):
    def __init__(self, area, view):
        super().__init__(view)
        self.view = view
        self.area = area
        self.viewport = area.viewport()
        self.point = QPoint(100, 70)
        self.expected = None
        self.finished = None
        self.paints = 0
        view.installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Paint:
            self.paints += 1

        return False

    def visible_color(self):
        local = self.view.mapFrom(self.viewport, self.point)
        scale = self.view.devicePixelRatioF()
        x = round(local.x() * scale)
        y = round((local.y() - self.view._image_y) * scale)
        image = self.view._image
        if self.view._frame_pending or not image.valid(x, y):
            return None
        return image.pixelColor(x, y).name()

    def measure(self, color, action):
        self.expected, self.finished = color, None
        started = time.perf_counter()
        action()
        try:
            until(lambda: self.visible_color() == color)
            self.finished = time.perf_counter()
        except TimeoutError as error:
            local = self.view.mapFrom(self.viewport, self.point)
            scale = self.view.devicePixelRatioF()
            image = self.view._image
            x, y = round(local.x()*scale), round((local.y()-self.view._image_y)*scale)
            pixel = image.pixelColor(x,y).name() if image.valid(x,y) else "outside"
            raise RuntimeError(f"预期 {color}，宿主 {pixel}，Qt 已绘画面 {self.visible_color()}，卡内位置 {local.y()}，画面起点 {self.view._image_y}，绘制次数 {self.paints}") from error
        return 1000 * (self.finished - started)


def measure(area, card, stream_card, runs):
    view = card.viewer
    until(lambda: view._is_js_ready)
    view.finish_streaming()
    stream_view = stream_card.viewer
    until(lambda: stream_view._is_js_ready)
    colors = ["#a12839", "#16704a", "#335db5"]
    row_html = "".join(f'<div style="height:16000px;background:{c}"></div>' for c in colors)
    row_html += ('<details style="height:240px"><summary style="height:120px;background:#851a65">工具详情</summary>'
                 '<p>展开后可见</p></details><div style="height:600px"></div>'
                 '<style>details[open] summary{background:#117799!important}</style>')
    view._run_js_sync("document.querySelector('#content-placeholder').insertAdjacentHTML('afterbegin',"
                      + json.dumps(row_html) + ");reportHeight()")
    until(lambda: view.height() > 48000 and area.verticalScrollBar().maximum() > 48000)
    observer = PaintObserver(area, view)
    scroll = area.verticalScrollBar()
    processes = [psutil.Process(), psutil.Process(int(view._process.processId()))]

    def cpu():
        return sum(sum(p.cpu_times()[:2]) for p in processes)

    def report(samples, started, initial_cpu, initial_paints):
        elapsed = time.perf_counter() - started
        ordered = sorted(samples)
        return {"samples": len(samples), "p50_ms": round(statistics.median(samples), 2),
                "p95_ms": round(ordered[math.ceil(.95 * len(samples)) - 1], 2),
                "over_33ms": sum(v > 33.33 for v in samples), "qt_paints": observer.paints - initial_paints,
                "cpu_pct_one_core": round(100 * (cpu() - initial_cpu) / elapsed, 1)}

    results = {}
    stream = QTimer(area)
    stream.timeout.connect(lambda: stream_view.append_chunk(" 流式文本。"))
    for name in ("scroll", "scroll_while_streaming"):
        if name == "scroll_while_streaming":
            stream.start(25)
        samples = []
        started, initial_cpu, paints = time.perf_counter(), cpu(), observer.paints
        for step in range(runs):
            i = (step + 1) % 3
            samples.append(observer.measure(colors[i], lambda: scroll.setValue((2000, 19000, 39000)[i])))
            QTest.qWait(25)
        stream.stop()
        results[name] = report(samples, started, initial_cpu, paints)

    js = view._run_js_sync
    y = js("""(() => {const s=document.querySelector('summary'); const r=s.getBoundingClientRect();
        return r.top - (parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--dfx-page-top'))||0)})()""")
    offset = view.mapTo(area.widget(), QPoint(0, round(y))).y()
    observer.measure("#851a65", lambda: scroll.setValue(offset))
    samples = []
    started, initial_cpu, paints = time.perf_counter(), cpu(), observer.paints
    for step in range(runs):
        point = view.mapFrom(area.viewport(), observer.point)
        samples.append(observer.measure("#117799" if step % 2 == 0 else "#851a65",
                                        lambda: QTest.mouseClick(view, Qt.LeftButton, pos=point)))
        QTest.qWait(25)
    results["toggle_details"] = report(samples, started, initial_cpu, paints)
    return {"platform": QApplication.platformName(), "dpr": view.devicePixelRatioF(), "scenarios": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=30)
    args = parser.parse_args()
    if args.runs < 2:
        parser.error("--runs 至少为 2")
    with tempfile.TemporaryDirectory(prefix="drifox-desktop-bench-") as directory:
        os.environ["DRIFOX_DATA_DIR"] = directory
        app = QApplication([])
        if app.platformName() in ("offscreen", "minimal"):
            parser.error("桌面探针需要原生 Qt 平台")
        from app.widgets.message_card import MessageCard

        area = QScrollArea()
        area.setAttribute(Qt.WA_ShowWithoutActivating)
        area.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        area.setWindowTitle("DriFox Servo 桌面测量")
        area.resize(640, 460)
        area.setWidgetResizable(True)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setAlignment(Qt.AlignTop)
        area.setWidget(body)
        card = MessageCard(role="assistant", model_name="bench")
        layout.addWidget(card)
        stream_card = MessageCard(role="assistant", model_name="bench")
        layout.addWidget(stream_card)
        try:
            area.show()
            if not QTest.qWaitForWindowExposed(area, 5000):
                raise RuntimeError("探针窗口未呈现")
            QTest.qWait(350)
            card.ensure_rendered()
            stream_card.ensure_rendered()
            result = measure(area, card, stream_card, args.runs)
            print(json.dumps(result, ensure_ascii=False))
        finally:
            area.close()
            area.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


if __name__ == "__main__":
    main()
