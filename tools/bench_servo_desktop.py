"""独立桌面探针：滚动或点击送入 Qt 到对应 Servo 像素完成 QWidget 绘制的延迟。

从仓库根运行 python -m tools.bench_servo_desktop。仅向探针自身的 Qt 控件送事件。
"""

import argparse
import json
import math
import os
import random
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
        self.viewport = area.viewport()
        self.point = QPoint(100, 70)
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
        started = time.perf_counter()
        action()
        try:
            until(lambda: self.visible_color() == color)
            finished = time.perf_counter()
        except TimeoutError as error:
            local = self.view.mapFrom(self.viewport, self.point)
            scale = self.view.devicePixelRatioF()
            image = self.view._image
            x, y = round(local.x() * scale), round((local.y() - self.view._image_y) * scale)
            pixel = image.pixelColor(x, y).name() if image.valid(x, y) else "outside"
            raise RuntimeError(
                f"预期 {color}，宿主 {pixel}，Qt 已绘画面 {self.visible_color()}，卡内位置 {local.y()}，画面起点 {self.view._image_y}，绘制次数 {self.paints}"
            ) from error
        return 1000 * (finished - started)


def measure(area, card, stream_card, runs):
    view = card.viewer
    until(lambda: view._is_js_ready)
    view.finish_streaming()
    stream_view = stream_card.viewer
    until(lambda: stream_view._is_js_ready)
    colors = ["#a12839", "#16704a", "#335db5"]
    row_html = "".join(f'<div style="height:16000px;background:{c}"></div>' for c in colors)
    row_html += (
        '<details style="height:240px"><summary style="height:120px;background:#851a65">工具详情</summary>'
        '<p>展开后可见</p></details><div style="height:600px"></div>'
        "<style>details[open] summary{background:#117799!important}</style>"
    )
    view._run_js_sync(
        "document.querySelector('#content-placeholder').insertAdjacentHTML('afterbegin',"
        + json.dumps(row_html)
        + ");reportHeight()"
    )
    until(lambda: view.height() > 48000 and area.verticalScrollBar().maximum() > 48000)
    observer = PaintObserver(area, view)
    scroll = area.verticalScrollBar()
    processes = [psutil.Process(), psutil.Process(int(view._process.processId()))]

    def cpu():
        return sum(sum(p.cpu_times()[:2]) for p in processes)

    def report(samples, started, initial_cpu, initial_paints):
        elapsed = time.perf_counter() - started
        ordered = sorted(samples)
        return {
            "samples": len(samples),
            "p50_ms": round(statistics.median(samples), 2),
            "p95_ms": round(ordered[math.ceil(0.95 * len(samples)) - 1], 2),
            "over_33ms": sum(v > 33.33 for v in samples),
            "qt_paints": observer.paints - initial_paints,
            "cpu_pct_one_core": round(100 * (cpu() - initial_cpu) / elapsed, 1),
        }

    results = {}
    stream = QTimer(area)
    stream.timeout.connect(lambda: stream_card.append_text(" 流式文本。"))
    i = 0
    for name in ("scroll", "scroll_while_streaming"):
        if name == "scroll_while_streaming":
            stream_card.start_streaming_anim()
            stream.start(25)
        samples = []
        started, initial_cpu, paints = time.perf_counter(), cpu(), observer.paints
        for _ in range(runs):
            i = (i + 1) % len(colors)
            samples.append(observer.measure(colors[i], lambda: scroll.setValue((2000, 19000, 39000)[i])))
            QTest.qWait(25)
        stream.stop()
        results[name] = report(samples, started, initial_cpu, paints)
        if name == "scroll_while_streaming":
            chunks = stream_card._build_incremental_md().count("流式文本。")
            if not chunks:
                raise RuntimeError("滚动期间未收到流式正文")
            until(
                lambda: (
                    "流式文本。"
                    in (stream_view._run_js_sync("document.querySelector('#content-placeholder').textContent") or "")
                )
            )
            results[name]["appended_chunks"] = chunks
            stream_card.finish_streaming()

    js = view._run_js_sync
    y = js("""(() => {const s=document.querySelector('summary'); const r=s.getBoundingClientRect();
        return r.top - (parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--dfx-page-top'))||0)})()""")
    offset = view.mapTo(area.widget(), QPoint(0, round(y))).y()
    observer.measure("#851a65", lambda: scroll.setValue(offset))
    samples = []
    started, initial_cpu, paints = time.perf_counter(), cpu(), observer.paints
    for step in range(runs):
        point = view.mapFrom(area.viewport(), observer.point)
        samples.append(
            observer.measure(
                "#117799" if step % 2 == 0 else "#851a65", lambda: QTest.mouseClick(view, Qt.LeftButton, pos=point)
            )
        )
        QTest.qWait(25)
    results["toggle_details"] = report(samples, started, initial_cpu, paints)
    for label, part in (("open_p95_ms", samples[::2]), ("close_p95_ms", samples[1::2])):
        results["toggle_details"][label] = round(sorted(part)[math.ceil(0.95 * len(part)) - 1], 2)
    return {"platform": QApplication.platformName(), "dpr": view.devicePixelRatioF(), "scenarios": results}


def measure_diff(runs):
    from app.utils.diff_html import DiffHtmlGenerator
    from app.widgets.diff_review_tab import DiffReviewView

    patch = ["--- a/module.py", "+++ b/module.py", "@@ -1,2000 +1,2000 @@"]
    for i in range(2000):
        patch.extend([f"-previous_{i}", f"+updated_{i}"] if i % 20 == 0 else [f" context_{i}"])
    view = DiffReviewView(None, None)
    view.setWindowFlag(Qt.WindowStaysOnTopHint, True)
    view.setAttribute(Qt.WA_ShowWithoutActivating)
    view.resize(640, 460)
    view.show()
    loaded = []
    view.loadFinished.connect(loaded.append)
    try:
        view.load_report(DiffHtmlGenerator.generate_html_report("\n".join(patch)))
        until(lambda: bool(loaded))
        if not loaded[-1]:
            raise RuntimeError("差异页加载失败")
        results = []
        script = """(() => {
          const times=[];
          for(let i=0; i<RUNS+2; i++) {
            const t=performance.now();
            document.getElementById(i%2 ? 'btn-split' : 'btn-unified').click();
            if (document.querySelector('.change-nav output').textContent !== '100') return null;
            if (i>=2) times.push(performance.now()-t);
          }
          return times;
        })()""".replace("RUNS", str(runs))
        view.runJavaScript(script, results.append)
        until(lambda: bool(results))
        if results[0] is None:
            raise RuntimeError("切换后改动数未通过校验")
        times = sorted(results[0])
        return {
            "scenario": "diff_toggle",
            "rows": 2000,
            "changes": 100,
            "samples": runs,
            "p50_js_ms": statistics.median(times),
            "p95_js_ms": times[math.ceil(0.95 * runs) - 1],
        }
    finally:
        view.shutdownRenderer()
        view.close()


def measure_chart(count):
    from app.widgets.card_viewers import CodeWebViewer

    rng = random.Random(9)
    points = [[round(rng.random() * 100, 3), round(rng.random() * 100, 3)] for _ in range(count)]
    payload = {
        "animation": False,
        "xAxis": {"type": "value"},
        "yAxis": {"type": "value"},
        "series": [
            {
                "type": "scatter",
                "large": True,
                "symbolSize": 4,
                "data": points,
                "itemStyle": {"color": "#2987a6", "opacity": 1},
            }
        ],
    }
    markdown = "```echarts\n" + json.dumps(payload, separators=(",", ":")) + "\n```"
    view = CodeWebViewer()
    view.setAttribute(Qt.WA_ShowWithoutActivating)
    view.setWindowFlag(Qt.WindowStaysOnTopHint, True)
    view.setFixedSize(640, 540)
    view.show()
    try:
        if not QTest.qWaitForWindowExposed(view, 5000):
            raise RuntimeError("图表探针窗口未呈现")
        until(lambda: view._is_js_ready and not view._image.isNull() and not view._frame_pending)
        process = psutil.Process(int(view._process.processId()))
        rss = process.memory_info().rss
        key = None

        def plotted():
            nonlocal key
            image = view._image
            if view._frame_pending or image.isNull() or image.cacheKey() == key:
                return False
            key = image.cacheKey()
            # 稀疏样本保留更多像素，以首个点作为可见标志。
            small = image.scaled(320, 240) if count < 1000 else image.scaled(160, 120)
            found = 0
            for y in range(small.height()):
                for x in range(small.width()):
                    c = small.pixelColor(x, y)
                    if abs(c.red() - 41) < 10 and abs(c.green() - 135) < 10 and abs(c.blue() - 166) < 10:
                        found += 1
                        if found >= (1 if count < 1000 else 20):
                            return True
            return False

        started = time.perf_counter()
        view.append_chunk(markdown)
        view.finish_streaming()
        try:
            until(plotted, 15)
        except TimeoutError as error:
            state = view._run_js_sync("""(() => ({
                width: innerWidth, height: innerHeight, canvases: document.querySelectorAll('canvas').length,
                text: document.body.innerText.slice(0, 120)
            }))()""")
            raise RuntimeError(f"散点图采样超时，页面状态 {state}，待绘制 {view._frame_pending}") from error
        first = 1000 * (time.perf_counter() - started)
        QTest.qWait(500)
        return {
            "renderer": "echarts",
            "points": count,
            "platform": QApplication.platformName(),
            "dpr": view.devicePixelRatioF(),
            "first_points_ms": round(first, 2),
            "host_rss_change_mib": round((process.memory_info().rss - rss) / 2**20, 1),
        }
    finally:
        view.close()
        view.shutdownRenderer()
        view.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=30)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--scatter", action="store_true", help="用已有 ECharts 散点图测量首批点绘制时间")
    mode.add_argument("--diff", action="store_true", help="测量差异页切换单栏和并排的脚本开销")
    parser.add_argument("--points", type=int, default=10_000)
    args = parser.parse_args()
    if not 20 <= args.points <= 100_000:
        parser.error("--points 范围为 20–100000")
    if args.runs < 2:
        parser.error("--runs 至少为 2")
    with tempfile.TemporaryDirectory(prefix="drifox-desktop-bench-") as directory:
        os.environ["DRIFOX_DATA_DIR"] = directory
        app = QApplication([])
        if app.platformName() in ("offscreen", "minimal"):
            parser.error("桌面探针需要原生 Qt 平台")
        if args.scatter or args.diff:
            result = measure_chart(args.points) if args.scatter else measure_diff(args.runs)
            print(json.dumps(result, ensure_ascii=False))
            return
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
